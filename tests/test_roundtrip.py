"""Convert Blender files, run the generated script, compare the results.

Needs the `bpy` package (pip install bpy), skipped without it.
"""

import ast
import contextlib
import io
import pathlib
import random
import sys

import pytest

pytest.importorskip("bpy")
import bpy  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import main as b2c  # noqa: E402
import scenes  # noqa: E402


def convert(tmp_path, **options):
    path = tmp_path / "scene.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(path), check_existing=False,
                                relative_remap=False)
    return b2c.export_blend_to_code(path.read_bytes(), path.name, options)


def run(code):
    """Run a generated script; returns what it printed."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(compile(code, "generated.py", "exec"), {"__name__": "__main__"})
    return out.getvalue()


def differences(before, after):
    return {k: (before.get(k, "missing"), after.get(k, "missing"))
            for k in {**before, **after} if before.get(k) != after.get(k)}


@pytest.mark.parametrize("name", list(scenes.SCENES))
@pytest.mark.parametrize("options", [
    {"comments": True}, {"comments": False}, {"small": False}, "packed"],
    ids=str)
def test_roundtrip(name, options, tmp_path, monkeypatch):
    if options == "packed":  # also what is shorter without compression
        monkeypatch.setattr(b2c, "TRY_PLAIN", 0)
        options = {}
    scenes.SCENES[name]()
    # unused data-blocks are not saved
    for blocks in (bpy.data.materials, bpy.data.worlds, bpy.data.texts):
        for block in blocks:
            block.use_fake_user = True
    code, stats = convert(tmp_path, **options)
    bpy.ops.wm.open_mainfile(filepath=str(tmp_path / "scene.blend"))
    before = scenes.describe()
    printed = run(code)
    after = scenes.describe()
    diff = differences(before, after)
    assert not diff, "\n".join(f"{k}: {a!r} -> {b!r}" for k, (a, b) in
                               sorted(diff.items())) + "\n" + printed
    assert "Not " not in printed
    # everything that was counted in the file is in the script
    lost = {part["name"]: part["missing"] for part in stats["parts"]
            if part["found"] != part["total"]}
    assert lost == ({"Textures": ["On disk"]} if name == "images" else {})
    assert sum(stats["sizes"].values()) == len(code)


def test_smaller_file(tmp_path):
    """The same model from much less text."""
    scenes.new_scene()
    count, rand = 40, random.Random(1)
    mesh = bpy.data.meshes.new("Grid")
    mesh.from_pydata(
        [(x + rand.random(), y - rand.random(), rand.random() * 1e-3)
         for y in range(count) for x in range(count)], [],
        [(i, i + 1, i + count + 1, i + count)
         for y in range(count - 1)
         for i in range(y * count, y * count + count - 1)])
    obj = scenes.add("Grid", mesh)
    uvs = mesh.uv_layers.new(name="UVMap").data
    for i, uv in enumerate(uvs):
        uv.uv = rand.random(), i / len(uvs)
    for poly in mesh.polygons:
        poly.use_smooth = poly.index % 3 == 0
        poly.material_index = poly.index % 2
    for name in "AB":
        mesh.materials.append(bpy.data.materials.new(name))
        group = obj.vertex_groups.new(name=name)
        for vertex in mesh.vertices:
            group.add([vertex.index], rand.random(), "REPLACE")
    for edge in mesh.edges:
        edge.use_seam = edge.index % 4 == 0
        edge.use_edge_sharp = edge.index % 5 == 0
    values = mesh.attributes.new("speed", "FLOAT", "POINT").data
    for value in values:
        value.value = rand.random()
    colors = mesh.color_attributes.new("Col", "FLOAT_COLOR", "POINT").data
    for color in colors:
        color.color = [rand.random() for _ in range(4)]
    obj.shape_key_add(name="Basis")
    for point in obj.shape_key_add(name="Key").data:
        point.co.z += rand.random()
    for frame in range(1, 200):
        obj.location.x = rand.random()
        obj.keyframe_insert("location", index=0, frame=frame)
    image = bpy.data.images.new("Noise", 64, 64, alpha=True)
    image.pixels[:] = [rand.random() for _ in range(64 * 64 * 4)]
    image.pack()
    image.use_fake_user = True

    def state():
        mesh = bpy.data.meshes["Grid"]
        obj = bpy.data.objects["Grid"]
        return {
            "points": [tuple(v.co) for v in mesh.vertices],
            "faces": [(tuple(p.vertices), p.use_smooth, p.material_index)
                      for p in mesh.polygons],
            "uvs": [tuple(d.uv) for d in mesh.uv_layers["UVMap"].data],
            "weights": [[(g.group, g.weight) for g in v.groups]
                        for v in mesh.vertices],
            "edges": {(*sorted(e.vertices),): (e.use_seam, e.use_edge_sharp)
                      for e in mesh.edges},
            "speed": [d.value for d in mesh.attributes["speed"].data],
            "colors": [tuple(d.color) for d
                       in mesh.color_attributes["Col"].data],
            "keys": [tuple(d.co) for d
                     in mesh.shape_keys.key_blocks["Key"].data],
            "curve": [tuple(k.co) for c in scenes.fcurves(obj.animation_data)
                      for k in c.keyframe_points],
            "pixels": bpy.data.images["Noise"].pixels[:]}
    large, stats = convert(tmp_path, small=False)
    assert not stats["small"] and stats["proof"] is None
    small, stats = convert(tmp_path)  # the default
    assert stats["small"] and stats["proof"]["files"] == 1
    assert stats["proof"]["numbers"] > 30000
    bpy.ops.wm.open_mainfile(filepath=str(tmp_path / "scene.blend"))
    before = state()
    assert len(small) < 0.65 * len(large)
    for code in (large, small):
        assert "Not " not in run(code)
        after = state()
        assert [k for k in before if before[k] != after[k]] == []
    assert all(p["found"] == p["total"] for p in stats["parts"])


@pytest.mark.parametrize("broken", ["numbers", "picture"])
def test_damaged_compression_is_noticed(broken, tmp_path, monkeypatch):
    """If a packed part came back different, nothing of it is used."""
    scenes.new_scene()
    mesh = bpy.data.meshes.new("Row")
    mesh.from_pydata([(i / 7, i / 3, 0) for i in range(300)], [],
                     [(i, i + 1, i + 2) for i in range(298)])
    scenes.add("Row", mesh)
    image = bpy.data.images.new("Noise", 32, 32)
    image.pixels[:] = [i % 7 / 7 for i in range(32 * 32 * 4)]
    image.pack()
    image.use_fake_user = True
    monkeypatch.setattr(b2c, "TRY_PLAIN", 0)
    packed = b2c._packed_text

    def wrong(data, plain=False):
        if broken == "numbers" and len(data) > 3000 and b"PNG" not in data[:20]:
            data = data[:-1] + bytes([data[-1] ^ 1])
        elif broken == "picture" and b"PNG" in data[:20]:
            data = data[:-1] + bytes([data[-1] ^ 1])
        return packed(data, plain)
    monkeypatch.setattr(b2c, "_packed_text", wrong)
    code, stats = convert(tmp_path)
    assert not stats["small"]
    assert "stored without compression" in stats["warnings"][0]
    run(code)
    assert tuple(bpy.data.meshes["Row"].vertices[1].co)[0] == \
        pytest.approx(1 / 7)
    assert "_unpack(" not in code


KINDS = ("objects", "meshes", "armatures", "curves", "lattices", "lights",
         "cameras", "materials", "images", "actions", "collections",
         "node_groups", "worlds", "texts")


@pytest.mark.parametrize("name", list(scenes.SCENES))
def test_everything_has_the_same_name(name, tmp_path):
    """Blender allows the same name for a mesh, an armature, a curve, ..."""
    scenes.SCENES[name]()
    for kind in KINDS:
        for block in list(getattr(bpy.data, kind)):
            block.name = "Same"
            if kind in ("materials", "worlds", "texts"):
                block.use_fake_user = True
    code, _stats = convert(tmp_path)
    bpy.ops.wm.open_mainfile(filepath=str(tmp_path / "scene.blend"))
    before = scenes.describe()
    run(code)
    assert differences(before, scenes.describe()) == {}


def test_mesh_named_like_an_armature(tmp_path):
    scenes.new_scene()
    for kind, make in (("ARMATURE", bpy.data.armatures.new),
                       ("LATTICE", bpy.data.lattices.new),
                       ("CURVE", lambda n: bpy.data.curves.new(n, "CURVE"))):
        scenes.add("A" + kind, make("Body"))
    body = scenes.add("Body", scenes.cube_mesh("Body"))
    body.vertex_groups.new(name="Arm").add([1, 2], 0.25, "REPLACE")
    body.shape_key_add(name="Basis")
    body.shape_key_add(name="Smile").data[0].co.z = 5
    code, stats = convert(tmp_path)
    assert all(p["found"] == p["total"] for p in stats["parts"])
    run(code)
    body = bpy.data.objects["Body"]
    assert body.data.shape_keys.key_blocks["Smile"].data[0].co.z == 5
    assert [(v.index, v.groups[0].weight) for v in body.data.vertices
            if v.groups] == [(1, 0.25), (2, 0.25)]


def test_infinite_numbers(tmp_path):
    scenes.new_scene()
    obj = scenes.add("Cube", scenes.cube_mesh("Cube"))
    obj["many"], obj["one"] = [float("inf"), 1.5], float("-inf")
    colors = obj.data.color_attributes.new("Col", "FLOAT_COLOR", "POINT")
    colors.data[0].color = (float("inf"), 0.5, 0, 1)
    code, _stats = convert(tmp_path)
    assert "Not " not in run(code)
    obj = bpy.data.objects["Cube"]
    assert list(obj["many"]) == [float("inf"), 1.5]
    assert obj["one"] == float("-inf")
    # Blender itself makes the largest number of an infinite color
    assert obj.data.color_attributes["Col"].data[0].color[0] > 3e38


NASTY = "a'\"\n\rCANARY()\\\n#{CANARY}" + "'" * 3


@pytest.mark.parametrize("options", [{"comments": True}, {"small": False}],
                         ids=str)
def test_names_never_become_code(options, tmp_path):
    scenes.new_scene()
    obj = scenes.add(NASTY, scenes.cube_mesh(NASTY))
    obj.data.materials.append(bpy.data.materials.new(NASTY))
    obj.vertex_groups.new(name=NASTY).add([0], 1, "REPLACE")
    obj.shape_key_add(name=NASTY)
    obj.shape_key_add(name=NASTY)
    obj.modifiers.new(NASTY, "SUBSURF")
    obj.constraints.new("COPY_LOCATION").name = NASTY
    obj[NASTY] = NASTY
    obj.keyframe_insert("location", frame=1)
    obj.animation_data.action.name = NASTY
    text = bpy.data.texts.new(NASTY)
    text.write(NASTY)
    text.use_fake_user = True
    names = [obj.name, obj.data.name, obj.modifiers[0].name]
    code, _stats = convert(tmp_path, **options)
    assert not [n for n in ast.walk(ast.parse(code))
                if isinstance(n, ast.Name) and n.id == "CANARY"]
    run(code)
    obj = bpy.data.objects[0]
    assert [obj.name, obj.data.name, obj.modifiers[0].name] == names
    assert obj[NASTY] == NASTY


def test_never_longer_than_readable(tmp_path):
    scenes.new_scene()
    scenes.add("Cube", scenes.cube_mesh("Cube"))
    code, stats = convert(tmp_path)
    assert not stats["small"]
    assert len(code) <= len(convert(tmp_path, small=False)[0])


def test_parts_that_are_left_out(tmp_path):
    scenes.build_animation()
    parts = {p["name"]: p for p in convert(
        tmp_path, include_animation=False)[1]["parts"]}
    assert parts["Actions"]["found"] == 0 and parts["Actions"]["chosen"]
    assert parts["Drivers"]["missing"] and parts["Objects"]["found"] == 3
    scenes.build_images()
    parts = {p["name"]: p for p in convert(tmp_path)[1]["parts"]}
    assert parts["Textures"]["missing"] == ["On disk"]
    assert not parts["Textures"]["chosen"]
