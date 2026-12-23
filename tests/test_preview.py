"""Data of the 3D preview against the geometry that Blender builds."""
import base64
import pathlib
import struct
import sys

import pytest

pytest.importorskip("bpy")
import bpy  # noqa: E402

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import main as b2c  # noqa: E402

D, O = bpy.data, bpy.ops


@pytest.fixture(autouse=True)
def empty():
    O.wm.read_factory_settings(use_empty=True)


def add(name, data, **props):
    ob = D.objects.new(name, data)
    bpy.context.collection.objects.link(ob)
    for k, v in props.items():
        setattr(ob, k, v)
    return ob


def preview(tmp_path):
    path = tmp_path / "scene.blend"
    O.wm.save_as_mainfile(filepath=str(path))
    return b2c.analyze_blend(path.read_bytes())["scene_preview"]


def array(text, kind):
    raw = base64.b64decode(text)
    return struct.unpack(f"<{len(raw) // struct.calcsize(kind)}{kind}", raw)


def points(scene, name):
    """World coordinates of the vertices that belong to the faces."""
    item = next(i for i in scene["items"] if i["n"] == name)
    geom = scene["geoms"][item["g"]]
    co, m = array(geom["co"], "f"), item["m"]
    used = set(array(geom["loops"], "I")) if geom.get("loops") else ()
    return {tuple(round(sum(m[r * 4 + c] * co[v * 3 + c] for c in range(3))
                        + m[r * 4 + 3], 3) + 0.0 for r in range(3))
            for v in used}


def blender_points(name):
    ob = D.objects[name].evaluated_get(
        bpy.context.evaluated_depsgraph_get())
    mesh = ob.to_mesh()
    return {tuple(round(c, 3) + 0.0 for c in ob.matrix_world @ v.co)
            for v in mesh.vertices}


def same(a, b, eps=0.004):
    def near(p, others):
        return any(max(abs(x - y) for x, y in zip(p, q)) < eps for q in others)
    return a and b and all(near(p, b) for p in a) and all(
        near(p, a) for p in b)


def test_faces_and_transforms(tmp_path):
    O.mesh.primitive_monkey_add(location=(1, 2, 3), rotation=(.3, .4, .5))
    ob = bpy.context.object
    ob.name, ob.scale = "Head", (1, 2, .5)
    O.mesh.primitive_cube_add(location=(0, 0, 2))
    bpy.context.object.name = "Child"
    bpy.context.object.parent = ob
    bpy.context.view_layer.update()
    scene = preview(tmp_path)
    for name in ("Head", "Child"):
        assert same(points(scene, name), blender_points(name))
    # every face is there: the old viewer left out most of them
    assert scene["faces"] == sum(len(m.polygons) for m in D.meshes)


@pytest.mark.parametrize("kind,props", [
    ("MIRROR", {"use_axis": (True, True, False), "use_clip": True}),
    ("ARRAY", {"count": 4}),
    ("SOLIDIFY", {"thickness": 0.3}),
    ("SUBSURF", {"levels": 2, "render_levels": 2}),
])
def test_modifiers(tmp_path, kind, props):
    O.mesh.primitive_cube_add(location=(2, 0, 0))
    ob = bpy.context.object
    ob.name = "Box"
    mod = ob.modifiers.new("M", kind)
    for k, v in props.items():
        setattr(mod, k, v)
    bpy.context.view_layer.update()
    # subdivision stops before the exact limit surface
    assert same(points(preview(tmp_path), "Box"), blender_points("Box"),
                0.05 if kind == "SUBSURF" else 0.004)


def test_curves_and_surfaces(tmp_path):
    O.curve.primitive_bezier_curve_add()
    bpy.context.object.name = "Bezier"
    bpy.context.object.data.bevel_depth = 0.1
    O.surface.primitive_nurbs_surface_torus_add()
    bpy.context.object.name = "Nurbs"
    scene = preview(tmp_path)
    for name in ("Bezier", "Nurbs"):
        a, b = points(scene, name), blender_points(name)
        for axis in range(3):
            for pick in (min, max):
                assert pick(p[axis] for p in a) == pytest.approx(
                    pick(p[axis] for p in b), abs=0.05)


def test_procedural_materials(tmp_path):
    O.mesh.primitive_cube_add()
    mat = D.materials.new("Pattern")
    mat.use_nodes = True
    tree = mat.node_tree
    bsdf = tree.nodes["Principled BSDF"]
    for idname in ("ShaderNodeTexNoise", "ShaderNodeTexVoronoi",
                   "ShaderNodeTexChecker", "ShaderNodeTexBrick"):
        tree.links.new(tree.nodes.new(idname).outputs["Color"],
                       bsdf.inputs["Base Color"])
        bpy.context.object.data.materials.clear()
        bpy.context.object.data.materials.append(mat)
        look = preview(tmp_path)["looks"]
        assert all(0 <= c <= 1 for entry in look for c in entry["c"])


def test_empty_scene(tmp_path):
    assert preview(tmp_path) is None


def test_damaged_object_is_skipped(tmp_path, monkeypatch):
    """One unreadable object must not take away the whole preview."""
    for name in ("Good", "Bad"):
        O.mesh.primitive_cube_add()
        bpy.context.object.name = name
        bpy.context.object.data.name = name
    build = b2c.ScenePreview.geometry

    def geometry(self, info):
        if info["name"] == "Bad":
            raise ValueError("damaged")
        return build(self, info)
    monkeypatch.setattr(b2c.ScenePreview, "geometry", geometry)
    scene = preview(tmp_path)
    assert [i["n"] for i in scene["items"]] == ["Good"]
    assert "Bad" in str(scene["notes"])
