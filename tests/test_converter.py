"""Size limit, modes, worker processes and damaged files (needs `bpy`)."""

import gzip
import http.client
import json
import os
import pathlib
import subprocess
import sys
import threading
import time

import pytest

pytest.importorskip("bpy")
import bpy  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import main as b2c  # noqa: E402
import scenes  # noqa: E402
from test_roundtrip import run  # noqa: E402

GRIDS = 6


def grid(name, size, height=0.0):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(
        [(x / size, y / size, height + (x * y % 7) / 50)
         for y in range(size + 1) for x in range(size + 1)], [],
        [(i, i + 1, i + size + 2, i + size + 1)
         for y in range(size) for i in range(y * (size + 1),
                                             y * (size + 1) + size)])
    mesh.uv_layers.new(name="UVMap")
    return mesh


@pytest.fixture(scope="module")
def big(tmp_path_factory):
    """Several meshes with modifiers, about 60,000 vertices."""
    scenes.new_scene()
    mat = bpy.data.materials.new("Mat")
    mat.use_nodes = True
    for i in range(GRIDS):
        obj = scenes.add(f"Grid{i}", grid(f"Mesh{i}", 100, i))
        obj.data.materials.append(mat)
        obj.modifiers.new("Solid", "SOLIDIFY").thickness = 0.25
        obj.modifiers.new("Mirror", "MIRROR").mirror_object = \
            bpy.data.objects["Grid0"] if i else None
    path = tmp_path_factory.mktemp("big") / "big.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(path), compress=False)
    return path


def convert(path, **options):
    return b2c.export_blend_to_code(path.read_bytes(), path.name, options)


def counts():
    return {o.name: len(o.data.vertices) for o in bpy.data.objects}


def test_workers_give_the_same_code(big, monkeypatch, tmp_path):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.setenv("BLEND2CODE_MP_MIN_BYTES", "1")
    pool = b2c.BlendExporter._extract_objects_parallel
    for context in ("fork", "spawn"):
        monkeypatch.setenv("BLEND2CODE_MP_CONTEXT", context)
        used = []

        def spy(*args, **kwargs):
            pool(*args, **kwargs)
            used.append(True)
        monkeypatch.setattr(b2c.BlendExporter, "_extract_objects_parallel",
                            spy)
        code, stats = convert(big, jobs=2)
        assert used, stats["warnings"]
        assert code == convert(big, jobs="off")[0]
        assert not list(tmp_path.iterdir())  # no temporary files left


@pytest.mark.parametrize("mode", [{"compact": True}, {"reconstruct": True},
                                  {"weld": True}, {}])
def test_modes(big, mode):
    code, _stats = convert(big, **mode)
    printed = run(code)
    assert "Not " not in printed
    assert counts() == {f"Grid{i}": 101 * 101 for i in range(GRIDS)}
    assert bpy.data.objects["Grid1"].modifiers["Solid"].thickness == 0.25


@pytest.mark.parametrize("target", [500, 5000, 20000])
def test_vertex_budget(big, target):
    run(convert(big, target_verts=target)[0])
    total = sum(counts().values())
    assert 0.3 * target < total <= target
    assert min(counts().values()) > 0


def test_size_limit(big, monkeypatch):
    reads = []
    extract = b2c.BlendExporter.extract_all
    monkeypatch.setattr(b2c.BlendExporter, "extract_all",
                        lambda self: reads.append(1) or extract(self))
    code, stats = convert(big, max_output_mb=1, small=False)
    assert len(code.encode()) <= 1000000
    assert stats["output_capped"] and "1 MB" in stats["warnings"][0]
    assert len(reads) == 1
    assert "Not " not in run(code)
    assert min(counts().values()) > 100
    assert len(bpy.data.materials["Mat"].node_tree.nodes) == 2


def test_size_limit_packs_before_it_reduces(big):
    size = len(convert(big, max_output_mb=0, small=False)[0])
    code, stats = convert(big, max_output_mb=size // 1000000)
    assert stats["small"] and not stats["output_capped"]  # the default
    code, stats = convert(big, max_output_mb=size // 1000000, small=False)
    assert stats["output_compressed"] and not stats["reduced"]
    assert "nothing is lost" in stats["warnings"][0]
    run(code)
    assert counts() == {f"Grid{i}": 101 * 101 for i in range(GRIDS)}


def test_size_limit_drops_images_before_geometry(tmp_path):
    scenes.new_scene()
    image = bpy.data.images.new("Noise", 700, 700)
    import random
    rng = random.Random(1)
    image.pixels = [rng.random() for _ in range(700 * 700 * 4)]
    image.pack()
    image.use_fake_user = True
    scenes.add("Cube", scenes.cube_mesh())
    path = tmp_path / "image.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    code, stats = convert(path, max_output_mb=1)
    assert stats["output_dropped"] == ["embedded images"]
    assert stats["output_capped"] and "1 MB" in stats["warnings"][0]
    run(code)
    assert counts() == {"Cube": 8}


def test_compressed_file_with_builtin_decoder(tmp_path):
    scenes.build_objects()
    plain, packed = tmp_path / "plain.blend", tmp_path / "packed.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(plain), compress=False)
    bpy.ops.wm.save_as_mainfile(filepath=str(packed), compress=True, copy=True)
    data = packed.read_bytes()
    assert data[:4] == b"\x28\xb5\x2f\xfd"
    assert b2c._pzstd_decompress(data)[:7] == b"BLENDER"
    for size in (5, 6, 20, len(data) // 2, len(data) - 1):
        with pytest.raises(b2c.BlendExportError):
            b2c.decompress_blend(data[:size])


def test_damaged_files(big, tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    data = big.read_bytes()
    for size in (12, 100, len(data) // 2):
        with pytest.raises(b2c.BlendExportError):
            b2c.export_blend_to_code(data[:size], "x.blend", {})
    with pytest.raises(b2c.BlendExportError):
        b2c.analyze_blend(data[:100] + b"x" * 1000, "x.blend")
    assert not list(tmp_path.iterdir())


def test_names_cannot_add_code(tmp_path):
    """Names go into comments and strings, never into code."""
    scenes.new_scene()
    evil = "x\nraise SystemExit('injected')\n\"\"\"'''"
    obj = scenes.add(evil[:60], scenes.cube_mesh(evil[:60]))
    obj.modifiers.new(evil[:60], "BEVEL")
    obj["note" + evil[:40]] = evil
    mat = bpy.data.materials.new(evil[:60])
    mat.use_nodes = True
    mat.node_tree.nodes[0].label = evil[:60]
    obj.data.materials.append(mat)
    bpy.data.images.new(evil[:60], 4, 4).use_fake_user = True
    bpy.data.texts.new(evil[:60]).write(evil)
    group = bpy.data.collections.new(evil[:60])
    bpy.context.scene.collection.children.link(group)
    obj.keyframe_insert("location", frame=1)
    path = tmp_path / "evil.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    for mode in ({}, {"compact": True}, {"reconstruct": True}):
        code, _stats = b2c.export_blend_to_code(
            path.read_bytes(), "a\nraise SystemExit(1)\n.blend",
            {**mode, "comments": True})
        run(code)
        assert evil[:60] in bpy.data.objects


def test_saved_copy_has_another_name(tmp_path):
    scenes.new_scene()
    scenes.add("Cube", scenes.cube_mesh())
    path = tmp_path / "scene.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    before = path.read_bytes()
    script = tmp_path / "scene.py"
    script.write_text(convert(path, save_blend=True)[0], encoding="utf-8")
    subprocess.run([sys.executable, str(script)], check=True,
                   capture_output=True, cwd=tmp_path)
    assert path.read_bytes() == before
    assert (tmp_path / "scene_rebuilt.blend").exists()


def test_gzip_file(big, tmp_path):
    """Blender compressed files with gzip before version 3.0."""
    code = b2c.export_blend_to_code(gzip.compress(big.read_bytes()),
                                    big.name, {})[0]
    assert code == convert(big)[0]


def test_reduced_faces_are_valid():
    size = 60
    points = [(x / size, y / size, (x * y % 7) / 50)
              for y in range(size + 1) for x in range(size + 1)]
    faces = [[i, i + 1, i + size + 2, i + size + 1] for y in range(size)
             for i in range(y * (size + 1), y * (size + 1) + size)]
    for target in (40, 400, 2000):
        verts, polys = b2c._decimate_geometry(
            points, faces, None, None, [], target)[:2]
        assert 0 < len(verts) <= target and polys
        assert all(len(set(p)) == len(p) >= 3 for p in polys)
        assert len({tuple(sorted(p)) for p in polys}) == len(polys)


@pytest.fixture
def japanese(tmp_path):
    scenes.new_scene()
    scenes.add("\u65e5\u672c", grid("Mesh", 40))
    path = tmp_path / "scene.blend1"
    bpy.ops.wm.save_as_mainfile(filepath=str(path), copy=True)
    return path


def test_command_line(japanese):
    def cli(*args, encoding="utf-8"):
        return subprocess.run(
            [sys.executable, str(ROOT / "main.py"), str(japanese), *args],
            capture_output=True, timeout=120,
            env={**os.environ, "PYTHONIOENCODING": encoding})

    result = cli(encoding="cp1252")
    assert result.returncode == 0
    code = result.stdout.decode("utf-8")
    assert "\u65e5\u672c" in code
    run(code)
    assert counts() == {"\u65e5\u672c": 41 * 41}
    out = japanese.with_name("out.py")
    assert cli("--target-verts", "500", "-o", str(out)).returncode == 0
    run(out.read_text(encoding="utf-8"))
    assert 0 < counts()["\u65e5\u672c"] <= 500
    assert json.loads(cli("--info").stdout)["vertices"] == 41 * 41
    assert cli("-o", str(japanese.parent / "no" / "x.py")).returncode == 1


def test_convert_with_the_server(japanese):
    server = b2c._ThreadingHTTPServer(("127.0.0.1", 0), b2c._SingleHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def request(method, path, body=None):
        con = http.client.HTTPConnection("127.0.0.1", server.server_port,
                                         timeout=60)
        con.request(method, path, body, {
            "X-Filename": "a%0Aimport%20os%0A%E6%97%A5.blend"})
        answer = json.loads(con.getresponse().read())
        con.close()
        return answer

    try:
        data = japanese.read_bytes()
        assert request("POST", "/api/analyze", data)["objects"] == 1
        job = request("POST", "/api/convert?comments=1&targetverts=500",
                      data)["job"]
        for _ in range(300):
            status = request("GET", "/api/convert/status?id=" + job)
            if status["state"] != "running":
                break
            time.sleep(0.1)
        assert status["state"] == "done", status
        assert "\nimport os\n" not in status["code"]
        run(status["code"])
        assert 0 < counts()["\u65e5\u672c"] <= 500
    finally:
        server.shutdown()
        server.server_close()


def test_left_out_data_is_reported(tmp_path):
    scenes.new_scene()
    bpy.data.masks.new("Outline").use_fake_user = True
    scenes.add("Probe", bpy.data.meshes.new("Probe"))
    library = tmp_path / "library.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(library))
    scenes.new_scene()
    with bpy.data.libraries.load(str(library), link=True) as (_src, dst):
        dst.objects = ["Probe"]
    bpy.context.scene.collection.objects.link(dst.objects[0])
    path = tmp_path / "scene.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    assert "'Outline'" in "\n".join(convert(library)[1]["warnings"])
    assert "library.blend" in "\n".join(convert(path)[1]["warnings"])


def test_analysis(tmp_path):
    scenes.build_images()
    path = tmp_path / "images.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    info = b2c.analyze_blend(path.read_bytes())
    images = {i["name"]: i for i in info["images"]}
    assert images["Packed"]["packed"] and images["Packed"]["size"] > 50
    assert not images["On disk"]["packed"]
    assert info["images_packed"] == sum(
        bool(i.packed_file) for i in bpy.data.images)
    assert info["objects"] == 1 and info["vertices"] == 8
    assert info["unreadable"] == 0 and info["scene_preview"]["geoms"]


def test_reduction_keeps_small_meshes():
    """A plane of 4 vertices next to a huge mesh once lost its only face."""
    for others in (1, 3, 50):
        sizes = [("Huge", 2016578)] + [(f"P{i}", 4) for i in range(others)]
        for cap in (1000, 106247, 2016577):
            shares = b2c._vertex_shares(sizes, cap)
            assert sum(shares.values()) <= cap
            assert all(shares[f"P{i}"] == 4 for i in range(others))
    assert b2c._vertex_shares([("A", 5), ("B", 0)], 9)["A"] == 5


def faces_of(name):
    """Faces with position and UV of each corner, whatever their order."""
    mesh = bpy.data.meshes[name]
    uvs = mesh.uv_layers[0].data if mesh.uv_layers else None
    return sorted(sorted(
        (*(round(c, 2) + 0.0 for c in mesh.vertices[mesh.loops[i].vertex_index].co),
         *((round(c, 2) + 0.0 for c in uvs[i].uv) if uvs else ()))
        for i in p.loop_indices) + [(p.material_index,)] for p in mesh.polygons)


PRIMITIVES = {
    "Cube": ("primitive_cube_add", {"size": 1.5}),
    "Plane": ("primitive_plane_add", {"size": 3}),
    "Circle": ("primitive_circle_add", {"vertices": 7, "fill_type": "NGON"}),
    "Fan": ("primitive_circle_add", {"vertices": 7, "fill_type": "TRIFAN"}),
    "Cylinder": ("primitive_cylinder_add", {"vertices": 9, "depth": 3}),
    "Cylinder2": ("primitive_cylinder_add",
                  {"vertices": 8, "end_fill_type": "TRIFAN"}),
    "Cone": ("primitive_cone_add", {"vertices": 9}),
    "Cone2": ("primitive_cone_add", {"vertices": 8, "radius2": 0.5}),
    "Sphere": ("primitive_uv_sphere_add", {"segments": 48, "ring_count": 24}),
    "Sphere2": ("primitive_uv_sphere_add", {"segments": 7, "ring_count": 5}),
    "Torus": ("primitive_torus_add", {}),
}


@pytest.mark.parametrize("name", PRIMITIVES)
def test_reconstructed_primitives(tmp_path, name):
    """--reconstruct once put the UVs on the wrong faces of a sphere."""
    operator, args = PRIMITIVES[name]
    materials = [bpy.data.materials.new(n) for n in "AB"]
    for kind in ("Default", "Moved UV", "Material"):
        getattr(bpy.ops.mesh, operator)(**args)
        mesh = bpy.context.object.data
        mesh.name = kind
        for material in materials:
            mesh.materials.append(material)
        if kind == "Moved UV":
            for loop in mesh.uv_layers[0].data:
                loop.uv.x = loop.uv.x * 0.5 + 0.1
        elif kind == "Material":
            mesh.polygons[-1].material_index = 1
    kinds = ("Default", "Moved UV", "Material")
    before = [faces_of(k) for k in kinds]
    path = tmp_path / "prims.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    code, _stats = convert(path, reconstruct=True)
    assert code.count(f"bpy.ops.mesh.{operator}(") >= 1
    exec(compile(code, "generated.py", "exec"), {"__name__": "__main__"})
    assert [faces_of(k) for k in kinds] == before


def test_a_cap_below_the_floor_is_reported_not_silently_missed(big):
    # Meshes are never reduced below 1000 vertices, so a tiny cap can be
    # out of reach: the code still runs and the warning says so.
    code, stats = convert(big, max_output_mb=0.02, small=False)
    assert stats["output_capped"]
    assert stats["output_bytes"] > 20000
    assert any("NOTE: the output is still above the limit" in w
               for w in stats["warnings"])
    assert "Not " not in run(code)
