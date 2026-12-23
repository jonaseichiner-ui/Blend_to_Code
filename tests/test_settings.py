"""Change the settings of every modifier, constraint, node, light and camera
to other values and check that the conversion keeps them.

This checks the generated field maps in main.py, see
tools/generate_field_maps.py.
"""

import pathlib
import random
import sys

import pytest

pytest.importorskip("bpy")
import bpy  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "tools")]
import generate_field_maps  # noqa: E402
import scenes  # noqa: E402
from test_roundtrip import convert, differences, run  # noqa: E402

# Not part of the result of a conversion: view state, paths of caches, and
# settings that depend on data that is not exported.
IGNORED = (".paint_active_slot", ".paint_clone_slot",
           ".preview_render_type", ".use_preview_world", "_panel",
           "[OCEAN].filepath", ".bake_target", ".set_inverse_pending",
           "_select_src",
           "[MULTIRES].levels", "[MULTIRES].sculpt_levels",
           "[MULTIRES].render_levels", ".action_slot_handle",
           ".lightgroup", ".texspace_",
           # Blender 4.2 only: no effect; another data type than later
           ".shadow_color", "[MESH_CACHE].flip_axis")


def change(rng, owner, skip=()):
    for prop in owner.bl_rna.properties:
        name = prop.identifier
        if prop.is_readonly or name in skip or name.startswith("bl_") or \
                prop.type in ("POINTER", "COLLECTION", "STRING") or \
                getattr(prop, "is_deprecated", False) or rng.random() < 0.3:
            continue
        try:
            options = generate_field_maps.variants(owner, prop, {})
            if options:
                setattr(owner, name, rng.choice(options)[1])
        except Exception:
            pass  # not available in this state


def modifiers(rng):
    skip = {"NODES", "FLUID", "COLLISION", "PARTICLE_SYSTEM", "CLOTH",
            "SOFT_BODY", "DYNAMIC_PAINT", "SURFACE"}
    for item in bpy.types.Modifier.bl_rna.properties["type"].enum_items:
        kind = item.identifier
        if kind in skip:
            continue
        obj = scenes.add("O_" + kind, scenes.cube_mesh("M_" + kind))
        mod = obj.modifiers.new(kind, kind)
        if mod is not None:
            change(rng, mod)
            # not evaluated: this is about the settings only
            mod.show_viewport = mod.show_render = False


def constraints(rng):
    # not at the origin: Stretch To is undefined for a length of zero
    target = scenes.add("Target", None, (1, 2, 3))
    for item in bpy.types.Constraint.bl_rna.properties["type"].enum_items:
        obj = scenes.add("O_" + item.identifier)
        con = obj.constraints.new(item.identifier)
        change(rng, con, {"active"})
        con.name = item.identifier
        if hasattr(con, "target"):
            con.target = target


def fill_tree(rng, tree, prefixes):
    skip = {"location", "location_absolute", "width", "height", "hide",
            "select", "color", "use_custom_color", "warning_propagation",
            "show_options", "show_preview", "show_texture", "parent"}
    for name in sorted(n for n in dir(bpy.types) if n.startswith(prefixes)):
        try:
            node = tree.nodes.new(name)
        except RuntimeError:
            continue  # abstract type
        node.name = name
        change(rng, node, skip)


def shader_nodes(rng):
    mat = bpy.data.materials.new("Shader")
    mat.use_nodes = True
    fill_tree(rng, mat.node_tree, ("ShaderNode",))


def geometry_nodes(rng):
    tree = bpy.data.node_groups.new("Geometry", "GeometryNodeTree")
    fill_tree(rng, tree, ("GeometryNode", "FunctionNode", "ShaderNode"))


def object_data(rng):
    for kind in ("POINT", "SUN", "SPOT", "AREA"):
        light = bpy.data.lights.new(kind, kind)
        change(rng, light, {"use_nodes", "type"})
        scenes.add("L_" + kind, light)
    for kind in ("PERSP", "ORTHO", "PANO"):
        cam = bpy.data.cameras.new(kind)
        change(rng, cam)
        change(rng, cam.dof)
        cam.type = kind
        scenes.add("C_" + kind, cam)
    for kind in ("CURVE", "FONT", "SURFACE"):
        curve = bpy.data.curves.new(kind, kind)
        change(rng, curve, {"type"})
        scenes.add("K_" + kind, curve)
    change(rng, bpy.data.materials.new("M"), {"use_nodes"})


GROUPS = [modifiers, constraints, shader_nodes, geometry_nodes, object_data]


@pytest.mark.parametrize("fill", GROUPS, ids=lambda f: f.__name__)
@pytest.mark.parametrize("seed", [0, 1])
def test_settings(fill, seed, tmp_path):
    scenes.new_scene()
    fill(random.Random(seed))
    for blocks in (bpy.data.materials, bpy.data.node_groups):
        for block in blocks:
            block.use_fake_user = True
    code, _stats = convert(tmp_path)
    bpy.ops.wm.open_mainfile(filepath=str(tmp_path / "scene.blend"))
    before = scenes.describe()
    printed = run(code)
    diff = {k: v for k, v in differences(before, scenes.describe()).items()
            if not any(text in k for text in IGNORED)}
    diff = {k: v for k, v in diff.items() if repr(v[0]) != repr(v[1])}  # nan
    assert not diff, "\n".join(f"{k}: {a!r} -> {b!r}" for k, (a, b) in
                               sorted(diff.items())) + "\n" + printed
