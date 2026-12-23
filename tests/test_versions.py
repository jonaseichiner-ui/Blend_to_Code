"""Files of older versions, the version in the header, Grease Pencil.

files/old_file.blend was saved with Blender 4.2 (see files/make_old_file.py).
Its script must give in every version what Blender makes of the file itself.
"""

import pathlib
import re
import sys

import pytest

pytest.importorskip("bpy")
import bpy  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import main as b2c  # noqa: E402
from test_roundtrip import convert, differences, run  # noqa: E402

OLD_FILE = ROOT / "tests" / "files" / "old_file.blend"


def plain(value):
    if isinstance(value, (str, bool, int)) or value is None:
        return value
    if isinstance(value, float):
        return round(value, 3)
    return [plain(v) for v in value]


def compositor():
    """Settings and inputs of all nodes that are named in the test file."""
    scene = bpy.context.scene
    tree = getattr(scene, "compositing_node_group", None) or scene.node_tree
    common = {p.identifier for p in bpy.types.Node.bl_rna.properties}
    out = {}
    for node in tree.nodes:
        if node.name == "output" or "Output" in node.bl_idname or \
                node.bl_idname == "ShaderNodeGamma":
            continue
        for prop in node.bl_rna.properties:
            # Blender 4.2: this is the width of the node itself
            if prop.identifier not in common and \
                    prop.type in ("ENUM", "BOOLEAN", "INT", "FLOAT"):
                out[node.name, prop.identifier] = plain(
                    getattr(node, prop.identifier))
        for socket in node.inputs:
            if hasattr(socket, "default_value"):
                out[node.name, "input", socket.identifier] = plain(
                    socket.default_value)
        for socket in node.inputs:
            for lnk in socket.links:
                out[node.name, "link", socket.identifier] = \
                    lnk.from_node.bl_idname
    return out


def drawings():
    """Points of all strokes, in both kinds of Grease Pencil."""
    out = {}
    blocks = getattr(bpy.data, "grease_pencils_v3", None)
    blocks = bpy.data.grease_pencils if blocks is None else blocks
    for data in blocks:
        for layer in data.layers:
            for frame in layer.frames:
                strokes = frame.strokes if hasattr(frame, "strokes") \
                    else frame.drawing.strokes
                out[data.name, getattr(layer, "info", "") or layer.name,
                    frame.frame_number] = [
                    (getattr(s, "use_cyclic", None) if hasattr(
                        s, "use_cyclic") else s.cyclic,
                     [(plain(p.co if hasattr(p, "co") else p.position),
                       round(p.pressure if hasattr(p, "pressure")
                             else p.radius, 4),
                       round(p.strength if hasattr(p, "strength")
                             else p.opacity, 4)) for p in s.points])
                    for s in strokes]
    return out


@pytest.fixture(scope="module")
def old_file():
    bpy.ops.wm.open_mainfile(filepath=str(OLD_FILE))
    before = compositor(), drawings()
    code, _stats = b2c.export_blend_to_code(
        OLD_FILE.read_bytes(), OLD_FILE.name, {})
    printed = run(code)
    return before, (compositor(), drawings()), printed


def test_old_file_nodes(old_file):
    before, after, printed = old_file
    assert before[0]
    diff = differences(before[0], after[0])
    # Channel Matte has inputs for all color spaces, but uses only those of one
    diff = {k: v for k, v in diff.items() if k[1] != "input" or not (
        k[0].startswith("matte") and k[2].endswith("Channel"))
        or k[0][6:9] == k[2][:3].replace("YCb", "YCC")}
    assert not diff, printed
    assert "Not " not in printed


def test_old_file_drawings(old_file):
    before, after, _printed = old_file
    assert len(before[1]) == 4
    if bpy.app.version >= (4, 3):
        # Blender turns "pixel_factor" of the data into a modifier, the
        # script into the radius of the points
        scaled = {k: [(c, [(p, round(r * 2, 4), o) for p, r, o in points])
                      for c, points in v] for k, v in before[1].items()}
        assert after[1] == scaled
    else:
        assert after[1] == before[1]
    obj = bpy.data.objects["Drawing"]
    mods = getattr(obj, "grease_pencil_modifiers", obj.modifiers)
    assert mods["Thick"].thickness == pytest.approx(
        0.004 if bpy.app.version >= (4, 3) else 8)
    assert [g.name for g in obj.vertex_groups] == ["Group"]


def test_header_version(tmp_path):
    code, stats = convert(tmp_path)
    version = "%d.%d" % bpy.app.version[:2]
    assert b2c.analyze_blend(
        (tmp_path / "scene.blend").read_bytes())["version"] == version
    assert re.search(rf"Blender.*{re.escape(version)}", code[:2000])


@pytest.mark.parametrize("name", ["BLUE_NOISE", "TABULATED_SOBOL"])
def test_sampling_pattern(tmp_path, name):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if not hasattr(bpy.context.scene, "cycles"):
        pytest.skip("without Cycles")
    bpy.context.scene.cycles.sampling_pattern = name
    code, _stats = convert(tmp_path)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    assert "Not " not in run(code)
    assert bpy.context.scene.cycles.sampling_pattern == name


@pytest.mark.skipif(bpy.app.version < (4, 3), reason="other Grease Pencil")
def test_grease_pencil(tmp_path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    blocks = getattr(bpy.data, "grease_pencils_v3", None)
    blocks = bpy.data.grease_pencils if blocks is None else blocks
    data = blocks.new("Sketch")
    data.materials.append(bpy.data.materials.new("Ink"))
    obj = bpy.data.objects.new("Sketch", data)
    bpy.context.scene.collection.objects.link(obj)
    for li, name in enumerate(("Lines", "Fills")):
        layer = data.layers.new(name)
        layer.opacity = 0.5 + li / 4
        for number in (1, 12):
            drawing = layer.frames.new(number).drawing
            drawing.add_strokes([3, 5])
            for i, stroke in enumerate(drawing.strokes):
                stroke.cyclic = bool(i)
                for j, point in enumerate(stroke.points):
                    point.position = (j, i, number / 10)
                    point.radius = 0.01 + j / 100
                    point.opacity = 1 - j / 10
    data.layers["Fills"].hide = True
    obj.modifiers.new("Noise", "GREASE_PENCIL_NOISE").factor = 0.7
    code, _stats = convert(tmp_path)
    before = drawings()
    assert len(before) == 4
    assert "Not " not in run(code)
    assert drawings() == before
    obj = bpy.data.objects["Sketch"]
    assert [(la.name, la.hide, la.opacity) for la in obj.data.layers] == [
        ("Lines", False, 0.5), ("Fills", True, 0.75)]
    assert obj.modifiers["Noise"].factor == pytest.approx(0.7)
