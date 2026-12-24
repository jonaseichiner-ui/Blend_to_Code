"""One small scene per feature: build, convert, run the script, compare.

Each `build_*` returns a function that reads the values that must survive.
Needs the `bpy` package (pip install bpy), skipped without it.
"""

import os
import wave

import pytest

pytest.importorskip("bpy")
import bpy  # noqa: E402

from scenes import add, cube_mesh, new_scene, node_input  # noqa: E402
from test_roundtrip import b2c, convert, run  # noqa: E402

D = bpy.data


def ob(name="Cube"):
    return D.objects[name]


def cube(name="Cube", **kwargs):
    obj = add(name, cube_mesh(name), **kwargs)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    return obj


def name_of(block):
    return block.name if block else None


def values(owner, *names):
    """Properties as plain values, which can be compared."""
    out = []
    for path in names:
        v = owner
        for part in path.split("."):
            v = getattr(v, part)
        if isinstance(v, bpy.types.ID):
            v = v.name
        elif not isinstance(v, (str, int, float, bool, type(None), set)):
            v = [round(x, 5) if isinstance(x, float) else x for x in v]
        out.append(round(v, 5) if isinstance(v, float) else v)
    return out


def curves_of(owner):
    """F-Curves of the active action, in all versions."""
    data = owner.animation_data
    action = data.action
    if hasattr(action, "layers") and action.layers:
        bags = action.layers[0].strips[0].channelbags
        return next(b.fcurves for b in bags if b.slot == data.action_slot)
    return action.fcurves


def build_lattice():
    la = D.lattices.new("L")
    la.points_u = 3
    la.interpolation_type_u = "KEY_LINEAR"
    la.use_outside = True
    obj = add("L", la)
    la.points[4].co_deform = (1, 2, 3)
    obj.vertex_groups.new(name="Empty")
    obj.vertex_groups.new(name="Some").add([1, 5], .25, "REPLACE")
    la.vertex_group = "Some"
    obj.shape_key_add(name="Basis")
    obj.shape_key_add(name="Up").data[2].co = (0, 0, 9)
    return lambda: (
        values(D.lattices["L"], "points_u", "interpolation_type_u",
               "use_outside", "vertex_group"),
        [values(p, "co_deform") for p in D.lattices["L"].points],
        [g.name for g in ob("L").vertex_groups],
        [[(g.group, g.weight) for g in p.groups]
         for p in D.lattices["L"].points],
        [(k.name, [tuple(p.co) for p in k.data])
         for k in D.lattices["L"].shape_keys.key_blocks])


def build_metaball():
    mb = D.metaballs.new("M")
    add("M", mb)
    mb.threshold, mb.resolution, mb.render_resolution = .3, .2, .1
    mb.update_method = "FAST"
    mb.materials.append(D.materials.new("X"))
    for i, kind in enumerate(("BALL", "CAPSULE", "PLANE", "ELLIPSOID", "CUBE")):
        el = mb.elements.new(type=kind)
        el.co, el.size_x, el.size_z = (i, 0, 1), .3 + i, 2
        el.use_negative, el.hide = kind == "CUBE", kind == "PLANE"
        el.rotation = (.5, .5, .5, .5)
    return lambda: (
        values(D.metaballs["M"], "threshold", "resolution",
               "render_resolution", "update_method"),
        [m.name for m in D.metaballs["M"].materials],
        [values(e, "type", "co", "size_x", "size_y", "size_z", "use_negative",
                "hide", "rotation", "stiffness", "radius")
         for e in D.metaballs["M"].elements])


def build_surface():
    bpy.ops.surface.primitive_nurbs_surface_surface_add()
    surf = bpy.context.object
    surf.name = surf.data.name = "S"
    surf.data.splines[0].points[5].co = (0, 0, 3, 2)
    bpy.ops.surface.primitive_nurbs_surface_torus_add()
    torus = bpy.context.object
    torus.name = torus.data.name = "T"
    return lambda: [
        [(values(s, "type", "point_count_u", "point_count_v", "order_u",
                 "order_v", "use_cyclic_u", "use_cyclic_v", "resolution_u"),
          [tuple(p.co) for p in s.points]) for s in D.curves[n].splines]
        for n in "ST"]


def build_curve_keys():
    bpy.ops.curve.primitive_bezier_curve_add()
    obj = bpy.context.object
    obj.name = obj.data.name = "C"
    path = obj.data.splines.new("NURBS")
    path.points.add(3)
    obj.shape_key_add(name="Basis")
    key = obj.shape_key_add(name="K")
    key.data[0].co, key.data[1].handle_left = (3, 3, 3), (9, 0, 0)
    key.data[3].co, key.data[3].radius = (4, 4, 4), 2
    key.value = .5
    key.keyframe_insert("value", frame=5)
    return lambda: (
        [[tuple(p.co) for p in k.data] + [k.name, k.value]
         for k in D.curves["C"].shape_keys.key_blocks],
        [(c.data_path, [tuple(p.co) for p in c.keyframe_points])
         for c in curves_of(D.curves["C"].shape_keys)])


def build_text():
    text = D.curves.new("T", "FONT")
    add("T", text)
    text.body = "abc \u00e4 def\nx"
    for i, style in ((1, "use_bold"), (2, "use_italic"), (4, "use_underline"),
                     (5, "use_small_caps"), (6, "use_small_caps")):
        setattr(text.body_format[i], style, True)
    text.materials.append(D.materials.new("A"))
    text.materials.append(D.materials.new("B"))
    text.body_format[3].material_index = 1
    text.body_format[6].kerning = 2
    bpy.context.view_layer.objects.active = ob("T")
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.font.textbox_add()
    bpy.ops.object.mode_set(mode="OBJECT")
    text.text_boxes[0].width, text.text_boxes[1].x = 3, 5
    text.overflow = "SCALE"
    return lambda: (
        values(D.curves["T"], "body", "overflow"),
        [values(c, "use_bold", "use_italic", "use_underline",
                "use_small_caps", "material_index", "kerning")
         for c in D.curves["T"].body_format],
        [values(b, "x", "y", "width", "height")
         for b in D.curves["T"].text_boxes])


def build_font():
    folder = bpy.utils.system_resource("DATAFILES", path="fonts")
    font = D.fonts.load(os.path.join(folder, "DejaVuSansMono.woff2"))
    font.pack()
    text = D.curves.new("T", "FONT")
    text.body, text.font, text.font_bold = "MWiii", font, font
    add("T", text)
    return lambda: (
        D.curves["T"].font.name, D.curves["T"].font_bold.name,
        D.curves["T"].font_italic.name, D.curves["T"].font.packed_file.size,
        [round(x, 4) for x in ob("T").evaluated_get(
            bpy.context.evaluated_depsgraph_get()).dimensions])


def build_speaker(tmp_path):
    path = str(tmp_path / "tone.wav")
    with wave.open(path, "wb") as fh:
        fh.setparams((1, 2, 8000, 0, "NONE", ""))
        fh.writeframes(bytes(4000))
    try:
        sound = D.sounds.load(path)
    except RuntimeError:
        pytest.skip("this bpy package has no sound support")
    sound.pack()
    speaker = D.speakers.new("S")
    speaker.sound, speaker.volume = sound, .5
    add("S", speaker)
    return lambda: (D.speakers["S"].sound.name, D.speakers["S"].volume,
                    D.sounds[0].packed_file.size)


def build_hair():
    hair = D.hair_curves.new("H")
    hair.add_curves([3, 4])
    for i, p in enumerate(hair.points):
        p.position, p.radius = (i, 1, i * .5), .1 * i
    hair.attributes.new("tint", "FLOAT", "CURVE").data[1].value = 7
    hair.materials.append(D.materials.new("X"))
    hair.surface = cube()
    hair.surface_uv_map = "UVMap"
    add("H", hair)
    return lambda: (
        [c.points_length for c in D.hair_curves["H"].curves],
        [values(p, "position", "radius") for p in D.hair_curves["H"].points],
        [d.value for d in D.hair_curves["H"].attributes["tint"].data],
        values(D.hair_curves["H"], "surface", "surface_uv_map"),
        [m.name for m in D.hair_curves["H"].materials])


def build_points():
    cloud = D.pointclouds.new("P")
    if hasattr(cloud, "resize"):
        cloud.resize(6000)
    else:
        scope = {"bpy": bpy}
        for helper in ("_begin", "_end", "_points"):
            exec(b2c.SCRIPT_HELPERS[helper], scope)
        scope["_points"](cloud, 6000)
    cloud.points.foreach_set("co", [i * .25 for i in range(18000)])
    cloud.attributes.new("radius", "FLOAT", "POINT").data[5].value = 3
    add("P", cloud)
    return lambda: [values(p, "co", "radius")
                    for p in D.pointclouds["P"].points[:]]


def build_probes():
    for kind in ("SPHERE", "PLANE", "VOLUME"):
        probe = D.lightprobes.new(kind, kind)
        add(kind, probe)
        probe.show_influence = False
        probe.data_display_size = .3
    group = D.collections.new("Visible")
    group.use_fake_user = True
    D.lightprobes["PLANE"].visibility_collection = group
    D.lightprobes["VOLUME"].surfel_density = 7
    return lambda: (
        [values(p, "name", "type", "show_influence", "visibility_collection",
                "data_display_size") for p in D.lightprobes],
        D.lightprobes["VOLUME"].surfel_density)


def build_volume():
    volume = D.volumes.new("V")
    volume.filepath = "//smoke_0001.vdb"
    volume.display.density, volume.render.step_size = .4, .2
    volume.materials.append(D.materials.new("X"))
    add("V", volume)
    return lambda: values(D.volumes["V"], "filepath", "display.density",
                          "render.step_size") + [len(D.volumes["V"].materials)]


def build_view_layers():
    scene = bpy.context.scene
    layer = bpy.context.view_layer
    a, b, c = (D.collections.new(n) for n in "ABC")
    scene.collection.children.link(a)
    a.children.link(b)
    scene.collection.children.link(c)
    a.instance_offset, a["x"], a.color_tag = (1, 2, 3), 3, "COLOR_03"
    cube(collection=b)
    cube("Hidden").hide_set(True)
    cube("Shown")
    second = scene.view_layers.new("Second")
    layer.name, layer.use_pass_z, layer.samples = "Main", True, 3
    layer.layer_collection.children["A"].exclude = True
    layer.layer_collection.children["A"].children["B"].exclude = False
    second.layer_collection.children["A"].exclude = True
    second.layer_collection.children["C"].holdout = True
    second.aovs.add().name = "Mask"
    second.material_override = D.materials.new("Over")
    layer.objects.active = ob("Hidden")
    layer["note"] = "x"
    scene["mine"] = 5

    def flags(item):
        return [values(item, "name", "exclude", "holdout", "hide_viewport")] + [
            flags(c) for c in item.children]
    return lambda: (
        [(values(v, "name", "use_pass_z", "samples", "material_override"),
          flags(v.layer_collection), name_of(v.objects.active),
          [a.name for a in v.aovs], v.get("note"),
          [o.name for o in v.objects if o.hide_get(view_layer=v)])
         for v in bpy.context.scene.view_layers],
        values(D.collections["A"], "instance_offset", "color_tag"),
        D.collections["A"]["x"], bpy.context.scene["mine"])


def build_scene():
    s = bpy.context.scene
    cam = add("Cam", D.cameras.new("Cam"))
    s.timeline_markers.new("A", frame=7).camera = cam
    s.timeline_markers.new("B", frame=-3)
    s.use_gravity, s.gravity = False, (0, 0, -3)
    s.cursor.location = (1, 2, 3)
    s.use_preview_range = True
    s.frame_preview_start, s.frame_preview_end, s.frame_step = 40, 50, 2
    s.render.filepath = "//out/x"
    w = s.world = D.worlds.new("W")
    w.mist_settings.use_mist, w.mist_settings.depth = True, 9
    w["a"] = 3
    return lambda: (
        [values(m, "name", "frame", "camera")
         for m in bpy.context.scene.timeline_markers],
        values(bpy.context.scene, "use_gravity", "gravity", "cursor.location",
               "use_preview_range", "frame_preview_start", "frame_preview_end",
               "frame_step", "render.filepath", "world",
               "world.mist_settings.use_mist", "world.mist_settings.depth"),
        bpy.context.scene.world["a"])


def build_cycles():
    s = bpy.context.scene
    if not hasattr(s, "cycles"):
        pytest.skip("this bpy package has no Cycles")
    s.render.engine = "CYCLES"
    s.cycles.samples, s.cycles.max_bounces = 77, 5
    s.cycles.pixel_filter_type = "GAUSSIAN"
    s.cycles.use_adaptive_sampling = False
    light = D.lights.new("L", "AREA")
    add("L", light)
    light.cycles.max_bounces = 3
    w = s.world = D.worlds.new("W")
    w.cycles.sampling_method, w.cycles.max_bounces = "NONE", 7
    s.view_layers[0].cycles.use_denoising = False
    cube().cycles.motion_steps = 3
    return lambda: (
        values(bpy.context.scene, "render.engine", "cycles.samples",
               "cycles.max_bounces", "cycles.pixel_filter_type",
               "cycles.use_adaptive_sampling", "world.cycles.sampling_method",
               "world.cycles.max_bounces"),
        D.lights["L"].cycles.max_bounces, ob().cycles.motion_steps,
        ob().get("cycles") is None or bpy.app.version < (5, 0),
        bpy.context.scene.view_layers[0].cycles.use_denoising)


def build_textures():
    tex = D.textures.new("Cl", "CLOUDS")
    tex.noise_scale, tex.use_color_ramp = .7, True
    tex.color_ramp.elements.new(.3).color = (1, 0, 0, 1)
    img = D.textures.new("Im", "IMAGE")
    img.image, img.repeat_x = D.images.new("I", 4, 4), 3
    mod = cube().modifiers.new("D", "DISPLACE")
    mod.texture, mod.strength = tex, .4
    ob().modifiers.new("E", "DISPLACE").texture = img
    return lambda: (
        [name_of(m.texture) for m in ob().modifiers],
        values(D.textures["Cl"], "type", "noise_scale", "use_color_ramp"),
        [values(e, "position", "color")
         for e in D.textures["Cl"].color_ramp.elements],
        values(D.textures["Im"], "type", "image", "repeat_x"))


def build_particles():
    a, b = cube(), cube("Other")
    hair = add("Strand", cube_mesh("Strand"))
    for obj in (a, b):
        obj.vertex_groups.new(name="None")
        obj.vertex_groups.new(name="Dense").add([0, 1], 1, "REPLACE")
        obj.modifiers.new("P", "PARTICLE_SYSTEM")
    s = D.particles[0]
    s.name, s.count, s.type, s.hair_length = "Fur", 77, "HAIR", 2
    s.child_type, s.render_type, s.instance_object = "SIMPLE", "OBJECT", hair
    b.particle_systems[0].settings = s
    a.particle_systems[0].name = "Sys"
    a.particle_systems[0].vertex_group_density = "Dense"
    a.particle_systems[0].seed = 5
    a.modifiers.new("Q", "PARTICLE_SYSTEM")
    a.particle_systems[1].settings.lifetime = 12
    return lambda: [
        [values(p, "name", "seed", "vertex_group_density", "settings.count",
                "settings.type", "settings.hair_length", "settings.child_type",
                "settings.instance_object", "settings.lifetime")
         for p in ob(n).particle_systems] for n in ("Cube", "Other")] + [
        sorted(p.users for p in D.particles if p.users)]


def build_physics():
    cloth, soft, wall = cube(), cube("Soft"), cube("Wall")
    for obj in (cloth, soft):
        obj.vertex_groups.new(name="First")
        obj.vertex_groups.new(name="Pin").add([0], 1, "REPLACE")
    m = cloth.modifiers.new("C", "CLOTH")
    m.settings.mass, m.settings.tension_stiffness = 2, 33
    m.settings.vertex_group_mass = "Pin"
    m.collision_settings.distance_min = .03
    m.settings.effector_weights.gravity = .5
    m = soft.modifiers.new("S", "SOFT_BODY")
    m.settings.mass, m.settings.vertex_group_goal = 2, "Pin"
    m.settings.use_self_collision = True
    wall.modifiers.new("Co", "COLLISION")
    wall.collision.damping, wall.collision.use_culling = .3, False
    return lambda: (
        values(ob().modifiers[0], "settings.mass", "settings.tension_stiffness",
               "settings.vertex_group_mass", "collision_settings.distance_min",
               "settings.effector_weights.gravity"),
        values(ob("Soft").modifiers[0], "settings.mass",
               "settings.vertex_group_goal", "settings.use_self_collision"),
        values(ob("Wall").collision, "damping", "use_culling"))


def build_force_fields():
    wind, guide = add("Wind"), add("Vortex", location=(3, 0, 0))
    for obj, kind in ((wind, "WIND"), (guide, "VORTEX")):
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.forcefield_toggle()
        obj.field.type, obj.field.strength = kind, 7
    guide.field.use_max_distance, guide.field.distance_max = True, 4
    return lambda: [values(ob(n).field, "type", "strength",
                           "use_max_distance", "distance_max")
                    for n in ("Wind", "Vortex")]


def build_nla():
    obj = cube()
    for i, name in enumerate(("One", "Two", "Active")):
        obj.keyframe_insert("location", frame=1 + i)
        obj.location.x = i + 1
        obj.keyframe_insert("location", frame=10 + i)
        action = obj.animation_data.action
        action.name = name
        obj.animation_data.action = None
        if i < 2:
            track = obj.animation_data.nla_tracks.new()
            track.name = "Track" + name
            strip = track.strips.new("S" + name, 5 + i, action)
            strip.blend_type, strip.scale, strip.repeat = "ADD", 2, 1.5
            strip.blend_in = 2
            track.mute = bool(i)
    obj.animation_data.action = D.actions["Active"]
    if hasattr(obj.animation_data, "action_slot"):
        obj.animation_data.action_slot = D.actions["Active"].slots[0]
    return lambda: (
        [(t.name, t.mute, [values(
            s, "name", "action", "frame_start", "frame_end", "blend_type",
            "scale", "repeat", "blend_in", "action_frame_start",
            "action_frame_end") for s in t.strips])
         for t in ob().animation_data.nla_tracks],
        name_of(ob().animation_data.action), len(curves_of(ob())))


def build_curve_modifiers():
    obj = cube()
    obj.keyframe_insert("location", frame=1)
    obj.keyframe_insert("rotation_euler", frame=1)
    curves = curves_of(obj)
    kinds = ("NOISE", "CYCLES", "GENERATOR", "ENVELOPE", "LIMITS", "STEPPED")
    mods = [c.modifiers.new(k) for c, k in zip(curves, kinds)]
    mods[0].strength, mods[0].use_restricted_range = 3, True
    mods[0].frame_start, mods[0].frame_end = 4, 40
    mods[0].blend_in = 2
    mods[1].mode_before, mods[1].cycles_after = "MIRROR", 4
    mods[2].poly_order = 2
    mods[2].coefficients = (1, 2, 3)
    for frame in (5, 1, 9.5):
        mods[3].control_points.add(frame)
    # point.min = ... can crash Blender: its update takes the point for a
    # modifier and reads the memory behind it
    mods[3].control_points.foreach_set("min", (-2, -4, 0.1))
    mods[3].control_points.foreach_set("max", (3, 5, 7))
    mods[4].use_min_y, mods[4].min_y, mods[4].max_y = True, 2, 5
    mods[5].frame_step = 3
    curves[5].mute = True
    names = {"NOISE": ("strength", "use_restricted_range", "frame_start",
                       "frame_end", "blend_in"),
             "CYCLES": ("mode_before", "cycles_after"),
             "GENERATOR": ("poly_order", "coefficients"), "ENVELOPE": (),
             "LIMITS": ("use_min_y", "min_y", "max_y"),
             "STEPPED": ("frame_step",)}
    return lambda: [
        (m.type, values(m, *names[m.type]), c.mute,
         [values(p, "frame", "min", "max") for p in m.control_points]
         if m.type == "ENVELOPE" else 0)
        for c in curves_of(ob()) for m in c.modifiers]


def build_driver_curve():
    cube()
    plain = ob().driver_add("location", 0)
    plain.driver.expression = "frame"
    bent = ob().driver_add("location", 1)
    bent.driver.expression = "frame / 10"
    for m in list(bent.modifiers):  # default before Blender 5.0
        bent.modifiers.remove(m)
    bent.keyframe_points.clear()
    for frame in (0, 5, 8):
        bent.keyframe_points.insert(frame, frame ** 2)
    return lambda: [
        (c.driver.expression, [tuple(p.co) for p in c.keyframe_points],
         c.extrapolation) for c in ob().animation_data.drivers]


def build_bones():
    arm = D.armatures.new("A")
    rig = add("Rig", arm)
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode="EDIT")
    for i, name in enumerate("abc"):
        bone = arm.edit_bones.new(name)
        bone.head, bone.tail = (i, 0, 0), (i, 0, 1)
    bpy.ops.object.mode_set(mode="OBJECT")
    arm.display_type, arm.show_names, arm["n"] = "STICK", True, 4
    top = arm.collections.new("Top")
    arm.collections.new("Other").is_solo = True
    sub = arm.collections.new("Sub", parent=top)
    top.assign(arm.bones["a"])
    sub.assign(arm.bones["b"])
    top.is_visible, top["k"] = False, 1
    a, b = arm.bones["a"], arm.bones["b"]
    a.color.palette, a["bp"] = "THEME03", 2
    b.use_deform, b.bbone_segments, b.inherit_scale = False, 4, "NONE"
    pa, pb = rig.pose.bones["a"], rig.pose.bones["b"]
    pa.rotation_mode, pa["prop"], pa.lock_location[0] = "XYZ", .5, True
    pa.custom_shape, pa.custom_shape_scale_xyz = cube("Shape"), (2, 2, 2)
    pa.custom_shape_transform = pb
    pb.color.palette = "CUSTOM"
    pb.color.custom.normal = (1, 0, 0)
    pb.use_ik_limit_x, pb.ik_max_x = True, 1

    def hide_owner(bone):  # moved to the pose in Blender 5.0
        return bone if "hide" in bone.bl_rna.properties else bone.bone
    hide_owner(pb).hide, a.hide_select = True, True
    return lambda: (
        values(D.armatures["A"], "display_type", "show_names"),
        D.armatures["A"]["n"],
        sorted((c.name, name_of(c.parent), c.is_visible, c.is_solo,
                [x.name for x in c.bones], c.get("k"))
               for c in D.armatures["A"].collections_all),
        [values(x, "color.palette", "use_deform", "bbone_segments",
                "inherit_scale") + [x.get("bp")]
         for x in D.armatures["A"].bones],
        [values(x, "rotation_mode", "lock_location", "custom_shape",
                "custom_shape_scale_xyz", "color.palette",
                "color.custom.normal", "use_ik_limit_x", "ik_max_x")
         + [x.get("prop"), name_of(x.custom_shape_transform),
            hide_owner(x).hide, x.bone.hide_select]
         for x in ob("Rig").pose.bones])


def build_mesh_layers():
    me = cube().data
    for name in ("Second", "Third"):
        me.uv_layers.new(name=name)
    me.uv_layers["Second"].active_render = True
    me.uv_layers.active = me.uv_layers["Third"]
    for name in ("ca", "cb", "cc"):
        me.color_attributes.new(name, "FLOAT_COLOR", "POINT")
    me.color_attributes.active_color_name = "cb"
    me.color_attributes.render_color_index = 2
    for name in "AB":
        me.materials.append(D.materials.new(name))
    ob().active_material_index = 1
    return lambda: (
        [(u.name, u.active, u.active_render) for u in ob().data.uv_layers],
        ob().data.color_attributes.active_color_name,
        ob().data.color_attributes.render_color_index,
        ob().active_material_index)


def build_fluid():
    m = cube().modifiers.new("F", "FLUID")
    m.fluid_type = "DOMAIN"
    m.domain_settings.resolution_max = 48
    m = cube("Flow").modifiers.new("F", "FLUID")
    m.fluid_type = "FLOW"
    m.flow_settings.flow_type, m.flow_settings.temperature = "FIRE", 2
    return lambda: (
        values(ob().modifiers[0], "fluid_type",
               "domain_settings.resolution_max"),
        values(ob("Flow").modifiers[0], "fluid_type",
               "flow_settings.flow_type", "flow_settings.temperature"))


def curve_map(mapping):
    return (values(mapping, "use_clip", "extend", "clip_max_x", "black_level"),
            [[(round(p.location.x, 4), round(p.location.y, 4), p.handle_type)
              for p in c.points] for c in mapping.curves])


def bend(mapping, y=0.8):
    mapping.curves[0].points.new(0.4, y).handle_type = "VECTOR"
    mapping.curves[0].points[0].location = (0, 0.2)
    mapping.update()


def profile_of(profile):
    return [(round(p.location.x, 4), round(p.location.y, 4), p.handle_type_1,
             p.handle_type_2) for p in profile.points]


def shape_of(obj):
    """Vertices with all modifiers."""
    done = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    return [[round(c, 3) + 0.0 for c in v.co] for v in done.data.vertices]


def build_modifier_details():
    obj = cube()
    m = obj.modifiers.new("Wave", "WAVE")
    m.height, m.width = 0.3, 0.6
    add("Target", None).location = (0, 0, 1.5)
    bpy.context.view_layer.update()
    m = obj.modifiers.new("Hook", "HOOK")
    m.object = D.objects["Target"]
    m.vertex_indices_set([4, 5, 6])
    m.falloff_type = "CURVE"
    m.falloff_radius = 4
    m.center = (0, 0, 1)
    bend(m.falloff_curve)
    m.matrix_inverse = D.objects["Target"].matrix_world.inverted()
    D.objects["Target"].location.x = 1
    m = obj.modifiers.new("Warp", "WARP")
    m.falloff_type = "CURVE"
    bend(m.falloff_curve, 0.6)
    group = obj.vertex_groups.new(name="G")
    group.add([0, 1, 2], 0.5, "REPLACE")
    m = obj.modifiers.new("Edit", "VERTEX_WEIGHT_EDIT")
    m.vertex_group, m.falloff_type = "G", "CURVE"
    bend(m.map_curve)
    m = obj.modifiers.new("Bevel", "BEVEL")
    m.width, m.segments, m.profile_type = 0.2, 4, "CUSTOM"
    m.custom_profile.points.add(0.5, 0.2)
    m.custom_profile.update()
    m = obj.modifiers.new("Project", "UV_PROJECT")
    m.projector_count = 2
    m.projectors[1].object = D.objects["Target"]
    return lambda: (
        shape_of(ob()),
        [curve_map(ob().modifiers[n].falloff_curve) for n in ("Hook", "Warp")],
        curve_map(ob().modifiers["Edit"].map_curve),
        list(ob().modifiers["Hook"].vertex_indices),
        [[round(x, 4) for x in r] for r in ob().modifiers["Hook"].matrix_inverse],
        profile_of(ob().modifiers["Bevel"].custom_profile),
        [name_of(p.object) for p in ob().modifiers["Project"].projectors])


def build_bound_modifiers():
    cube("Cage", location=(0, 0, 0)).scale = (1.5, 1.5, 1.5)
    bpy.context.view_layer.update()
    for name, kind, operator in (
            ("Mesh", "MESH_DEFORM", "meshdeform_bind"),
            ("Surface", "SURFACE_DEFORM", "surfacedeform_bind")):
        obj = cube(name)
        m = obj.modifiers.new("D", kind)
        setattr(m, "object" if kind == "MESH_DEFORM" else "target", ob("Cage"))
        with bpy.context.temp_override(object=obj, active_object=obj):
            getattr(bpy.ops.object, operator)(modifier="D")
        assert m.is_bound
    # deformed by an armature after the binding
    rig = add("Rig", D.armatures.new("Rig"))
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode="EDIT")
    rig.data.edit_bones.new("Bone").tail = (0, 0, 1)
    bpy.ops.object.mode_set(mode="OBJECT")
    rig.pose.bones[0].location = (0.5, 0.25, 0)
    cage = ob("Cage")
    cage.vertex_groups.new(name="Bone").add(range(4), 1, "REPLACE")
    cage.modifiers.new("A", "ARMATURE").object = rig
    return lambda: [
        ([[round(c, 2) + 0.0 for c in v] for v in shape_of(ob(n))],
         ob(n).modifiers["D"].is_bound) for n in ("Mesh", "Surface")]


def build_curves_in_settings():
    scene = bpy.context.scene
    scene.view_settings.use_curve_mapping = True
    bend(scene.view_settings.curve_mapping)
    scene.world = D.worlds.new("W")
    scene.world.mist_settings.height = 3
    part = cube().modifiers.new("P", "PARTICLE_SYSTEM").particle_system.settings
    part.use_clump_curve = True
    bend(part.clump_curve)
    data = D.curves.new("Pipe", "CURVE")
    data.bevel_mode, data.bevel_depth = "PROFILE", 0.2
    data.bevel_profile.points.add(0.3, 0.3)
    data.bevel_profile.update()
    add("Pipe", data)
    tree = D.materials.new("M")
    tree.use_nodes, tree.use_fake_user = True, True
    mapping = tree.node_tree.nodes.new("ShaderNodeRGBCurve").mapping
    mapping.extend, mapping.use_clip = "HORIZONTAL", False
    mapping.black_level = (0.1, 0, 0)
    bend(mapping)
    return lambda: (
        curve_map(bpy.context.scene.view_settings.curve_mapping),
        bpy.context.scene.world.mist_settings.height,
        curve_map(ob().particle_systems[0].settings.clump_curve),
        profile_of(D.curves["Pipe"].bevel_profile),
        curve_map(next(n for n in D.materials["M"].node_tree.nodes
                       if n.bl_idname == "ShaderNodeRGBCurve").mapping))


def nodes_tree(name, inputs=()):
    """Geometry node group with a geometry output and more inputs."""
    tree = D.node_groups.new(name, "GeometryNodeTree")
    tree.interface.new_socket("Geometry", in_out="OUTPUT",
                              socket_type="NodeSocketGeometry")
    for label, kind in inputs:
        tree.interface.new_socket(label, in_out="INPUT", socket_type=kind)
    return tree, tree.nodes.new("NodeGroupInput"), tree.nodes.new("NodeGroupOutput")


def menu_items(node):
    """5.0 has the list on the node, older versions also in a definition."""
    return node.enum_items if hasattr(node, "enum_items") \
        else node.enum_definition.enum_items


def tree_of(tree):
    """Item lists, sockets, their values and links of a node tree."""
    out = []
    for n in sorted(tree.nodes, key=lambda n: n.name):
        pair = getattr(n, "paired_output", None)
        out.append((n.name, name_of(pair),
                    [(s.name, s.type, repr(getattr(s, "default_value", None))
                      if s.type in ("VALUE", "INT", "MENU", "BOOLEAN") else "")
                     for s in n.inputs],
                    [(s.name, s.type) for s in n.outputs]))
    def at(sockets, socket):
        return [s.identifier for s in sockets].index(socket.identifier)
    return out, sorted(
        (k.from_node.name, at(k.from_node.outputs, k.from_socket),
         k.to_node.name, at(k.to_node.inputs, k.to_socket)) for k in tree.links)


def build_node_zones():
    tree, _gin, gout = nodes_tree("Zones")
    new, link = tree.nodes.new, tree.links.new
    grid = new("GeometryNodeMeshLine")
    grid.inputs["Count"].default_value = 3
    # Repeat: moves the geometry by a value that grows
    first, last = new("GeometryNodeRepeatInput"), new("GeometryNodeRepeatOutput")
    first.pair_with_output(last)
    last.repeat_items.new("VECTOR", "Gone")
    last.repeat_items.new("FLOAT", "Step")
    last.repeat_items.remove(last.repeat_items["Gone"])
    first.inputs["Iterations"].default_value = 3
    first.inputs["Step"].default_value = 0.25
    move, double = new("GeometryNodeSetPosition"), new("ShaderNodeMath")
    double.operation = "MULTIPLY"
    double.inputs[1].default_value = 2
    offset = new("ShaderNodeCombineXYZ")
    link(grid.outputs[0], first.inputs["Geometry"])
    link(first.outputs["Geometry"], move.inputs["Geometry"])
    link(first.outputs["Step"], double.inputs[0])
    link(first.outputs["Step"], offset.inputs["X"])
    link(offset.outputs[0], move.inputs["Offset"])
    link(move.outputs[0], last.inputs["Geometry"])
    link(double.outputs[0], last.inputs["Step"])
    # Capture attribute: position before the scaling
    capture = new("GeometryNodeCaptureAttribute")
    capture.capture_items.new("FLOAT", "Value")
    capture.capture_items.new("VECTOR", "Where")
    link(last.outputs["Geometry"], capture.inputs["Geometry"])
    link(new("GeometryNodeInputPosition").outputs[0], capture.inputs["Where"])
    move2 = new("GeometryNodeSetPosition")
    link(capture.outputs["Geometry"], move2.inputs["Geometry"])
    link(capture.outputs["Where"], move2.inputs["Offset"])
    # Simulation
    first, last = (new("GeometryNodeSimulationInput"),
                   new("GeometryNodeSimulationOutput"))
    first.pair_with_output(last)
    last.state_items.new("FLOAT", "Age")
    last.state_items["Age"].attribute_domain = "FACE"
    first.inputs["Age"].default_value = 4
    link(move2.outputs[0], first.inputs["Geometry"])
    link(first.outputs["Geometry"], last.inputs["Geometry"])
    link(first.outputs["Age"], last.inputs["Age"])
    link(last.outputs["Geometry"], gout.inputs[0])
    if hasattr(bpy.types, "GeometryNodeForeachGeometryElementInput"):
        first = new("GeometryNodeForeachGeometryElementInput")
        last = new("GeometryNodeForeachGeometryElementOutput")
        first.pair_with_output(last)
        last.input_items.new("INT", "In")
        last.main_items.new("BOOLEAN", "Main")
        last.generation_items.new("FLOAT", "Made")
        last.generation_items["Made"].domain = "EDGE"
        first.inputs["In"].default_value = 7
        link(first.outputs["Element"], last.inputs["Geometry"])
    bake = new("GeometryNodeBake")
    bake.bake_items.new("FLOAT", "Extra")
    bake.bake_items["Extra"].attribute_domain = "FACE"
    if hasattr(bpy.types, "NodeClosureInput"):
        first, last = new("NodeClosureInput"), new("NodeClosureOutput")
        first.pair_with_output(last)
        last.input_items.new("FLOAT", "X")
        last.output_items.new("FLOAT", "Y")
        last.output_items["Y"].structure_type = "FIELD"
        link(first.outputs["X"], last.inputs["Y"])
        new("NodeCombineBundle").bundle_items.new("INT", "Part")
        new("FunctionNodeFormatString").format_items.new("INT", "Number")
    cube().modifiers.new("N", "NODES").node_group = tree
    return lambda: (tree_of(D.node_groups["Zones"]), shape_of(ob()))


def build_node_menus():
    tree, gin, gout = nodes_tree("Menus", (
        ("Shape", "NodeSocketMenu"), ("Number", "NodeSocketInt")))
    new, link = tree.nodes.new, tree.links.new
    menu, index = new("GeometryNodeMenuSwitch"), new("GeometryNodeIndexSwitch")
    items = menu_items(menu)
    items.new("Line")
    items.new("Grid")
    items.remove(items[0])
    items[0].name, items[0].description = "None", "Nothing at all"
    index.index_switch_items.new()
    link(gin.outputs["Shape"], menu.inputs["Menu"])
    link(gin.outputs["Number"], index.inputs["Index"])
    link(new("GeometryNodeMeshLine").outputs[0], menu.inputs["Line"])
    link(new("GeometryNodeMeshGrid").outputs[0], menu.inputs["Grid"])
    link(menu.outputs[0], index.inputs[3])
    link(index.outputs[0], gout.inputs[0])
    menu.inputs["Menu"].default_value = "Grid"
    tree.interface.items_tree["Shape"].default_value = "Line"
    # the same menu one group further up
    outer, gin, gout = nodes_tree("Outer", (("Which", "NodeSocketMenu"),))
    group = outer.nodes.new("GeometryNodeGroup")
    group.node_tree = tree
    group.inputs["Number"].default_value = 2
    outer.links.new(gin.outputs[0], group.inputs["Shape"])
    outer.links.new(group.outputs[0], gout.inputs[0])
    fixed = outer.nodes.new("GeometryNodeGroup")
    fixed.node_tree = tree
    fixed.inputs["Shape"].default_value = "Grid"
    outer.interface.items_tree["Which"].default_value = "Grid"
    for name, group, value in (("A", tree, 3), ("B", outer, 2)):
        m = cube(name).modifiers.new("N", "NODES")
        m.node_group = group
        socket = next(i for i in group.interface.items_tree
                      if i.in_out == "INPUT")
        if hasattr(m, "properties"):  # Blender 5.2+: by name
            value = getattr(m.properties.inputs, socket.identifier) \
                .bl_rna.properties["value"].enum_items[value - 2].identifier
        node_input(m, socket.identifier, value)
        if group is tree:
            node_input(m, group.interface.items_tree["Number"].identifier, 2)
    return lambda: (
        tree_of(D.node_groups["Menus"]), tree_of(D.node_groups["Outer"]),
        [(i.name, i.description) for i in menu_items(next(
            n for n in D.node_groups["Menus"].nodes
            if n.bl_idname == "GeometryNodeMenuSwitch"))],
        D.node_groups["Menus"].interface.items_tree["Shape"].default_value,
        D.node_groups["Outer"].interface.items_tree["Which"].default_value,
        len(shape_of(ob("A"))), len(shape_of(ob("B"))))


def build_group_interface():
    tree = D.node_groups.new("Face", "GeometryNodeTree")
    tree.use_fake_user = True
    face = tree.interface
    def new(name, kind, parent=None, **props):
        s = face.new_socket(name, in_out="INPUT", parent=parent,
                            socket_type="NodeSocket" + kind)
        for key, value in props.items():
            setattr(s, key, value)
    out = face.new_socket("Out", in_out="OUTPUT", socket_type="NodeSocketFloat")
    out.attribute_domain, out.default_attribute_name = "FACE", "heat"
    new("Factor", "Float", subtype="FACTOR", min_value=0, max_value=2,
        default_value=0.5, description="How much")
    new("Angle", "Vector", subtype="EULER", min_value=-1, hide_value=True)
    new("Count", "Int", min_value=1, max_value=9, default_value=3,
        hide_in_modifier=True, force_non_field=True)
    panel = face.new_panel("More", description="Rarely used",
                           default_closed=True)
    new("Id", "Int", panel, default_input="ID_OR_INDEX")
    inner = face.new_panel("Inner")
    face.move_to_parent(inner, panel, 1)
    new("Normal", "Vector", inner, default_input="NORMAL")
    new("Text", "String", default_value="abc")
    keys = ("description", "subtype", "min_value", "max_value", "hide_value",
            "hide_in_modifier", "force_non_field", "attribute_domain",
            "default_attribute_name", "default_input", "default_closed")

    def read():
        return [(i.name, i.item_type, i.parent.name, i.index, i.position,
                 [(k, values(i, k)) for k in keys if hasattr(i, k)],
                 repr(getattr(i, "default_value", None)))
                for i in D.node_groups["Face"].interface.items_tree]
    return read


def build_unused_data():
    """Data-blocks without an object, kept by a fake user."""
    mesh = cube_mesh("Spare")
    curve = D.curves.new("Path", "CURVE")
    curve.splines.new("POLY").points.add(2)
    curve.splines[0].hide = True
    lattice, ball = D.lattices.new("Grid"), D.metaballs.new("Ball")
    lattice.points_u = 4
    ball.elements.new().radius = 3
    rig = D.armatures.new("Rig")
    rig.use_mirror_x = True
    for block in (mesh, curve, lattice, ball, rig):
        block.use_fake_user = True
    return lambda: (
        len(D.meshes["Spare"].polygons), D.meshes["Spare"].use_fake_user,
        len(D.curves["Path"].splines[0].points),
        D.curves["Path"].splines[0].hide, D.lattices["Grid"].points_u,
        D.metaballs["Ball"].elements[0].radius, D.armatures["Rig"].use_mirror_x)


def action_curves(action):
    """[(slot, path, index, group, keys)] in all versions."""
    if hasattr(action, "slots"):
        bags = [(b.slot.identifier, b.fcurves) for layer in action.layers
                for b in layer.strips[0].channelbags]
    else:
        bags = [(action.id_root, action.fcurves)]
    return sorted((slot, c.data_path, c.array_index, name_of(c.group),
                   [tuple(k.co) for k in c.keyframe_points])
                  for slot, curves in bags for c in curves)


def build_unused_actions():
    rig = cube("Rig")
    for name, height in (("Walk", 1), ("Run", 2), ("Idle", 3)):
        rig.animation_data_clear()
        rig.location.z = height
        rig.keyframe_insert("location", frame=1, group="Move")
        rig.location.z = 0
        rig.keyframe_insert("location", frame=height * 10, group="Move")
        action = rig.animation_data.action
        action.name, action.use_fake_user = name, True
    walk = D.actions["Walk"]
    walk.use_frame_range = walk.use_cyclic = True
    walk.frame_start, walk.frame_end = 2, 40
    # one action for two objects, one of them no longer uses it
    other = cube("Other")
    other.animation_data_create().action = D.actions["Idle"]
    other.keyframe_insert("scale", frame=4)
    other.animation_data_clear()
    # an action that only a constraint uses
    limit = other.constraints.new("ACTION")
    limit.target, limit.action = rig, D.actions["Run"]
    limit.frame_end = 20
    return lambda: (
        [(a.name, a.use_fake_user, a.use_frame_range, a.use_cyclic,
          tuple(a.frame_range), action_curves(a)) for a in D.actions],
        name_of(ob("Rig").animation_data.action),
        name_of(ob("Other").constraints[0].action))


def build_late_settings():
    scene = bpy.context.scene
    scene.render.use_border = True
    scene.render.border_min_x, scene.render.border_max_y = 0.25, 0.75
    obj = cube()
    obj.shape_key_add(name="Basis")
    obj.shape_key_add(name="Rest").data[0].co.x = 5
    cloth = obj.modifiers.new("Cloth", "CLOTH")
    cloth.settings.rest_shape_key = obj.data.shape_keys.key_blocks["Rest"]
    other = cube("Other")
    other.modifiers.new("Hit", "COLLISION")
    other.collision.use = False
    ocean = other.modifiers.new("Ocean", "OCEAN")
    ocean.filepath, ocean.show_viewport = "//cache", False
    hair = other.modifiers.new("A", "PARTICLE_SYSTEM").particle_system
    hair.settings.type, hair.use_hair_dynamics = "HAIR", True
    other.modifiers.new("B", "PARTICLE_SYSTEM").particle_system.parent = obj
    wind = cube("Wind")
    bpy.context.view_layer.objects.active = wind
    bpy.ops.object.forcefield_toggle()
    wind.field.type = "TEXTURE"
    wind.field.texture = D.textures.new("Clouds", "CLOUDS")
    return lambda: (
        values(bpy.context.scene.render, "border_min_x", "border_max_y"),
        ob().modifiers["Cloth"].settings.rest_shape_key.name,
        ob("Other").collision.use, ob("Other").modifiers["Ocean"].filepath,
        [(p.use_hair_dynamics, name_of(p.parent))
         for p in ob("Other").particle_systems],
        name_of(ob("Wind").field.texture))


def build_world_layers():
    """World of a view layer, collections of a fluid domain."""
    scene = bpy.context.scene
    layer = scene.view_layers[0]
    layer.world_override = D.worlds.new("Night")
    fluid = cube().modifiers.new("F", "FLUID")
    fluid.show_viewport = False  # no simulation, only the settings
    fluid.fluid_type = "DOMAIN"
    group = D.collections.new("Flows")
    scene.collection.children.link(group)
    fluid.domain_settings.fluid_group = group
    return lambda: (
        name_of(bpy.context.scene.view_layers[0].world_override),
        name_of(ob().modifiers["F"].domain_settings.fluid_group))


def build_fixed_menus():
    """Menu inputs with fixed entries (many node settings since 5.0)."""
    for kind, prefix in (("GeometryNodeTree", ("GeometryNode", "FunctionNode")),
                         ("CompositorNodeTree", "CompositorNode")):
        tree = D.node_groups.new(kind, kind)
        tree.use_fake_user = True
        for idname in dir(bpy.types):
            if not idname.startswith(prefix) or idname in (
                    "GeometryNodeMenuSwitch", "GeometryNodeSwitch"):
                continue
            try:
                node = tree.nodes.new(idname)
            except RuntimeError:
                continue
            menus = [s for s in node.inputs if s.type == "MENU"]
            for sock in menus:
                try:
                    sock.default_value = "?"
                except TypeError as e:
                    sock.default_value = str(e).split("'")[-2]
            if not menus:
                tree.nodes.remove(node)
    return lambda: {
        (tree.name, n.name, s.identifier): s.default_value
        for tree in D.node_groups for n in tree.nodes for s in n.inputs
        if s.type == "MENU"}


def compositor_of(scene):
    return scene.compositing_node_group \
        if hasattr(scene, "compositing_node_group") else scene.node_tree


def build_compositor():
    scene = bpy.context.scene
    scene.view_layers[0].use_pass_z = True
    scene.view_layers.new("Second")
    if hasattr(scene, "compositing_node_group"):
        tree = D.node_groups.new("Post", "CompositorNodeTree")
        tree.interface.new_socket("Image", in_out="OUTPUT",
                                  socket_type="NodeSocketColor")
        scene.compositing_node_group = tree
        out = tree.nodes.new("NodeGroupOutput")
    else:
        scene.use_nodes = True
        tree = scene.node_tree
        tree.nodes.clear()
        out = tree.nodes.new("CompositorNodeComposite")
    new, link = tree.nodes.new, tree.links.new
    layer, second = (new("CompositorNodeRLayers") for _ in range(2))
    second.layer = "Second"
    balance, glare = new("CompositorNodeColorBalance"), new("CompositorNodeGlare")
    if hasattr(glare, "glare_type"):
        glare.glare_type, balance.gain = "FOG_GLOW", (1.5, 1, 0.5)
    else:
        glare.inputs["Type"].default_value = "Fog Glow"
        balance.inputs["Color Gain"].default_value = (1.5, 1, 0.5, 1)
    link(layer.outputs["Image"], balance.inputs["Image"])
    link(balance.outputs[0], glare.inputs["Image"])
    link(glare.outputs[0], out.inputs[0])
    curve = new("CompositorNodeCurveRGB")
    bend(curve.mapping)
    link(second.outputs["Image"], curve.inputs["Image"])
    link(new("CompositorNodeViewer").inputs[0], curve.outputs[0])
    group = D.node_groups.new("Inner", "CompositorNodeTree")
    group.interface.new_socket("In", in_out="INPUT",
                               socket_type="NodeSocketColor")
    new("CompositorNodeGroup").node_tree = group
    files = new("CompositorNodeOutputFile")
    if hasattr(files, "file_output_items"):
        files.format.media_type = "IMAGE"
        files.directory = "//out"
        items = files.file_output_items
        items.new("RGBA", "colour")
        items.new("FLOAT", "deep")
    else:
        files.base_path = "//out"
        files.file_slots.clear()
        files.file_slots.new("colour")
        files.file_slots.new("deep")
        files.file_slots[1].use_node_format = False
    files.format.file_format = "JPEG"
    files.format.quality = 55
    link(layer.outputs["Depth"], files.inputs[1])
    layer.mute = False
    tree.animation_data_create()
    glare.inputs[0].keyframe_insert("default_value", frame=3)

    def read():
        tree = compositor_of(bpy.context.scene)
        files = next(n for n in tree.nodes
                     if n.bl_idname == "CompositorNodeOutputFile")
        glare = next(n for n in tree.nodes
                     if n.bl_idname == "CompositorNodeGlare")
        return (
            tree_of(tree), files.format.file_format, files.format.quality,
            getattr(files, "directory", None) or files.base_path,
            [s.use_node_format for s in getattr(files, "file_slots", ())],
            [n.layer for n in tree.nodes if hasattr(n, "layer")],
            getattr(glare, "glare_type", 0),
            curve_map(next(n for n in tree.nodes if n.bl_idname
                           == "CompositorNodeCurveRGB").mapping),
            [name_of(getattr(n, "node_tree", None)) for n in tree.nodes],
            len(curves_of(tree)), len(D.actions))
    return read


def build_texture_space():
    add("Pipe", D.curves.new("Pipe", "CURVE"))
    add("Ball", D.metaballs.new("Ball"))
    cube()
    for data in (ob("Cube").data, ob("Pipe").data, ob("Ball").data):
        data.use_auto_texspace = False
        data.texspace_size, data.texspace_location = (2, 3, 4), (0.5, 0, 1)
    return lambda: [values(ob(n).data, "use_auto_texspace", "texspace_size",
                           "texspace_location")
                    for n in ("Cube", "Pipe", "Ball")]


def build_armature_constraint():
    rig = add("Rig", D.armatures.new("Rig"))
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode="EDIT")
    for i in range(2):
        rig.data.edit_bones.new(f"B{i}").tail = (0, i, 1)
    bpy.ops.object.mode_set(mode="OBJECT")
    rig.pose.bones["B1"].location = (1, 0, 0)
    con = cube("Held").constraints.new("ARMATURE")
    for i in range(2):
        target = con.targets.new()
        target.target, target.subtarget = rig, f"B{i}"
        target.weight = 0.25 + i / 2
    bpy.context.view_layer.update()
    return lambda: (
        [values(t, "target", "subtarget", "weight")
         for t in ob("Held").constraints[0].targets],
        [[round(v, 4) for v in row] for row in ob("Held").matrix_world])


def build_custom_property_sliders():
    """Range, step, tooltip etc. of the sliders of custom properties."""
    obj = cube()
    settings = {
        "Mouth": (0.25, dict(min=-1.0, max=2.0, soft_min=0.0, soft_max=1.0,
                             description="It's open", default=0.5)),
        "Angle": (0.5, dict(subtype="ANGLE", step=0.5, precision=1)),
        "Zoom": (0.5, dict(subtype="FACTOR", min=0.0, max=1.0)),
        "Teeth": (3, dict(min=0, max=32, step=2, default=4)),
        "Fur": ([0.5, 0.25, 0.0], dict(min=0.0, max=1.0, subtype="COLOR",
                                       default=[1.0, 0.0, 0.0])),
        "Hat": (True, dict(default=True)),
        "Note": ("a", dict(default="b", description="c")),
        "Look": (3, dict(items=[("A", "Aa", "one", 0, 0),
                                ("B", "Bb", "", 0, 3)]))}
    for name, (value, ui) in settings.items():
        obj[name] = value
        obj.id_properties_ui(name).update(**ui)
    obj["Plain"] = 1.0
    return lambda: [ob().id_properties_ui(n).as_dict()
                    for n in [*settings, "Plain"]]


def build_constraint_spaces():
    """Every space that a constraint can use, on a bone."""
    data = D.armatures.new("Rig")
    ob = D.objects.new("Rig", data)
    bpy.context.collection.objects.link(ob)
    bpy.context.view_layer.objects.active = ob
    bpy.ops.object.mode_set(mode="EDIT")
    for i, name in enumerate(("Target", "Owner")):
        bone = data.edit_bones.new(name)
        bone.head, bone.tail = (i, 0, 0), (i, i, 1)
    bpy.ops.object.mode_set(mode="OBJECT")
    for space in ("WORLD", "CUSTOM", "POSE", "LOCAL_WITH_PARENT", "LOCAL",
                  "LOCAL_OWNER_ORIENT"):
        con = ob.pose.bones["Owner"].constraints.new("COPY_ROTATION")
        con.name = space
        con.target, con.subtarget = ob, "Target"
        con.target_space = space
        if space != "LOCAL_OWNER_ORIENT":
            con.owner_space = space
        if space == "CUSTOM":
            con.space_object, con.space_subtarget = ob, "Target"
    return lambda: [
        (c.name, c.owner_space, c.target_space, c.space_subtarget)
        for c in D.objects["Rig"].pose.bones["Owner"].constraints]


def build_registered_text():
    """A script with a panel for a rig runs when the file is opened."""
    for name in ("ui.py", "notes"):
        text = D.texts.new(name)
        text.write("import bpy")
        text.use_module, text.use_fake_user = name == "ui.py", True
    return lambda: [(t.name, t.use_module) for t in D.texts]


def build_driver_settings():
    """Muted drivers, use of `self`, fallback and context properties."""
    def driver(name, expression="v * 2"):
        obj = add(name, None)
        obj["p"] = 1.0
        curve = obj.driver_add("location", 0)
        var = curve.driver.variables.new()
        var.name = "v"
        var.targets[0].id, var.targets[0].data_path = obj, '["p"]'
        curve.driver.expression = expression
        return curve, var
    driver("Plain")
    driver("Self", "v + self.scale.x")[0].driver.use_self = True
    driver("Mute")[0].mute = True
    target = driver("Fallback")[1].targets[0]
    target.use_fallback_value, target.fallback_value = True, 3.5
    var = driver("Context", "1")[1]
    var.type = "CONTEXT_PROP"
    var.targets[0].context_property = "ACTIVE_VIEW_LAYER"
    var.targets[0].data_path = "name"

    def probe():
        out = []
        for name in ("Plain", "Self", "Mute", "Fallback", "Context"):
            curve = ob(name).animation_data.drivers[0]
            var = curve.driver.variables[0]
            out.append((curve.mute, curve.driver.use_self, var.type, values(
                var.targets[0], "use_fallback_value", "fallback_value",
                "context_property", "data_path")))
        return out
    return probe


def build_node_look():
    """Muted links and how the nodes look in the editor."""
    mat = D.materials.new("Look")
    cube().data.materials.append(mat)
    mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    a, b = (nodes.new("ShaderNodeMath") for _ in range(2))
    a.name, b.name = "A", "B"
    links.new(a.outputs[0], b.inputs[0]).is_muted = True
    links.new(a.outputs[0], b.inputs[1])
    a.hide, a.width = True, 333
    b.show_options, b.use_custom_color, b.color = False, True, (.1, .2, .3)

    def probe():
        nodes = D.materials["Look"].node_tree.nodes
        return [(k.to_socket.identifier, k.is_muted)
                for s in nodes["B"].inputs for k in s.links] + [
            values(nodes[n], "hide", "width", "show_options",
                   "use_custom_color", "color") for n in "AB"]
    return probe


def build_hidden_parts():
    mesh = cube().data
    mesh.vertices[4].hide = mesh.edges[2].hide = mesh.polygons[1].hide = True
    return lambda: [
        sorted(tuple(sorted(e.vertices)) for e in ob().data.edges if e.hide),
        [v.index for v in ob().data.vertices if v.hide],
        [f.index for f in ob().data.polygons if f.hide]]


def build_light_linking():
    light = add("Light", D.lights.new("Light", "SPOT"))
    lit, shadow, sub = (D.collections.new(n) for n in ("Lit", "Shadow", "Sub"))
    bpy.context.scene.collection.children.link(sub)
    for name in "AB":
        obj = cube(name)
        lit.objects.link(obj)
        shadow.objects.link(obj)
    lit.children.link(sub)
    light.light_linking.receiver_collection = lit
    light.light_linking.blocker_collection = shadow
    lit.collection_objects[1].light_linking.link_state = "EXCLUDE"
    lit.collection_children[0].light_linking.link_state = "EXCLUDE"
    light.visible_camera = True

    def probe():
        light = ob("Light")
        out = values(light, "visible_camera", "is_shadow_catcher")
        for col in (light.light_linking.receiver_collection,
                    light.light_linking.blocker_collection):
            out.append((col.name, [
                (o.name, k.light_linking.link_state) for o, k in (
                    *zip(col.objects, col.collection_objects),
                    *zip(col.children, col.collection_children))]))
        return out
    return probe


def build_pose_settings():
    """Mirroring and the iTaSC solver."""
    obj = add("Rig", D.armatures.new("Rig"))
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    obj.data.edit_bones.new("Bone").tail = (0, 0, 1)
    bpy.ops.object.mode_set(mode="OBJECT")
    pose = obj.pose
    pose.use_mirror_x = pose.use_auto_ik = True
    pose.ik_solver = "ITASC"
    new = {"mode": "SIMULATION", "solver": "DLS", "use_auto_step": False,
           "reiteration_method": "ALWAYS", "translate_root_bones": True,
           "iterations": 33, "precision": .01, "step_count": 7,
           "step_min": .03, "step_max": .07, "feedback": 11,
           "velocity_max": 12, "damping_max": .3, "damping_epsilon": .2}
    for name, value in new.items():
        setattr(pose.ik_param, name, value)
    return lambda: values(ob("Rig").pose, "use_mirror_x", "use_auto_ik",
                          "use_mirror_relative", "ik_solver") + values(
        ob("Rig").pose.ik_param, *new)


def build_action_mix():
    """How an action is mixed with the NLA tracks below it."""
    obj = cube()
    obj.keyframe_insert("location", frame=1)
    data = obj.animation_data
    data.action_blend_type, data.action_influence = "ADD", .4
    data.action_extrapolation, data.use_nla = "NOTHING", False
    return lambda: values(ob().animation_data, "action_blend_type",
                          "action_influence", "action_extrapolation",
                          "use_nla")


def build_image_flags():
    image = D.images.new("Image", 4, 4)
    image.use_fake_user = image.use_view_as_render = True
    image.use_half_precision = False
    return lambda: values(D.images["Image"], "use_fake_user",
                          "use_view_as_render", "use_half_precision")


def build_scene_render():
    """Shutter curve, stereo views, sound switch and ray tracing."""
    scene = bpy.context.scene
    scene.use_audio, scene.render.use_motion_blur = False, True
    curve = scene.render.motion_blur_shutter_curve
    curve.curves[0].points.new(.3, .4)
    curve.update()
    scene.render.use_multiview = True
    scene.render.views["left"].use = False
    scene.render.views.new("mid").file_suffix = "_M"
    scene.eevee.ray_tracing_options.trace_max_roughness = .25

    def probe():
        render = bpy.context.scene.render
        points = render.motion_blur_shutter_curve.curves[0].points
        return values(bpy.context.scene, "use_audio",
                      "eevee.ray_tracing_options.trace_max_roughness") + [
            [values(p, "location") for p in points],
            [(v.name, v.use, v.file_suffix) for v in render.views]]
    return probe


def build_node_inputs():
    """Inputs of a modifier: moved, driven, from an attribute; an output
    that is stored as an attribute. A removed input leaves a gap."""
    tree = D.node_groups.new("Inputs", "GeometryNodeTree")
    face = tree.interface
    face.new_socket("Geo", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    face.new_socket("Height", in_out="OUTPUT", socket_type="NodeSocketFloat")
    face.new_socket("Geo", in_out="INPUT", socket_type="NodeSocketGeometry")
    gone = face.new_socket("Gone", in_out="INPUT",
                           socket_type="NodeSocketFloat")
    for name in ("Moved", "Driven", "Read"):
        face.new_socket(name, in_out="INPUT", socket_type="NodeSocketFloat")
    face.remove(gone)
    gin, gout = (tree.nodes.new(n) for n in (
        "NodeGroupInput", "NodeGroupOutput"))
    tree.links.new(gin.outputs[0], gout.inputs[0])
    tree.links.new(gin.outputs[3], gout.inputs[1])
    m = cube().modifiers.new('No"des', "NODES")
    m.node_group = tree
    ids = {i.name: i.identifier for i in face.items_tree}
    new = hasattr(m, "properties")
    path = 'modifiers["No\\"des"]' + (
        ".properties.inputs.%s.value" if new else '["%s"]')
    if new:
        m.properties.outputs.path_resolve(ids["Height"]) \
            .attribute_name = "height"
        read = getattr(m.properties.inputs, ids["Read"])
        read.type, read.attribute_name = "ATTRIBUTE", "position"
    else:
        m[ids["Height"] + "_attribute_name"] = "height"
        m[ids["Read"] + "_use_attribute"] = True
        m[ids["Read"] + "_attribute_name"] = "position"
    for frame, value in ((1, 1.0), (11, 5.0)):
        node_input(m, ids["Moved"], value)
        ob().keyframe_insert(path % ids["Moved"], frame=frame)
    driver = ob().driver_add(path % ids["Driven"]).driver
    var = driver.variables.new()
    var.targets[0].id = ob()
    var.targets[0].data_path = path % ids["Moved"]
    driver.expression = "var * 2"

    def probe():
        m = ob().modifiers[0]
        ids = {i.name: i.identifier
               for i in m.node_group.interface.items_tree}
        out = []
        for frame in (1, 6, 11):
            bpy.context.scene.frame_set(frame)
            bpy.context.view_layer.update()
            out.append([round(node_input(m, ids[n]), 4)
                        for n in ("Moved", "Driven")])
        mesh = ob().evaluated_get(
            bpy.context.evaluated_depsgraph_get()).data
        layer = mesh.attributes.get("height")
        return out, layer and [round(d.value, 4) for d in layer.data]
    assert probe()[0][2] == [5, 10] and probe()[1]
    return probe


def build_node_items():
    """Every node that holds a list of items, in all Blender versions."""
    tree = D.node_groups.new("Items", "GeometryNodeTree")
    shader = D.materials.new("Items")
    shader.use_fake_user = tree.use_fake_user = True
    if shader.node_tree is None:
        shader.use_nodes = True
    kinds = {}
    for idname, rows in b2c.NODE_ITEMS.items():
        if idname.startswith("Compositor") or not hasattr(bpy.types, idname):
            continue
        nodes = (shader.node_tree if idname.startswith("Shader")
                 else tree).nodes
        node = nodes.new(idname)
        node.name = idname
        for row in rows:
            attr = next((a for a in row[0].split("|") if hasattr(node, a)),
                        None)
            if attr is None:  # up to Blender 4.2: node.enum_definition
                continue
            items = getattr(node, attr)
            items.clear()
            names = [p.identifier for p in
                     items.bl_rna.functions["new"].parameters
                     if not p.is_output]
            for i, kind in enumerate(("FLOAT", "VECTOR", "INT")):
                values = {"socket_type": kind, "name": f"Item {i}",
                          "type": ("SCALAR", "VECTOR")[i % 2],
                          "data_type": {"VECTOR": "FLOAT_VECTOR"}.get(
                              kind, kind)}
                try:
                    items.new(*(values[n] for n in names))
                except RuntimeError:  # some take not every kind
                    assert kind != "FLOAT"
            kinds[idname, attr] = items
    assert len(kinds) >= 6
    for node in tree.nodes:  # links find the new sockets
        for sock in list(node.inputs)[-3:-1]:
            if sock.bl_idname == "NodeSocketFloat":
                value = tree.nodes.new("ShaderNodeValue")
                value.name = "Value " + node.name
                tree.links.new(value.outputs[0], sock)
                break

    def probe():
        out = []
        for nodes in (D.node_groups["Items"].nodes,
                      D.materials["Items"].node_tree.nodes):
            for node in nodes:
                for row in b2c.NODE_ITEMS.get(node.bl_idname, ()):
                    attr = next((a for a in row[0].split("|")
                                 if hasattr(node, a)), "")
                    out.append((node.name, attr, [
                        [(p.identifier, str(getattr(item, p.identifier)))
                         for p in item.bl_rna.properties
                         if p.type in ("STRING", "ENUM", "BOOLEAN", "INT")
                         and p.identifier not in ("identifier",)]
                        for item in getattr(node, attr, None) or ()]))
                out.append((node.name, [
                    (s.name, s.bl_idname, [n.from_node.name for n in s.links])
                    for s in node.inputs]))
        return out
    return probe


def build_light_without_nodes():
    """A light whose nodes are switched off keeps its plain look."""
    for name, use in (("Off", False), ("On", True)):
        light = D.lights.new(name, "SPOT")
        light.use_nodes = True
        light.node_tree.nodes["Emission"].inputs["Strength"] \
            .default_value = 5
        light.use_nodes = use
        add(name, light)

    def strength(name):
        light = D.lights[name]
        if bpy.app.version < (5, 2) and not light.use_nodes:
            return 1
        node = light.node_tree.get_output_node("ALL")
        return node.inputs[0].links[0].from_node.inputs[
            "Strength"].default_value
    return lambda: (strength("Off"), strength("On"))


def image_format(kind, depth):
    def build():
        settings = bpy.context.scene.render.image_settings
        if hasattr(settings, "media_type"):
            settings.media_type = "MULTI_LAYER_IMAGE" \
                if kind == "OPEN_EXR_MULTILAYER" else "IMAGE"
        settings.file_format, settings.color_depth = kind, depth
        settings.color_mode = "RGB"
        return lambda: values(bpy.context.scene.render.image_settings,
                              "file_format", "color_depth", "color_mode")
    return build


for _kind, _depth in (("JPEG2000", "12"), ("DPX", "10"), ("CINEON", "10"),
                      ("TARGA_RAW", "8"), ("OPEN_EXR", "32"),
                      ("OPEN_EXR_MULTILAYER", "16"), ("PNG", "16")):
    globals()["build_format_" + _kind.lower()] = image_format(_kind, _depth)


FEATURES = {k[6:]: v for k, v in list(globals().items())
            if k.startswith("build_")}


@pytest.mark.parametrize("packed", [False, True], ids=["short", "packed"])
@pytest.mark.parametrize("name", list(FEATURES))
def test_feature(name, packed, tmp_path, monkeypatch):
    if packed:  # also what is shorter without compression
        monkeypatch.setattr(b2c, "TRY_PLAIN", 0)
    new_scene()
    build = FEATURES[name]
    probe = build(tmp_path) if name == "speaker" else build()
    code, _stats = convert(tmp_path)
    # what the file holds is the reference, not what was in memory
    bpy.ops.wm.open_mainfile(filepath=str(tmp_path / "scene.blend"))
    before = probe()
    printed = run(code)
    assert probe() == before, printed
    assert "Not " not in printed


def test_bone_parent(tmp_path):
    """The offset of an object on a bone stays when the bone is posed."""
    new_scene()
    obj = add("Rig", D.armatures.new("Rig"))
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    obj.data.edit_bones.new("Bone").tail = (0, 0, 2)
    bpy.ops.object.mode_set(mode="OBJECT")
    obj.pose.bones["Bone"].location = (1, 2, 3)
    child = cube(location=(0, .5, 0))
    child.parent, child.parent_type, child.parent_bone = obj, "BONE", "Bone"
    bpy.context.view_layer.update()
    before = [round(x, 4) for x in child.matrix_world.translation]
    code, _stats = convert(tmp_path)
    run(code)
    bpy.context.view_layer.update()
    assert [round(x, 4) for x in ob().matrix_world.translation] == before
    assert ob().parent_bone == "Bone"


def test_freestyle_warning(tmp_path):
    new_scene()
    cube()
    bpy.context.scene.render.use_freestyle = True
    _code, stats = convert(tmp_path)
    assert any("Freestyle" in w for w in stats["warnings"])


def test_missing_settings_in_one_line(tmp_path):
    """What an older version does not have is named once, in one line."""
    new_scene()
    cube()
    code, _stats = convert(tmp_path)
    assert code.count("\n_missing()") == 1
    printed = run(code.replace("\n_missing()", """
_set(bpy.context.scene, {'of_the_future': 1, 'render.of_the_future': 2})
_set(bpy.context.scene, {'of_the_future': 1})
_missing()"""))
    lines = [x for x in printed.splitlines() if "skipped" in x]
    assert len(lines) == 1, printed
    assert lines[0].endswith("skipped: of_the_future, render.of_the_future")


def test_empty_mesh_is_not_cut_off(tmp_path):
    new_scene()
    add("Empty", D.meshes.new("Empty"))
    code, stats = convert(tmp_path)
    assert "TRUNCATED" not in code
    assert not stats["warnings"]
    run(code)
    assert len(ob("Empty").data.vertices) == 0


def test_smooth_faces_and_material_slots(tmp_path):
    new_scene()
    obj = cube()
    for name in ("A", "B"):
        obj.data.materials.append(D.materials.new(name))
    obj.data.materials.append(None)
    for i, face in enumerate(obj.data.polygons):
        face.use_smooth = bool(i % 2)
        face.material_index = i % 3
    code, _stats = convert(tmp_path)
    run(code)
    assert [f.use_smooth for f in ob().data.polygons] == [
        bool(i % 2) for i in range(6)]
    assert [f.material_index for f in ob().data.polygons] == [
        i % 3 for i in range(6)]
    assert [name_of(m) for m in ob().data.materials] == ["A", "B", None]


def test_generated_image_is_not_missing(tmp_path):
    """Blender makes such a picture itself, there is no file to pack."""
    new_scene()
    cube()
    image = D.images.new("Grid", 8, 8)
    image.generated_type = "UV_GRID"
    image.use_fake_user = True
    path = tmp_path / "scene.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    info = b2c.analyze_blend(path.read_bytes(), path.name)
    assert info["images_count"] == 1
    assert info["images_outside"] == 0
