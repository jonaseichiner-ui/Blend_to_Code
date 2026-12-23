#!/usr/bin/env python3
"""Generate the FIELD_MAPS table in main.py from Blender itself.

A .blend file stores C struct fields (DNA, e.g. ``percent``), while the
generated scripts set Python properties (RNA, e.g. ``ratio``). Guessing that
mapping by hand is how settings get lost silently, so this tool measures it:
for every property it creates one data-block with only that property changed,
saves a .blend, reads the file back with main.py's own parser and records
which stored field changed, and how.

Needs the ``bpy`` module (``pip install bpy``), one run per Blender version:

    python tools/generate_field_maps.py probe maps-4.5.json   # with bpy 4.5
    python tools/generate_field_maps.py probe maps-5.0.json   # with bpy 5.0
    python tools/generate_field_maps.py write maps-5.0.json maps-4.5.json

``write`` merges the probes (first file wins on conflicts) and replaces the
block between the BEGIN/END GENERATED FIELD MAPS markers in main.py.

Entry format, see read_mapped() in main.py:
    (rna_attr, dna_path, kind, arg, default)
"""
import copy
import json
import math
import os
import pprint
import re
import sys
import tempfile
import textwrap

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import main as b2c  # noqa: E402

BEGIN = "# BEGIN GENERATED FIELD MAPS"
END = "# END GENERATED FIELD MAPS"

# Handled explicitly by the exporter, purely cosmetic, or UI state.
SKIP = {
    "rna_type", "name", "type", "is_active", "use_pin_to_last",
    "execution_time", "persistent_uid", "show_expanded", "active",
    "parent", "select", "hide", "color_tag", "use_fake_user", "tag",
    "is_runtime_data", "use_extra_user", "filepath", "cache_directory",
}
# only for nodes: the look of the node, written separately
SKIP_NODE = {
    "bl_idname", "bl_label", "bl_description", "bl_icon", "bl_static_type",
    "bl_width_default", "bl_width_min", "bl_width_max", "bl_height_default",
    "bl_height_min", "bl_height_max", "location", "width", "height",
    "width_hidden", "show_options", "show_preview", "show_texture",
    "use_custom_color", "warning_propagation", "location_absolute",
}
# those of them that every struct has, or that say nothing about the content
GENERAL = {"rna_type", "name", "is_active", "use_pin_to_last", "tag",
           "execution_time", "persistent_uid", "show_expanded", "active",
           "use_fake_user", "is_runtime_data", "use_extra_user"}
SKIP_BY_KIND = {
    "constraint": {"owner_space_object"},
    "object": set(),
}

OBJECT_ATTRS = [
    "empty_display_type", "empty_display_size", "empty_image_offset",
    "empty_image_depth", "empty_image_side", "use_empty_image_alpha",
    "show_empty_image_orthographic", "show_empty_image_perspective",
    "instance_type", "instance_collection", "use_instance_vertices_rotation",
    "use_instance_faces_scale", "instance_faces_scale",
    "show_instancer_for_render", "show_instancer_for_viewport",
    "display_type", "display_bounds_type", "show_bounds", "show_name",
    "show_axis", "show_wire", "show_all_edges", "show_in_front",
    "show_texture_space", "show_transparent", "color", "pass_index",
    "hide_select", "visible_camera", "visible_diffuse", "visible_glossy",
    "visible_transmission", "visible_volume_scatter", "visible_shadow",
    "is_holdout", "is_shadow_catcher", "track_axis", "up_axis",
    "lock_location", "lock_rotation", "lock_scale",
    "delta_rotation_quaternion",
]
# Corrections the probe cannot measure: values that only exist on data the
# probe does not build (bones, meshes with instancing), and fields that Blender
# also writes in an older form for forward compatibility ("a|b": first that
# exists wins).
SPACES = {"0": "WORLD", "1": "LOCAL", "2": "POSE", "3": "LOCAL_WITH_PARENT",
          "4": "LOCAL_OWNER_ORIENT", "5": "CUSTOM"}
OVERRIDE_VALUES = {
    # ROTATION only exists in Geometry Nodes, the probe uses a material
    ("NODE/ShaderNodeMix", "data_type"): {
        "0": "FLOAT", "1": "VECTOR", "2": "RGBA", "14": "ROTATION"},
    ("CON/*", "owner_space"): SPACES,
    ("CON/*", "target_space"): SPACES,
}
OVERRIDE_PATHS = {
    # a new struct changes with them, which hides the field itself
    ("SOFTBODY", "collision_collection"): "soft.collision_group",
    ("SOFTBODY", "effector_weights.collection"):
        "soft.effector_weights.group",
    ("PARTICLESYSTEM", "reactor_target_object"): "target_ob",
    ("LIGHT/POINT", "energy"): "energy_new|energy",
    ("LIGHT/SUN", "energy"): "energy_new|energy",
    ("LIGHT/SPOT", "energy"): "energy_new|energy",
    ("LIGHT/AREA", "energy"): "energy_new|energy",
    # clamped against each other, so the probe finds only one end
    ("FMOD/LIMITS", "min_x"): "data.rect.xmin",
    ("FMOD/LIMITS", "min_y"): "data.rect.ymin",
    ("FMOD/*", "frame_start"): "sfra",
}
TWIST_MODE = ["twist_mode", "twist_mode", "e",
              [0, {"0": "Z_UP", "3": "MINIMUM", "4": "TANGENT"}], "MINIMUM"]
ACTIVE_CLIP = ["use_active_clip", "data.flag", "b", [1, False], None]
FILE_FORMAT = ["format.file_format", "storage.format.imtype", "e",
               [0, {"0": "TARGA", "1": "IRIS", "4": "JPEG", "14": "TARGA_RAW",
                    "17": "PNG", "20": "BMP", "21": "HDR", "22": "TIFF",
                    "23": "OPEN_EXR", "26": "CINEON", "27": "DPX",
                    "28": "OPEN_EXR_MULTILAYER", "30": "JPEG2000",
                    "35": "WEBP"}], None]
IMAGE_FORMATS = (
    ("SCENE", "render.image_settings", "r.im_format", "IMAGE"),
    ("NODE/CompositorNodeOutputFile", "format", "storage.format", None),
    ("NODE/CompositorNodeOutputFile@4", "format", "storage.format", None))
AUTO_TEXSPACE = ["use_auto_texspace", "texflag", "b", [1, False], True]
OVERRIDE_ENTRIES = {
    ("FLUID/FLOW", "flow_settings.flow_type"): [
        "flow_settings.flow_type", "flow.type", "e",
        [0, {"1": "SMOKE", "2": "FIRE", "3": "BOTH", "4": "LIQUID"}], "SMOKE"],
    ("OBJECT", "instance_type"): [
        "instance_type", "transflag", "e",
        [784, {"0": "NONE", "16": "VERTS", "256": "COLLECTION",
               "512": "FACES"}], "NONE"],
    ("FMOD/*", "blend_in"): ["blend_in", "blendin", "v", None, 0.0],
    ("FMOD/*", "blend_out"): ["blend_out", "blendout", "v", None, 0.0],
    ("MODBASE", "show_on_cage"): [
        "show_on_cage", "modifier.mode", "b", [8, False], False],
    ("MODBASE", "use_apply_on_spline"): [
        "use_apply_on_spline", "modifier.mode", "b", [64, False], False],
    ("MODBASE", "use_pin_to_last"): [
        "use_pin_to_last", "modifier.flag", "b", [16, False], False],
    ("CON/CAMERA_SOLVER", "use_active_clip"): ACTIVE_CLIP,
    ("CON/FOLLOW_TRACK", "use_active_clip"): ACTIVE_CLIP,
    ("CON/OBJECT_SOLVER", "use_active_clip"): ACTIVE_CLIP,
    ("CAMERA", "lens_unit"): [
        "lens_unit", "flag", "e", [32, {"0": "MILLIMETERS", "32": "FOV"}],
        "MILLIMETERS"],
    ("MOD/DATA_TRANSFER", "mix_mode"): [
        "mix_mode", "mix_mode", "e",
        [0, {"0": "REPLACE", "1": "ABOVE_THRESHOLD", "2": "BELOW_THRESHOLD",
             "16": "MIX", "17": "ADD", "18": "SUB", "19": "MUL"}], "REPLACE"],
    ("MOD/MESH_SEQUENCE_CACHE", "use_vertex_interpolation"): [
        "use_vertex_interpolation", "read_flag", "b", [16, False], None],
    # the probe finds texflag, which has an "evaluated" bit
    ("CURVE/CURVE", "twist_mode"): TWIST_MODE,
    ("CURVE/CURVE", "use_auto_texspace"): AUTO_TEXSPACE,
    ("CURVE/FONT", "twist_mode"): TWIST_MODE,
    ("CURVE/FONT", "use_auto_texspace"): AUTO_TEXSPACE,
    ("CURVE/SURFACE", "twist_mode"): TWIST_MODE,
    ("CURVE/SURFACE", "use_auto_texspace"): AUTO_TEXSPACE,
    # renamed in Blender 5.0, same field
    ("NODE/ShaderNodeTexSky", "aerosol_density"): [
        "aerosol_density|dust_density", "storage.dust_density", "v", None,
        1.0],
    ("MOD/MESH_CACHE", "filepath"): ["filepath", "filepath", "s", None, ""],
    ("MOD/OCEAN", "filepath"): ["filepath", "cachepath", "s", None, None],
    **{("NODE/CompositorNode" + n, "scene"): ["scene", "id", "r", None, None]
       for v in ("", "@4") for n in (
           "RLayers" + v, "CryptomatteV2" + v, "Defocus" + v)},
    **{("NODE/CompositorNodeMapValue@4", k): [k, "storage." + p, "v", None, d]
       for k, p, d in (("offset", "loc", None), ("size", "size", None),
                       ("min", "min", None), ("max", "max", None))},
    ("NODE/CompositorNodeOutputFile", "format.file_format"): FILE_FORMAT,
    ("NODE/CompositorNodeOutputFile@4", "format.file_format"): FILE_FORMAT,
    **{(key, attr + ".media_type"): [
        attr + ".media_type", path + ".imtype", "e",
        [0, {k: {"28": "MULTI_LAYER_IMAGE", "24": "VIDEO"}.get(k, "IMAGE")
             for k in [*FILE_FORMAT[3][1], "24"]}], default]
       for key, attr, path, default in IMAGE_FORMATS},
    **{(key, attr + ".color_depth"): [
        attr + ".color_depth", path + ".depth", "e",
        [0, {"1": "8", "2": "8", "4": "10", "8": "12", "16": "16",
             "64": "32"}], None]
       for key, attr, path, default in IMAGE_FORMATS},
    # the choice of the type changes other settings, which the probe finds
    ("NODE/CompositorNodeGlare@4", "glare_type"): [
        "glare_type", "storage.type", "e",
        [0, {"0": "SIMPLE_STAR", "1": "FOG_GLOW", "2": "STREAKS",
             "3": "GHOSTS", "4": "BLOOM", "5": "SUN_BEAMS"}], "STREAKS"],
    ("CON/ACTION", "action"): ["action", "data.act", "r", None, None],
    ("PARTICLESYSTEM", "parent"): ["parent", "parent", "r", None, None],
    ("PARTICLESYSTEM", "use_hair_dynamics"): [
        "use_hair_dynamics", "flag", "b", [4, False], False],
    ("COLLISION", "use"): ["use", "pd.deflect", "v", None, 1],
    ("FIELD", "texture"): ["texture", "pd.tex", "r", None, None],
    ("ARMATURE", "use_mirror_x"): [
        "use_mirror_x", "flag", "b", [256, False], False],
    ("SPLINE", "hide"): ["hide", "hide", "b", [1, False], False],
    # drawn against border_max_x, so the probe does not find it
    ("SCENE", "render.border_min_x"): [
        "render.border_min_x", "r.border.xmin", "v", None, 0.0],
    # Blender keeps an older property with other names in sync with this one
    ("MATERIAL", "surface_render_method"): [
        "surface_render_method", "surface_render_method", "e",
        [0, {"0": "DITHERED", "1": "BLENDED"}], "DITHERED"],
    # new modifiers start with edit mode on or off, depending on the type
    ("MODBASE", "show_in_editmode"): [
        "show_in_editmode", "modifier.mode", "b", [4, False], None],
}
# Used for files that do not have the field of the first entry
# bits that Blender changes on its own (selected, needs an update)
NOISE_BITS = {("BONE", "flag"): 4, ("FLUID/EFFECTOR", "effector.flags"): 8,
              ("FLUID/FLOW", "flow.flags"): 128}
FALLBACK_ENTRIES = {
    "MATERIAL": [["surface_render_method", "blend_method", "e",
                  [0, {"5": "BLENDED"}], "DITHERED"]],
}
DROP_ENTRIES = {("MATERIAL", "blend_method"),
                ("BONE", "hide"),  # hides in another mode since 5.0
                # filter settings of the old renderer, removed in 5.0
                ("TEXTURE/IMAGE", "use_mipmap"),
                ("TEXTURE/IMAGE", "use_mipmap_gauss"),
                ("TEXTURE/IMAGE", "filter_type"),
                ("TEXTURE/IMAGE", "filter_lightprobes"),
                ("TEXTURE/IMAGE", "filter_eccentricity"),
                ("TEXTURE/IMAGE", "use_filter_size_min"),
                ("TEXTURE/IMAGE", "use_normal_map"),
                ("FLUID/DOMAIN", "domain_settings.openvdb_cache_compress_type"),
                ("NODE/ShaderNodeTexSky", "dust_density"),
                ("NODE/ShaderNodeOutputLineStyle", "target"),
                ("CON/COPY_ROTATION", "use_offset"),  # older name of mix_mode
                ("CON/CHILD_OF", "set_inverse_pending"),
                ("CON/OBJECT_SOLVER", "set_inverse_pending")}
SCENE_GROUPS = ["render", "render.image_settings", "view_settings",
                "display_settings", "unit_settings", "eevee"]
SCENE_SKIP = {"resolution_x", "resolution_y", "fps", "fps_base", "engine",
              "file_extension", "is_movie_format", "border_min_x"}


# Pointers to structs that belong to their owner alone: read them, too
NESTED = ("sim_parms", "coll_parms", "effector_weights", "soft", "pd",
          "domain", "flow", "effector", "coba", "custom_shape_transform")
TEXTURE_TYPES = ("BLEND", "CLOUDS", "DISTORTED_NOISE", "IMAGE", "MAGIC",
                 "MARBLE", "MUSGRAVE", "NOISE", "STUCCI", "VORONOI", "WOOD")
FMODIFIER_TYPES = ("GENERATOR", "FNGENERATOR", "ENVELOPE", "CYCLES", "NOISE",
                   "LIMITS", "STEPPED")
FLUID_CACHE = {"cache_frame_start", "cache_frame_end", "cache_frame_offset",
               "cache_type", "cache_data_format", "cache_mesh_format",
               "cache_noise_format", "cache_particle_format",
               "cache_resumable",
               "cache_frame_pause_data",
               "cache_frame_pause_noise", "cache_frame_pause_mesh",
               "cache_frame_pause_particles", "cache_frame_pause_guide"} | {
    state + name for state in ("is_cache_baking_", "has_cache_baked_")
    for name in ("data", "noise", "mesh", "particles", "guide", "any")}


def flatten(struct, prefix="", depth=0, out=None):
    """All plain values of a parsed DNA struct as {dotted.path: value}."""
    if out is None:
        out = {}
    if struct is None or depth > 3:
        return out
    names = [a for a in dir(struct) if not a.startswith("__")]
    pointers = {a[4:] for a in names if a.startswith("ptr_")}
    for a in names:
        if a.startswith(("_", "ptr_", "f_pad", "pad")) or a in (
                "file", "tree", "CACHE", "CLASSES", "FMT", "VERSION",
                "next", "prev", "runtime", "id_properties",
                # random or derived values that change with every data-block
                "identifier", "lines", "persistent_uid", "session_uid", "ui_order"):
            continue
        if a == "id" and prefix == "" and a not in pointers:
            continue
        v = b2c.safe_get(struct, a)
        path = prefix + a
        if a in pointers:
            if v is None:
                continue
            if isinstance(v, (bytes, bytearray)):
                out[path] = b2c.cstr(v)
                continue
            if isinstance(v, tuple) or isinstance(v, (int, float)):
                continue
            if b2c.safe_get(v, "id") is not None and b2c.safe_get(
                    b2c.safe_get(v, "id"), "name") is not None:
                out[path] = ["ID", type(v).__name__, b2c.obj_name(v)]
            elif a in ("storage", "data") + NESTED:
                flatten(v, path + ".", depth + 1, out)
            continue
        if isinstance(v, bytes):
            out[path] = v[0] if len(v) == 1 else b2c.cstr(v)
            if 1 < len(v) <= 4:  # small enum arrays, e.g. map[3]
                for i, x in enumerate(v):
                    out["%s.%d" % (path, i)] = x
        elif isinstance(v, (int, float)):
            out[path] = v
        elif isinstance(v, tuple):
            if v and all(isinstance(x, (int, float)) for x in v):
                out[path] = list(v)
                if len(v) <= 16:  # e.g. from_min[3] <-> from_min_x/_y/_z
                    for i, x in enumerate(v):
                        out["%s.%d" % (path, i)] = x
        elif type(v).__name__ not in ("ID", "ListBase", "IDProperty"):
            flatten(v, path + ".", depth + 1, out)
    return out


def variants(owner, prop, targets):
    """Test values for one RNA property, as [(tag, value)]."""
    cur = getattr(owner, prop.identifier)
    t = prop.type
    if t == "ENUM":
        items = [i.identifier for i in prop.enum_items]
        try:  # lists that Blender fills at runtime only show up in the error
            setattr(owner, prop.identifier, "\0?")
        except TypeError as e:
            found = re.findall(r"'([^']*)'", str(e).split("not found in")[-1])
            items += [i for i in found if i not in items]
        except Exception:
            pass
        items = [i for i in items if i]
        if prop.is_enum_flag:
            return [(i, {i}) for i in items] + [("<none>", set())]
        return [(i, i) for i in items if i != cur]
    if t == "BOOLEAN":
        if prop.is_array:
            res = []
            for i in range(prop.array_length):
                v = list(cur)
                v[i] = not v[i]
                res.append((i, tuple(v)))
            return res
        return [("not", not cur)]
    if t in ("INT", "FLOAT"):
        lo, hi = prop.hard_min, prop.hard_max

        def shift(x, d):
            y = x + d
            if y > hi:
                y = x - d
            return min(max(y, lo), hi)
        steps = (1, 2) if t == "INT" else (0.0625, 0.125)
        if prop.is_array:
            flat = [x for x in cur]
            if flat and not isinstance(flat[0], (int, float)):
                return []
            return [(s, tuple(shift(x, s * (1 + i % 2))
                              for i, x in enumerate(flat))) for s in steps]
        return [(s, shift(cur, s)) for s in steps]
    if t == "STRING":
        return [("str", "zz")]
    if t == "POINTER" and prop.fixed_type.identifier in targets:
        return [("ptr", targets[prop.fixed_type.identifier])]
    return []


def plain(v):
    if isinstance(v, (set, frozenset)):
        return sorted(v)
    if isinstance(v, (str, bool, int, float)) or v is None:
        return v
    if hasattr(v, "bl_rna"):
        return ["ID", v.name]
    return [plain(x) for x in v]


def near(a, b):
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(near(x, y) for x, y in zip(a, b))
    if isinstance(a, int) and isinstance(b, int):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-5, abs_tol=1e-6)
    return a == b


def infer(prop_type, is_array, is_flag, base_rna, base, tests):
    """tests: [(tag, rna_value, {path: value})] -> (path, kind, arg) or None."""
    diffs = []
    for tag, rna, dna in tests:
        d = {k for k in set(dna) | set(base) if not near(dna.get(k), base.get(k))}
        diffs.append(d)
    touched = [d for d, (_t, rna, _d) in zip(diffs, tests)
               if d and not near(rna, base_rna)]
    if not touched:
        return None
    common = set.intersection(*touched)
    if prop_type not in ("STRING", "ENUM") or is_flag:
        common -= {"name", "modifier.name"}  # the probes' own names
    if not common:
        return None
    if prop_type in ("INT", "FLOAT"):
        for p in sorted(common):
            if all(near(dna.get(p), rna) for _t, rna, dna in tests):
                return p, "v", None
        for p in sorted(common):
            vals = [(dna.get(p), rna) for _t, rna, dna in tests]
            if all(isinstance(a, (int, float)) and a
                   and isinstance(b, (int, float)) for a, b in vals):
                f = [b / a for a, b in vals]
                if near(f[0], f[-1]) and len(f) > 1 and vals[0] != vals[1]:
                    return p, "S", f[0]
            if len(vals) > 1 and all(isinstance(a, (int, float))
                                     and isinstance(b, (int, float))
                                     for a, b in vals):
                off = [b - a for a, b in vals]
                if near(off[0], off[-1]) and vals[0] != vals[1]:
                    return p, "O", round(off[0], 6)
        for rgb in (("r", "g", "b"), ("horr", "horg", "horb"),
                    ("specr", "specg", "specb")):
            if is_array and len(tests[0][1]) == 3 and all(
                    near([dna.get(c) for c in rgb], rna)
                    for _t, rna, dna in tests):
                return "+".join(rgb), "v", None
        return None
    if prop_type == "ENUM" and not is_flag:
        for p in sorted(common):
            if all(dna.get(p) == rna for _t, rna, dna in tests):
                return p, "s", None
    if prop_type == "STRING":
        for p in sorted(common):
            if all(dna.get(p) == rna for _t, rna, dna in tests):
                return p, "s", None
        for p in sorted(common, key=lambda x: (x.count("."), x)):
            # the number of a vertex group, 0 = none ("zz" is the first one)
            if base.get(p, 0) == 0 and all(
                    dna.get(p) == 1 for _t, _r, dna in tests):
                return p, "g", None
        return None
    if prop_type == "POINTER":
        for p in sorted(common):
            v = tests[0][2].get(p)
            if isinstance(v, list) and v and v[0] == "ID":
                return p, "r", None
        return None
    ints = [p for p in sorted(common, key=lambda x: (x.count("."), x))
            if isinstance(base.get(p, 0), int)
            and all(isinstance(dna.get(p, 0), int) for _t, _r, dna in tests)]
    if not ints:
        return None
    p = ints[0]
    b0 = base.get(p, 0)
    if prop_type == "BOOLEAN" and not is_array:
        _t, rna, dna = tests[0]
        mask = dna.get(p, 0) ^ b0
        on = dna.get(p, 0) if rna else b0
        return p, "b", [mask, not (on & mask)]
    if prop_type == "BOOLEAN":
        masks = [dna.get(p, 0) ^ b0 for _t, _r, dna in tests]
        rna0 = base_rna[0]
        return p, "B", [masks, bool(b0 & masks[0]) != bool(rna0)]
    if is_flag:
        none = [dna.get(p, 0) for t, _r, dna in tests if t == "<none>"]
        zero = none[0] if none else 0
        return p, "E", {str(dna.get(p, 0) ^ zero): r[0]
                        for t, r, dna in tests
                        if t != "<none>" and dna.get(p, 0) != zero}
    mask = 0
    for _t, _r, dna in tests:
        mask |= dna.get(p, 0) ^ b0
    table = {str(b0 & mask if mask else b0): base_rna}
    for _t, r, dna in tests:
        table.setdefault(str(dna.get(p, 0) & mask), r)
    # third item: bits of the field that no enum value changes
    return p, "e", [mask, table, b0 & ~mask]


class Probe:
    """Collects variants of one RNA struct and infers its field map."""

    def __init__(self, bpy):
        self.bpy = bpy
        self.path = os.path.join(tempfile.mkdtemp(prefix="b2c_probe_"), "p.blend")
        self.maps = {}
        self.classes = {}  # probe key -> DNA struct name
        self.unmapped = []
        self.menu_inputs = {}

    def reset(self):
        bpy = self.bpy
        bpy.ops.wm.read_factory_settings(use_empty=True)
        me = bpy.data.meshes.new("m")
        me.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
        me.uv_layers.new(name="zz")
        self.obj = bpy.data.objects.new("o", me)
        self.obj.vertex_groups.new(name="zz")
        bpy.context.collection.objects.link(self.obj)

        def ob(name, data):
            x = bpy.data.objects.new(name, data)
            bpy.context.collection.objects.link(x)
            return x
        self.t_mesh = ob("T_mesh", bpy.data.meshes.new("tm"))
        cu = bpy.data.curves.new("T_curve", "CURVE")
        self.t_curve = ob("T_curveob", cu)
        self.t_arm = ob("T_arm", bpy.data.armatures.new("ta"))
        self.t_lat = ob("T_lat", bpy.data.lattices.new("tl"))
        self.t_cam = ob("T_cam", bpy.data.cameras.new("tc"))
        col = bpy.data.collections.new("T_col")
        col.objects.link(ob("T_colob", None))
        img = bpy.data.images.new("T_img", 4, 4)
        img.pack()
        self.targets = {
            "Object": None, "Collection": col, "Image": img,
            "Material": bpy.data.materials.new("T_mat"),
            "Text": bpy.data.texts.new("T_txt"),
            "Texture": bpy.data.textures.new("T_tex", "CLOUDS"),
            "World": bpy.data.worlds.new("T_world"),
        }

    def object_candidates(self):
        return [self.t_mesh, self.t_curve, self.t_arm, self.t_lat, self.t_cam]

    def run(self, key, make, find, groups=("",), only=None, skip=(),
            also=()):
        """make(name) -> RNA struct; find(exporter) -> {name: DNA struct}."""
        def keep(item):
            # data-blocks without users are not written to the file
            owner = getattr(item, "id_data", None)
            if owner is not None:
                owner.use_fake_user = True
            return item
        base = make("BASE")
        if base is None:
            return
        keep(base)
        plan = []
        n = 0
        for grp in groups:
            holder = base
            try:
                for part in filter(None, grp.split(".")):
                    holder = getattr(holder, part)
            except AttributeError:
                continue
            for prop in holder.bl_rna.properties:
                pid = prop.identifier
                attr = (grp + "." if grp else "") + pid
                if prop.is_readonly:
                    continue
                node = key.startswith("NODE/")
                if (pid in SKIP and pid not in also) or pid in skip or \
                        node and pid in SKIP_NODE:
                    if pid not in GENERAL:
                        self.unmapped.append((key, attr, "left out"))
                    continue
                if getattr(prop, "is_deprecated", False):
                    continue
                if only is not None and attr not in only:
                    continue
                try:
                    tests = variants(holder, prop, self.targets)
                    if prop.type == "POINTER" and \
                            prop.fixed_type.identifier == "Object":
                        tests = [("ptr", o) for o in self.object_candidates()]
                    default = plain(getattr(holder, pid))
                    known = default
                    if key == "SCENE":
                        # generated scripts reuse the startup scene
                        cur = self.bpy.context.scene
                        for part in filter(None, grp.split(".")):
                            cur = getattr(cur, part)
                        if not near(plain(getattr(cur, pid)), default):
                            known = None
                except Exception as e:
                    self.unmapped.append((key, attr, f"unreadable: {e}"))
                    continue
                if not tests:
                    self.unmapped.append((key, attr, "no test value"))
                done = []
                for tag, val in tests:
                    n += 1
                    name = "V%05d" % n
                    try:
                        item = keep(make(name))
                        h = item
                        for part in filter(None, grp.split(".")):
                            h = getattr(h, part)
                        setattr(h, pid, val)
                        got = plain(getattr(h, pid))
                    except Exception:
                        continue
                    want = plain(val)
                    if prop.type == "POINTER":
                        if not got:
                            continue
                        done = [(tag, got, name)]
                        break
                    if near(got, default) and not near(want, default):
                        continue  # not settable in this state
                    done.append((tag, got, name))
                if done:
                    plan.append((attr, prop.type,
                                 getattr(prop, "is_array", False),
                                 prop.type == "ENUM" and prop.is_enum_flag,
                                 default, known, done))
                elif tests:
                    self.unmapped.append((key, attr, "not settable"))
        # Blender marks the newest modifier or constraint as active. Make
        # one more, or the mark looks like the effect of the last property.
        tail = make("TAIL")
        if tail is not None:
            keep(tail)
        self.bpy.ops.wm.save_as_mainfile(filepath=self.path, check_existing=False)
        with open(self.path, "rb") as fh:
            exp = b2c.BlendExporter(fh.read())
        exp.open()
        try:
            found = find(exp)
            flat = {k: flatten(v) for k, v in found.items()}
            if "BASE" in found:
                item = found["BASE"]
                if key.startswith("CON/"):
                    item = b2c.safe_get(item, "data")
                self.classes[key] = type(item).__name__
        finally:
            exp.close()
        if "BASE" not in flat:
            self.unmapped.append((key, "*", "struct not found"))
            return
        entries = []
        for attr, ptype, is_arr, is_flag, default, known, done in plan:
            tests = [(t, r, flat[n]) for t, r, n in done if n in flat]
            if not tests:
                continue
            res = infer(ptype, is_arr, is_flag, default, flat["BASE"], tests)
            if res is None:
                self.unmapped.append((key, attr, "no single stored field"))
                continue
            entries.append([attr, res[0], res[1], res[2],
                            None if ptype == "POINTER" else known])
        # An enum that is the only user of a field reads the whole value;
        # sharing a field means it lives in some of the bits.
        users = {}
        for e in entries:
            users[e[1]] = users.get(e[1], 0) + 1
        for e in entries:
            if e[2] == "e" and e[3].pop() == 0 and users[e[1]] == 1:
                e[3][0] = 0
        if entries:
            self.maps[key] = entries

    def by_id(self, struct):
        def find(exp):
            return {b2c.obj_name(x): x for x in exp.list_struct(struct)}
        return find

    # -- probes -------------------------------------------------------------
    def modifiers(self):
        types = [i.identifier for i in self.bpy.types.Modifier.bl_rna
                 .properties["type"].enum_items]

        def find(exp):
            out = {}
            for ob in exp.list_struct("Object"):
                if b2c.obj_name(ob) != self.host.name:
                    continue
                cur = b2c.safe_get(b2c.safe_get(ob, "modifiers"), "first")
                while cur is not None:
                    m = b2c.safe_get(cur, "modifier")
                    out[b2c.cstr(b2c.safe_get(m, "name"))] = cur
                    cur = b2c.safe_get(m, "next")
            return out
        for t in types:
            if t in ("NODES", "FLUID", "PARTICLE_SYSTEM", "COLLISION",
                     "SOFT_BODY", "DYNAMIC_PAINT", "SURFACE", "CLOTH"):
                continue
            self.reset()
            self.host = self.obj
            if t.startswith("GREASE_PENCIL"):
                new = getattr(self.bpy.data, "grease_pencils_v3",
                              self.bpy.data.grease_pencils).new
                self.host = self.bpy.data.objects.new("host", new("gp"))
            elif t in ("MESH_TO_VOLUME", "VOLUME_DISPLACE"):
                self.host = self.bpy.data.objects.new(
                    "host", self.bpy.data.volumes.new("vol"))
            if self.host is not self.obj:
                if self.host.type != "VOLUME":
                    self.host.vertex_groups.new(name="zz")
                self.bpy.context.collection.objects.link(self.host)

            def make(name):
                try:
                    m = self.host.modifiers.new(name, t)
                except (TypeError, RuntimeError):
                    return None
                if m is not None:
                    m.show_viewport = m.show_render = False
                return m
            self.run("MOD/" + t, make, find,
                     skip={"show_viewport", "show_render", "show_in_editmode",
                           "show_on_cage", "use_apply_on_spline",
                           "use_pin_to_last"})

        self.reset()
        self.host = self.obj
        self.run("MODBASE", lambda n: self.obj.modifiers.new(n, "CAST"),
                 find, only={"show_viewport", "show_render", "show_in_editmode",
                             "show_on_cage"})

    def constraints(self):
        def find(exp):
            for ob in exp.list_struct("Object"):
                if b2c.obj_name(ob) == "o":
                    return {b2c.cstr(b2c.safe_get(c, "name")): c for c in
                            b2c.listbase_items(b2c.safe_get(ob, "constraints"))}
            return {}
        for item in self.bpy.types.Constraint.bl_rna.properties["type"].enum_items:
            t = item.identifier
            self.reset()

            def make(name):
                try:
                    c = self.obj.constraints.new(t)
                except Exception:
                    return None
                c.name = name
                return c
            self.run("CON/" + t, make, find, skip={"active", "enabled"})

    def nodes(self):
        bpy = self.bpy
        for tree_type, prefixes in (
                ("ShaderNodeTree", ("ShaderNode",)),
                ("GeometryNodeTree", ("GeometryNode", "FunctionNode",
                                      "ShaderNode")),
                ("CompositorNodeTree", ("CompositorNode",))):
            names = sorted(n for n in dir(bpy.types) if n.startswith(prefixes))
            for idname in names:
                if "NODE/" + idname in self.maps or idname.endswith("Tree"):
                    continue
                self.reset()
                scene = bpy.context.scene
                if tree_type == "CompositorNodeTree" and \
                        hasattr(scene, "node_tree"):  # before 5.0
                    scene.use_nodes = True
                    tree = scene.node_tree
                    tree.nodes.clear()
                else:
                    tree = bpy.data.node_groups.new("T_tree", tree_type)
                self.targets["NodeTree"] = bpy.data.node_groups.new(
                    "T_sub", tree_type)

                def make(name):
                    try:
                        node = tree.nodes.new(idname)
                    except RuntimeError:
                        return None
                    node.name = name
                    return node

                def find(exp):
                    embedded = [b2c.safe_get(x, "nodetree")
                                for x in exp.list_struct("Scene")]
                    for cls in ("bNodeTree", "NodeTree"):
                        for t in [x for x in embedded if x is not None] \
                                + exp.list_struct(cls):
                            if b2c.obj_name(t) in ("T_tree",
                                                   "Compositing Nodetree",
                                                   "Compositor Nodetree",
                                                   "Compositing Node Tree"):
                                return {b2c.cstr(b2c.safe_get(x, "name")): x
                                        for x in b2c.listbase_items(
                                            b2c.safe_get(t, "nodes"))}
                    return {}
                self.run("NODE/" + idname, make, find,
                         groups=("", "format") if idname ==
                         "CompositorNodeOutputFile" else ("",))

    def menus(self):
        """Menu inputs with fixed entries: a file stores only their number.
        One node per entry, then read back what was stored."""
        bpy = self.bpy
        self.reset()
        found = {}
        for tree_type in ("ShaderNodeTree", "GeometryNodeTree",
                          "CompositorNodeTree"):
            tree = bpy.data.node_groups.new("T_menus", tree_type)
            tree.use_fake_user = True
            for idname in sorted(n for n in dir(bpy.types) if n.startswith(
                    ("ShaderNode", "GeometryNode", "FunctionNode",
                     "CompositorNode"))):
                try:
                    first = tree.nodes.new(idname)
                except RuntimeError:
                    continue
                for i, sock in enumerate(first.inputs):
                    if sock.type != "MENU" or idname in found:
                        continue
                    try:
                        sock.default_value = "?"
                    except TypeError as e:
                        names = re.findall(r"'([^']*)'",
                                           str(e).split("not found in", 1)[-1])
                    for name in names if idname != \
                            "GeometryNodeMenuSwitch" else ():
                        node = tree.nodes.new(idname)
                        node.inputs[i].default_value = name
                        node.label = "|".join((idname, sock.identifier, name))
                tree.nodes.remove(first)
            self.bpy.ops.wm.save_as_mainfile(filepath=self.path,
                                             check_existing=False)
            with open(self.path, "rb") as fh:
                exp = b2c.BlendExporter(fh.read())
            exp.open()
            try:
                for t in exp.list_struct("bNodeTree"):
                    for node in b2c.listbase_items(b2c.safe_get(t, "nodes")):
                        label = b2c.cstr(b2c.safe_get(node, "label"))
                        if label.count("|") != 2:
                            continue
                        idname, ident, name = label.split("|")
                        for sock in b2c.listbase_items(node.inputs):
                            if b2c.cstr(sock.identifier) == ident:
                                self.menu_inputs.setdefault(
                                    idname, {}).setdefault(ident, {})[str(
                                        sock.default_value.value)] = name
            finally:
                exp.close()
            found = dict(self.menu_inputs)

    def data(self):
        bpy = self.bpy
        for t in ("POINT", "SUN", "SPOT", "AREA"):
            self.reset()
            self.run("LIGHT/" + t, lambda n: bpy.data.lights.new(n, t),
                     self.by_id("Lamp"))
        self.reset()
        self.run("CAMERA", lambda n: bpy.data.cameras.new(n),
                 self.by_id("Camera"), groups=("", "dof"),
                 skip={"lens_unit", "angle", "angle_x", "angle_y"})
        for t in ("CURVE", "SURFACE", "FONT"):
            self.reset()
            self.run("CURVE/" + t, lambda n: bpy.data.curves.new(n, t),
                     self.by_id("Curve"),
                     skip={"body"})
        self.reset()

        def spline(name):
            cu = bpy.data.curves.new(name, "CURVE")
            cu.dimensions = "3D"
            sp = cu.splines.new("NURBS")
            sp.points.add(7)
            return sp

        def find_spline(exp):
            return {b2c.obj_name(c): (b2c.listbase_items(
                b2c.safe_get(c, "nurb")) or [None])[0]
                for c in exp.list_struct("Curve")}
        self.run("SPLINE", spline, find_spline, skip={"hide"})

        self.reset()
        self.run("OBJECT", lambda n: bpy.data.objects.new(n, None),
                 self.by_id("Object"), only=set(OBJECT_ATTRS))
        self.reset()
        self.run("MATERIAL", lambda n: bpy.data.materials.new(n),
                 self.by_id("Material"),
                 skip={"use_nodes", "diffuse_color", "preview_render_type",
                       "use_preview_world", "paint_active_slot",
                       "paint_clone_slot"})
        self.reset()
        self.run("WORLD", lambda n: bpy.data.worlds.new(n),
                 self.by_id("World"), skip={"use_nodes"},
                 groups=("", "mist_settings", "light_settings"))
        self.reset()
        self.run("SPEAKER", lambda n: bpy.data.speakers.new(n),
                 self.by_id("Speaker"))
        self.reset()

        def scene(name):
            return bpy.data.scenes.new(name)
        self.run("SCENE", scene, self.by_id("Scene"),
                 groups=("",), only={
                     "frame_step", "gravity", "use_gravity",
                     "use_preview_range", "frame_preview_start",
                     "frame_preview_end", "show_subframe",
                     "sync_mode", "use_audio_scrub", "audio_volume",
                     "audio_distance_model", "audio_doppler_speed",
                     "audio_doppler_factor"})
        entries = self.maps.get("SCENE", [])
        for grp in SCENE_GROUPS:
            self.reset()
            self.run("SCENE", scene, self.by_id("Scene"), groups=(grp,),
                     skip=SCENE_SKIP)
            entries = entries + [e for e in self.maps.get("SCENE", [])
                                 if e not in entries]
        self.maps["SCENE"] = entries


    def object_with(self, name, data=None):
        ob = self.bpy.data.objects.new(
            name, data or self.bpy.data.meshes.new(name))
        self.bpy.context.collection.objects.link(ob)
        ob.use_fake_user = True
        if ob.type == "MESH":
            ob.vertex_groups.new(name="zz")
            ob.data.uv_layers.new(name="zz")
        return ob

    def animation(self):
        """Modifiers of F-Curves, and NLA strips."""
        for t in FMODIFIER_TYPES:
            self.reset()

            def make(name):
                curve = self.object_with(name).driver_add("location", 0)
                while curve.modifiers:
                    curve.modifiers.remove(curve.modifiers[0])
                return curve.modifiers.new(t)

            def find(exp):
                out = {}
                for ob in exp.list_struct("Object"):
                    adt = b2c.safe_get(ob, "adt")
                    for curve in b2c.listbase_items(
                            b2c.safe_get(adt, "drivers")) if adt else ():
                        out[b2c.obj_name(ob)] = b2c.listbase_items(
                            b2c.safe_get(curve, "modifiers"))[0]
                return out
            self.run("FMOD/" + t, make, find,
                     skip={"active", "is_valid"})
        self.reset()

        def strip(name):
            ob = self.object_with(name)
            ob.keyframe_insert("location", frame=1)
            ob.keyframe_insert("location", frame=11)
            action = ob.animation_data.action
            ob.animation_data.action = None
            return ob.animation_data.nla_tracks.new().strips.new(
                name, 1, action)

        def find_strip(exp):
            out = {}
            for ob in exp.list_struct("Object"):
                adt = b2c.safe_get(ob, "adt")
                for track in b2c.listbase_items(
                        b2c.safe_get(adt, "nla_tracks")) if adt else ():
                    out[b2c.obj_name(ob)] = b2c.listbase_items(
                        b2c.safe_get(track, "strips"))[0]
            return out
        self.run("STRIP", strip, find_strip,
                 skip={"action", "action_slot", "action_slot_handle",
                       "frame_start_ui", "frame_end_ui", "strip_time",
                       "influence", "last_slot_identifier",
                       "action_frame_start", "action_frame_end",
                       "frame_start", "frame_end", "scale", "repeat"})

    def bones(self):
        bpy = self.bpy

        def make(name):
            ob = self.object_with(name, bpy.data.armatures.new(name))
            ob.data.use_fake_user = True
            bpy.context.view_layer.objects.active = ob
            bpy.ops.object.mode_set(mode="EDIT")
            ob.data.edit_bones.new("bone").tail = (0, 0, 1)
            bpy.ops.object.mode_set(mode="OBJECT")
            return ob

        def find_bone(exp):
            return {b2c.obj_name(a): b2c.listbase_items(
                b2c.safe_get(a, "bonebase"))[0]
                for a in exp.list_struct("bArmature")
                if b2c.listbase_items(b2c.safe_get(a, "bonebase"))}

        def find_pose(exp):
            out = {}
            for ob in exp.list_struct("Object"):
                pose = b2c.safe_get(ob, "pose")
                items = b2c.listbase_items(
                    b2c.safe_get(pose, "chanbase")) if pose else ()
                if items:
                    out[b2c.obj_name(ob)] = items[0]
            return out
        self.reset()
        self.run("BONE", lambda n: make(n).data.bones[0], find_bone,
                 groups=("", "color"), also={"hide"}, skip={
                     "select_head", "select_tail", "head_radius_",
                     "bbone_custom_handle_start", "bbone_custom_handle_end"})
        self.reset()
        self.run("POSEBONE", lambda n: make(n).pose.bones[0], find_pose,
                 groups=("", "color"), skip={
                     "rotation_mode", "rotation_euler", "rotation_quaternion",
                     "rotation_axis_angle", "scale", "matrix", "matrix_basis",
                     "location", "bone_group", "bone_group_index"})
        self.reset()
        self.run("ARMATURE", lambda n: bpy.data.armatures.new(n),
                 self.by_id("bArmature"), skip={"use_mirror_x"})

    def physics(self):
        bpy = self.bpy
        self.reset()

        def soft(name):
            ob = self.object_with(name)
            return ob.modifiers.new("m", "SOFT_BODY").settings
        self.run("SOFTBODY", soft, self.by_id("Object"),
                 groups=("", "effector_weights"))
        self.reset()

        def collision(name):
            ob = self.object_with(name)
            ob.modifiers.new("m", "COLLISION")
            return ob.collision
        self.run("COLLISION", collision, self.by_id("Object"), skip={"use"})
        self.reset()

        def field(name):
            ob = self.object_with(name)
            with bpy.context.temp_override(object=ob, active_object=ob):
                bpy.ops.object.forcefield_toggle()
            return ob.field
        self.run("FIELD", field, self.by_id("Object"), skip={
            "source_object", "texture"}, also={"type"})

        def first_modifier(exp):
            return {name: b2c.safe_get(b2c.safe_get(ob, "modifiers"), "first")
                    for name, ob in self.by_id("Object")(exp).items()}

        def cloth(name):
            return self.object_with(name).modifiers.new("m", "CLOTH")
        self.reset()
        self.run("MOD/CLOTH", cloth, first_modifier, groups=(
            "", "settings", "collision_settings",
            "settings.effector_weights"), skip={
                "show_viewport", "show_render", "show_in_editmode",
                "show_on_cage", "use_apply_on_spline", "use_pin_to_last"})
        for t, part in (("DOMAIN", "domain_settings"),
                        ("FLOW", "flow_settings"),
                        ("EFFECTOR", "effector_settings")):
            self.reset()

            def make(name):
                m = self.object_with(name).modifiers.new("m", "FLUID")
                m.show_viewport = m.show_render = False
                m.fluid_type = t
                return m
            self.run("FLUID/" + t, make, first_modifier, groups=(
                (part, part + ".effector_weights") if t == "DOMAIN"
                else (part,)), skip=FLUID_CACHE)
        self.reset()
        self.run("PARTICLES", lambda n: bpy.data.particles.new(n),
                 self.by_id("ParticleSettings"), also={"type"},
                 groups=("", "effector_weights"), skip={
                     "active_dupliweight", "active_instanceweight"})

        def system(name):
            ob = self.object_with(name)
            ob.data.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [],
                                [(0, 1, 2)])
            ob.modifiers.new(name, "PARTICLE_SYSTEM")
            return ob.particle_systems[0]

        def find_system(exp):
            out = {}
            for ob in exp.list_struct("Object"):
                items = b2c.listbase_items(b2c.safe_get(ob, "particlesystem"))
                if items:
                    out[b2c.obj_name(ob)] = items[0]
            return out
        self.reset()
        self.run("PARTICLESYSTEM", system, find_system,
                 skip={"settings", "use_hair_dynamics"})

    def other_data(self):
        bpy = self.bpy
        for key, coll, struct, groups in (
                ("LATTICE", "lattices", "Lattice", ("",)),
                ("META", "metaballs", "MetaBall", ("",)),
                ("VOLUME", "volumes", "Volume", ("", "display", "render"))):
            self.reset()
            self.run(key, getattr(bpy.data, coll).new, self.by_id(struct),
                     groups=groups, skip={"points_u", "points_v", "points_w"})
        self.reset()

        def element(name):
            data = bpy.data.metaballs.new(name)
            data.use_fake_user = True
            return data.elements.new()
        self.run("METAELEMENT", element, lambda exp: {
            b2c.obj_name(m): b2c.listbase_items(b2c.safe_get(m, "elems"))[0]
            for m in exp.list_struct("MetaBall")
            if b2c.listbase_items(b2c.safe_get(m, "elems"))},
            also={"type", "hide"})
        for t in ("SPHERE", "PLANE", "VOLUME"):
            self.reset()
            if t not in [i.identifier for i in bpy.types.LightProbe.bl_rna
                         .properties["type"].enum_items]:
                continue
            self.run("PROBE/" + t, lambda n: bpy.data.lightprobes.new(n, t),
                     self.by_id("LightProbe"))
        for t in TEXTURE_TYPES:
            self.reset()
            self.run("TEXTURE/" + t, lambda n: bpy.data.textures.new(n, t),
                     self.by_id("Tex"), skip={"use_nodes"})
        self.reset()
        self.run("COLLECTION", lambda n: bpy.data.collections.new(n),
                 self.by_id("Collection"), also={"color_tag"},
                 skip={"active_exporter_index"})
        self.reset()
        self.run("VIEWLAYER", bpy.context.scene.view_layers.new,
                 lambda exp: {b2c.cstr(b2c.safe_get(v, "name")): v
                              for s in exp.list_struct("Scene")
                              for v in b2c.listbase_items(
                                  b2c.safe_get(s, "view_layers"))},
                 groups=("", "eevee"), skip={"active_lightgroup_index",
                                             "active_aov_index"})


def cmd_probe(out):
    import bpy
    p = Probe(bpy)
    p.animation()
    p.bones()
    p.physics()
    p.other_data()
    p.data()
    p.modifiers()
    p.constraints()
    p.nodes()
    p.menus()
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({"blender": bpy.app.version_string, "maps": p.maps, "classes": p.classes,
                   "menus": p.menu_inputs,
                   "unmapped": p.unmapped}, fh, indent=1)
    print("%s: %d structs, %d properties mapped, %d not mapped -> %s" % (
        bpy.app.version_string, len(p.maps),
        sum(map(len, p.maps.values())), len(p.unmapped), out))
    sys.stdout.flush()
    os._exit(0)


def split_versions(merged, probes):
    """Many node settings became inputs in Blender 5.0, but files still hold
    the old fields. Such nodes get maps of their own for older files ("@4")."""
    def attrs(pr, key):
        return {e[0] for e in pr["maps"].get(key, [])}
    new = [p for p in probes if int(p["blender"].split(".")[0]) >= 5]
    old = [p for p in probes if p not in new]
    for key in [k for k in merged if k.startswith("NODE/")]:
        now = set().union(*(attrs(p, key) for p in new))
        before = set().union(*(attrs(p, key) for p in old))
        if before - now and any(key in p["maps"] for p in new):
            merged[key + "@4"] = [copy.deepcopy(e) for e in merged[key]
                                  if e[0] in before]
            merged[key] = [e for e in merged[key] if e[0] in now]


def merge(probes):
    merged = {}
    for pr in probes:
        for key, entries in pr["maps"].items():
            have = merged.setdefault(key, [])
            for e in entries:
                same = [h for h in have if h[0] == e[0] and h[1] == e[1]]
                if not same:
                    have.append(list(e))
                    continue
                h = same[0]
                if h[4] != e[4]:
                    h[4] = None  # default differs by version: always emit
                if h[2] == e[2] == "e":
                    for val, ident in e[3][1].items():
                        cur = h[3][1].get(val)
                        if cur is None:
                            h[3][1][val] = ident
                        elif cur != ident and ident not in (
                                cur if isinstance(cur, list) else [cur]):
                            # renamed between versions: try both
                            h[3][1][val] = (cur if isinstance(cur, list)
                                            else [cur]) + [ident]
    split_versions(merged, probes)
    # Scene settings are always written if they differ from the startup
    # scene, so leave out those that the newest version does not have, and
    # flags that any version lacks: their bit exists there, without meaning.
    if "SCENE" in merged:
        common = set.intersection(*(
            {e[0] for e in pr["maps"].get("SCENE", [])} for pr in probes))
        merged["SCENE"] = [e for e in merged["SCENE"] 
                           if e[0] in common or e[2] not in "bBE"
                           and e in probes[0]["maps"]["SCENE"]]
    for key, entries in merged.items():
        for i, e in enumerate(entries):
            e[1] = OVERRIDE_PATHS.get((key, e[0]), e[1])
            entries[i] = OVERRIDE_ENTRIES.get((key, e[0]), e)
            if e[2] == "b" and (key, e[1]) in NOISE_BITS:
                e[3][0] &= ~NOISE_BITS[key, e[1]]
            if key.startswith("NODE/") and e[0] == "mute":
                # output nodes also change the "active output" bit
                entries[i] = ["mute", "flag", "b", [512, False], False]
            if e[0] == "is_active_output":
                e[4] = None  # depends on the other output nodes: always emit
        merged[key] = [e for e in entries if (key, e[0]) not in DROP_ENTRIES
                       and not (key == "FLUID/DOMAIN"
                                and e[0].split(".")[-1] in FLUID_CACHE)]
        merged[key] += FALLBACK_ENTRIES.get(key, [])
    for (key, attr), entry in OVERRIDE_ENTRIES.items():
        if key in merged and attr not in [
                e[0].split("|")[0] for e in merged[key]]:
            merged[key].append(entry)
    merged = factor(merged)
    for (key, attr), path in OVERRIDE_PATHS.items():
        for e in merged.get(key, []) if key.endswith("*") else ():
            if e[0] == attr:
                e[1] = path
    for (key, attr), entry in OVERRIDE_ENTRIES.items():
        if key.endswith("*") and key in merged and attr not in [
                e[0].split("|")[0] for e in merged[key]]:
            merged[key].append(entry)
    for (key, attr), table in OVERRIDE_VALUES.items():
        for e in merged.get(key, []):
            if e[0] == attr:
                e[3][1] = table
    return merged


def factor(merged):
    """Move entries shared by most structs of a group to a '<group>/*' key."""
    for group in ("NODE", "CON", "MOD", "LIGHT", "CURVE", "TEXTURE", "PROBE",
                  "FMOD"):
        keys = [k for k in merged if k.startswith(group + "/")]
        count = {}
        for k in keys:
            for e in merged[k]:
                count.setdefault(repr(e), []).append((k, e))
        shared = [v[0][1] for v in count.values() if len(v) > 0.7 * len(keys)]
        if not shared:
            continue
        for k in keys:
            merged[k] = [e for e in merged[k] if e not in shared]
        merged[group + "/*"] = shared
    return {k: v for k, v in merged.items() if v}


def freeze(v, top=False):
    if isinstance(v, dict):
        return {int(k): freeze(x) for k, x in v.items()}
    if isinstance(v, list):
        return tuple(freeze(x) for x in v)
    if isinstance(v, float):
        return float("%.7g" % v)
    return v


def cmd_write(files):
    probes = []
    for f in files:
        with open(f, encoding="utf-8") as fh:
            probes.append(json.load(fh))
    merged = merge(probes)
    lines = [BEGIN,
             "# Measured with tools/generate_field_maps.py on Blender "
             + ", ".join(p["blender"] for p in probes) + ". Do not edit by hand.",
             "DNA_CLASS_TYPES = {"]
    classes = {}
    for pr in reversed(probes):
        classes.update({v: k for k, v in pr["classes"].items()
                        if k.startswith(("MOD/", "CON/")) and v != "NoneType"})
    lines += ["    %r: %r," % kv for kv in sorted(classes.items())]
    nodes = sorted({k[5:] for pr in probes for k in pr["classes"]
                    if k.startswith("NODE/")})
    lines += ["}", "KNOWN_NODE_TYPES = set(\"\"\""]
    lines += textwrap.wrap(" ".join(nodes), 78)
    lines += ["\"\"\".split())",
              "# Menu inputs of nodes: {node: {input: {stored: entry}}}",
              "MENU_INPUTS = {"]
    menus = {}
    for pr in reversed(probes):
        for idname, inputs in pr["menus"].items():
            for ident, table in inputs.items():
                menus.setdefault(idname, {}).setdefault(ident, {}).update(
                    {int(k): v for k, v in table.items()})
    for idname in sorted(menus):
        lines.append("    %r: {" % idname)
        lines += ["        %r: %r," % kv for kv in menus[idname].items()]
        lines.append("    },")
    lines += ["}", "FIELD_MAPS = {"]
    for key in sorted(merged):
        lines.append("    %r: (" % key)
        for e in merged[key]:
            txt = pprint.pformat(freeze(e), width=10 ** 6, compact=True)
            lines.append("        %s," % txt)
        lines.append("    ),")
    lines += ["}", END]
    path = os.path.join(ROOT, "main.py")
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    a, b = src.index(BEGIN), src.index(END) + len(END)
    src = src[:a] + "\n".join(lines) + src[b:]
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(src)
    print("wrote %d structs / %d properties to %s" % (
        len(merged), sum(map(len, merged.values())), path))


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "probe":
        cmd_probe(sys.argv[2])
    elif len(sys.argv) >= 3 and sys.argv[1] == "write":
        cmd_write(sys.argv[2:])
    else:
        print(__doc__)
        raise SystemExit(2)
