"""Test scenes and a description of a Blender file that can be compared.

`build_*` functions fill the current Blender file, `describe()` returns
everything that a conversion is expected to keep as {path: value}.
"""

import os
import tempfile

import bpy
from mathutils import Matrix


# --------------------------------------------------------------- building
def new_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    return bpy.context.scene


def add(name, data=None, location=(0, 0, 0), collection=None):
    obj = bpy.data.objects.new(name, data)
    obj.location = location
    (collection or bpy.context.scene.collection).objects.link(obj)
    return obj


def node_input(modifier, identifier, value=None):
    """Read or set an input of a Geometry Nodes modifier."""
    new = getattr(modifier, "properties", None)  # Blender 5.2+
    if value is None:
        return getattr(new.inputs, identifier).value if new \
            else modifier[identifier]
    if new:
        getattr(new.inputs, identifier).value = value
    else:
        modifier[identifier] = value


def cube_mesh(name="CubeMesh"):
    s = [-1.0, 1.0]
    verts = [(x, y, z) for x in s for y in s for z in s]
    faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1),
             (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    uv = me.uv_layers.new(name="UVMap")
    for i, d in enumerate(uv.data):
        d.uv = (i % 4 / 4, i // 4 / 6)
    me.update()
    return me


def build_meshes():
    new_scene()
    mats = [bpy.data.materials.new(n) for n in ("Red", "Blue")]
    me = cube_mesh()
    for m in mats:
        me.materials.append(m)
    # a custom face attribute must not be taken for the material index
    ids = me.attributes.new("face_id", "INT", "FACE")
    for i, p in enumerate(me.polygons):
        p.material_index = i % 2
        p.use_smooth = i < 3
        ids.data[i].value = 40 + i
    add("Mixed", me)
    smooth = cube_mesh("SmoothMesh")
    smooth.polygons.foreach_set("use_smooth", [True] * 6)
    add("Smooth", smooth)
    flat = cube_mesh("FlatMesh")
    flat.polygons.foreach_set("use_smooth", [False] * 6)
    add("Flat", flat)
    wire = bpy.data.meshes.new("Wire")
    wire.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0)], [(0, 1), (1, 2)], [])
    add("Wire", wire)
    linked = add("ObjectMaterial", cube_mesh("Shared"))
    linked.data.materials.append(mats[0])
    linked.material_slots[0].link = "OBJECT"
    linked.material_slots[0].material = mats[1]


def build_edges():
    new_scene()
    me = cube_mesh()
    me.edges.foreach_set("use_edge_sharp", [i % 3 == 0 for i in range(12)])
    me.edges.foreach_set("use_seam", [i % 4 == 0 for i in range(12)])
    me.attributes.new("crease_edge", "FLOAT", "EDGE").data.foreach_set(
        "value", [i / 12 for i in range(12)])
    add("Edges", me)


def build_curves():
    new_scene()
    for kind in ("POLY", "BEZIER", "NURBS"):
        cu = bpy.data.curves.new("C_" + kind, "CURVE")
        cu.dimensions = "3D"
        cu.bevel_depth, cu.bevel_resolution, cu.resolution_u = 0.1, 3, 7
        sp = cu.splines.new(kind)
        if kind == "BEZIER":
            sp.bezier_points.add(2)
            for i, p in enumerate(sp.bezier_points):
                p.co = (i, i * i, 0)
                p.handle_left = (i - 0.3, i * i, 0)
                p.handle_right = (i + 0.3, i * i, 0)
                p.radius = 1 + i
        else:
            sp.points.add(4)
            for i, p in enumerate(sp.points):
                p.co = (i, i % 2, 0, 1)
        if kind == "NURBS":
            sp.order_u, sp.use_endpoint_u = 3, True
        else:
            sp.use_cyclic_u = True
        add("O_" + kind, cu)
    flat = bpy.data.curves.new("C_2D", "CURVE")
    flat.dimensions, flat.fill_mode = "2D", "FRONT"
    flat.splines.new("POLY").points.add(3)
    add("O_2D", flat)
    tx = bpy.data.curves.new("Txt", "FONT")
    tx.body = "Hallo\nWelt \"\"\" \\n # x"
    tx.align_x, tx.align_y, tx.size, tx.extrude = "CENTER", "TOP", 2.5, 0.2
    tx.space_line = 1.4
    add("Txt", tx)


def build_nodes():
    new_scene()
    mat = bpy.data.materials.new("Nodes")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    def node(kind, **props):
        n = nt.nodes.new(kind)
        for k, v in props.items():
            setattr(n, k, v)
        return n
    out = node("ShaderNodeOutputMaterial", location=(600, 0))
    mix = node("ShaderNodeMixShader", location=(400, 0))
    glossy = node("ShaderNodeBsdfAnisotropic", distribution="BECKMANN")
    diffuse = node("ShaderNodeBsdfDiffuse")
    diffuse.inputs[0].default_value = (0.1, 0.2, 0.3, 1)
    nt.links.new(glossy.outputs[0], mix.inputs[1])
    nt.links.new(diffuse.outputs[0], mix.inputs[2])
    nt.links.new(mix.outputs[0], out.inputs[0])
    value = node("ShaderNodeValue", label="My value")
    value.outputs[0].default_value = 0.75
    math = node("ShaderNodeMath", operation="POWER", use_clamp=True)
    math.inputs[1].default_value = 2.5
    nt.links.new(value.outputs[0], math.inputs[0])
    math2 = node("ShaderNodeMath", operation="SUBTRACT")
    math2.inputs[0].default_value = 4
    nt.links.new(math.outputs[0], math2.inputs[1])
    nt.links.new(math2.outputs[0], mix.inputs[0])
    ramp = node("ShaderNodeValToRGB")
    ramp.color_ramp.interpolation = "CONSTANT"
    ramp.color_ramp.elements[0].color = (1, 0, 0, 1)
    ramp.color_ramp.elements[1].position = 0.9
    ramp.color_ramp.elements.new(0.4).color = (0, 1, 0, 0.5)
    noise = node("ShaderNodeTexNoise", noise_dimensions="4D")
    noise.inputs["W"].default_value = 3
    nt.links.new(noise.outputs[0], ramp.inputs[0])
    mixc = node("ShaderNodeMix", data_type="RGBA", blend_type="MULTIPLY")
    mixc.inputs[7].default_value = (0.5, 0.6, 0.7, 1)
    nt.links.new(ramp.outputs[0], mixc.inputs[6])
    nt.links.new(mixc.outputs[2], glossy.inputs[0])
    curves = node("ShaderNodeRGBCurve")
    curves.mapping.curves[3].points.new(0.3, 0.7)
    curves.mapping.update()
    rgb = node("ShaderNodeRGB")
    rgb.outputs[0].default_value = (0.2, 0.4, 0.6, 1)
    nt.links.new(rgb.outputs[0], curves.inputs[1])
    img = bpy.data.images.new("Img", 4, 4)
    img.pixels = [0.5, 0.25, 1, 1] * 16
    img.pack()
    node("ShaderNodeTexImage", image=img, projection="BOX", extension="CLIP",
         interpolation="Closest")
    frame = node("NodeFrame", label="Group of nodes")
    value.parent = frame
    # node group inside a node group, two inputs with the same name
    inner = bpy.data.node_groups.new("Inner", "ShaderNodeTree")
    inner.interface.new_socket("Fac", in_out="INPUT", socket_type="NodeSocketFloat")
    inner.interface.new_socket("Fac", in_out="OUTPUT", socket_type="NodeSocketFloat")
    gi = inner.nodes.new("NodeGroupInput")
    go = inner.nodes.new("NodeGroupOutput")
    inner.links.new(gi.outputs[0], go.inputs[0])
    outer = bpy.data.node_groups.new("Outer", "ShaderNodeTree")
    for d in (0.25, 0.5):
        outer.interface.new_socket(
            "Same", in_out="INPUT", socket_type="NodeSocketFloat").default_value = d
    outer.interface.new_socket("Out", in_out="OUTPUT", socket_type="NodeSocketFloat")
    g = outer.nodes.new("ShaderNodeGroup")
    g.node_tree = inner
    gi, go = outer.nodes.new("NodeGroupInput"), outer.nodes.new("NodeGroupOutput")
    outer.links.new(gi.outputs[1], g.inputs[0])
    outer.links.new(g.outputs[0], go.inputs[0])
    g = node("ShaderNodeGroup", node_tree=outer)
    g.inputs[1].default_value = 0.9
    nt.links.new(g.outputs[0], noise.inputs["Scale"])
    mat.surface_render_method = "BLENDED"
    mat.use_backface_culling = True
    me = cube_mesh()
    me.materials.append(mat)
    add("Cube", me)


def build_modifiers():
    new_scene()
    target = add("Target", cube_mesh("TargetMesh"), (3, 0, 0))
    obj = add("Cube", cube_mesh())
    obj.vertex_groups.new(name="G").add([0, 1, 2], 0.5, "REPLACE")

    def mod(kind, **props):
        m = obj.modifiers.new(kind.title(), kind)
        for k, v in props.items():
            setattr(m, k, v)
        return m
    mod("SUBSURF", levels=2, render_levels=3)
    mod("BEVEL", width=0.12, segments=4, limit_method="WEIGHT")
    m = mod("MIRROR", mirror_object=target, use_clip=True)
    m.use_axis = (True, True, False)
    mod("ARRAY", count=4, use_relative_offset=False, use_constant_offset=True,
        constant_offset_displace=(1, 2, 3), use_object_offset=True,
        offset_object=target)
    mod("SOLIDIFY", thickness=0.3, offset=0.5, vertex_group="G")
    mod("BOOLEAN", operation="UNION", object=target)
    mod("DECIMATE", ratio=0.4)
    mod("SHRINKWRAP", target=target, offset=0.2, wrap_method="PROJECT")
    mod("SIMPLE_DEFORM", deform_method="BEND", angle=0.7, deform_axis="Z")
    mod("DISPLACE", strength=0.4, mid_level=0.1, direction="X")
    mod("WAVE", height=0.7, speed=0.4)
    mod("CAST", factor=0.7, cast_type="CYLINDER")
    mod("SCREW", angle=1.5, steps=9, axis="X")
    mod("SMOOTH", factor=0.8, iterations=5)
    mod("REMESH", mode="SMOOTH", octree_depth=5)
    mod("WELD", merge_threshold=0.02)
    mod("TRIANGULATE", quad_method="FIXED", min_vertices=5)
    mod("WIREFRAME", thickness=0.05)
    mod("LAPLACIANSMOOTH", lambda_factor=0.3)
    for m in obj.modifiers:
        m.show_viewport = m.show_render = False
    obj.modifiers["Bevel"].show_render = True


def build_geometry_nodes():
    new_scene()
    target = add("Target", None, (0, 0, 2))
    mat = bpy.data.materials.new("M")
    ng = bpy.data.node_groups.new("GN", "GeometryNodeTree")
    sock = ng.interface.new_socket
    sock("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    sock("Size", in_out="INPUT", socket_type="NodeSocketFloat").default_value = 0.5
    sock("Count", in_out="INPUT", socket_type="NodeSocketInt")
    sock("Target", in_out="INPUT", socket_type="NodeSocketObject")
    sock("Material", in_out="INPUT", socket_type="NodeSocketMaterial")
    sock("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    gi, go = ng.nodes.new("NodeGroupInput"), ng.nodes.new("NodeGroupOutput")
    cube = ng.nodes.new("GeometryNodeMeshCube")
    cube.inputs["Size"].default_value = (1, 2, 3)
    join = ng.nodes.new("GeometryNodeJoinGeometry")
    setm = ng.nodes.new("GeometryNodeSetMaterial")
    info = ng.nodes.new("GeometryNodeObjectInfo")
    info.transform_space = "RELATIVE"
    move = ng.nodes.new("GeometryNodeTransform")
    ng.links.new(gi.outputs[0], join.inputs[0])
    ng.links.new(cube.outputs[0], join.inputs[0])
    ng.links.new(join.outputs[0], move.inputs[0])
    ng.links.new(gi.outputs[3], info.inputs[0])
    ng.links.new(info.outputs["Location"], move.inputs["Translation"])
    ng.links.new(move.outputs[0], setm.inputs[0])
    ng.links.new(gi.outputs[4], setm.inputs["Material"])
    ng.links.new(setm.outputs[0], go.inputs[0])
    obj = add("Cube", cube_mesh())
    m = obj.modifiers.new("GN", "NODES")
    m.node_group = ng
    ids = [s.identifier for s in ng.interface.items_tree if s.in_out == "INPUT"]
    for i, value in enumerate((1.0, 7, target, mat), 1):
        node_input(m, ids[i], value)


def build_lights_cameras():
    sc = new_scene()
    bpy.data.lights.new("Point", "POINT")
    for kind, props in {
            "POINT": dict(energy=123, shadow_soft_size=0.4),
            "SUN": dict(energy=2.5, angle=0.3),
            "SPOT": dict(energy=300, spot_size=1.1, spot_blend=0.6),
            "AREA": dict(energy=250, shape="RECTANGLE", size=2, size_y=0.5)}.items():
        li = bpy.data.lights.new("L_" + kind, kind)
        li.color = (1, 0.5, 0.25)
        for k, v in props.items():
            setattr(li, k, v)
        add("L_" + kind, li)
    cam = bpy.data.cameras.new("Cam")
    cam.lens, cam.shift_x, cam.clip_end = 85, 0.2, 500
    cam.dof.use_dof, cam.dof.aperture_fstop = True, 1.4
    cam.dof.focus_distance = 7
    sc.camera = add("Cam", cam, (0, -8, 2))
    cam.dof.focus_object = bpy.data.objects["L_SPOT"]
    ortho = bpy.data.cameras.new("Ortho")
    ortho.type, ortho.ortho_scale = "ORTHO", 12
    add("Ortho", ortho)


def build_objects():
    sc = new_scene()
    col = bpy.data.collections.new("Col")
    sub = bpy.data.collections.new("Sub")
    lib = bpy.data.collections.new("Library")  # only used by the instance
    sc.collection.children.link(col)
    col.children.link(sub)
    parent = add("Parent", None, (1, 2, 3), col)
    parent.rotation_euler = (0.3, 0.4, 0.5)
    parent.scale = (1, 2, 1)
    parent.empty_display_type, parent.empty_display_size = "SPHERE", 0.4
    child = add("Child", cube_mesh(), (1, 0, 0), sub)
    child.parent = parent
    child.matrix_parent_inverse = (
        Matrix.Translation((1, 2, 3)) @ Matrix.Rotation(0.5, 4, "X"))
    child.color = (0.1, 0.2, 0.3, 1)
    child.display_type, child.show_name = "WIRE", True
    child["float"], child["text"], child["list"] = 1.0, "a'b\"c", [1, 2, 3]
    child["ref"] = parent
    child.lock_location[1] = True
    add("InLibrary", cube_mesh("LibMesh"), collection=lib)
    inst = add("Instance", None, (0, 0, 5))
    inst.instance_type, inst.instance_collection = "COLLECTION", lib
    con = child.constraints.new("COPY_LOCATION")
    con.target, con.use_x, con.influence = parent, False, 0.5
    con = child.constraints.new("LIMIT_ROTATION")
    con.use_limit_x, con.min_x, con.max_x = True, -0.5, 0.75
    con.owner_space = "LOCAL"
    con = child.constraints.new("CHILD_OF")
    con.target = parent
    con.inverse_matrix = Matrix.Translation((4, 5, 6)) @ Matrix.Rotation(0.2, 4, "Z")
    con = child.constraints.new("DAMPED_TRACK")
    con.target, con.track_axis = parent, "TRACK_NEGATIVE_Z"
    con.mute = True


def build_animation():
    new_scene()
    mat = bpy.data.materials.new("AnimMat")
    me = cube_mesh()
    me.materials.append(mat)
    obj = add("Cube", me)
    for frame, x in ((1, 0.0), (10, 5.0), (30, -2.0)):
        obj.location = (x, x / 2, 0)
        obj.keyframe_insert("location", frame=frame)
    for fc in fcurves(obj.animation_data):
        fc.extrapolation = "LINEAR"
        fc.keyframe_points[0].interpolation = "BOUNCE"
        fc.keyframe_points[0].easing = "EASE_OUT"
        fc.keyframe_points[1].interpolation = "LINEAR"
    obj.scale.z = 2
    obj.keyframe_insert("scale", index=2, frame=1)
    fcurves(obj.animation_data)[-1].modifiers.new("CYCLES").mode_after = "MIRROR"
    twin = add("Twin", me)  # uses the same action
    twin.animation_data_create().action = obj.animation_data.action
    if hasattr(twin.animation_data, "action_slot"):  # Blender 4.4
        twin.animation_data.action_slot = obj.animation_data.action_slot
    light = bpy.data.lights.new("AnimLight", "POINT")
    add("AnimLight", light)
    light.energy = 50
    light.keyframe_insert("energy", frame=3)
    mat.use_nodes = True
    rough = mat.node_tree.nodes["Principled BSDF"].inputs["Roughness"]
    rough.default_value = 0.1
    rough.keyframe_insert("default_value", frame=1)
    drv = mat.node_tree.driver_add(
        'nodes["Principled BSDF"].inputs[1].default_value').driver
    drv.expression = "frame / 100"
    obj["prop"] = 2.0
    drv = obj.driver_add("rotation_euler", 2).driver
    drv.type, drv.expression = "SCRIPTED", "x * 2 + frame"
    var = drv.variables.new()
    var.name = "x"
    var.targets[0].id, var.targets[0].data_path = obj, '["prop"]'
    drv = obj.driver_add("scale", 0).driver
    drv.type = "MAX"
    var = drv.variables.new()
    var.name, var.type = "t", "TRANSFORMS"
    var.targets[0].id = obj
    var.targets[0].transform_type = "ROT_Y"
    var.targets[0].transform_space = "LOCAL_SPACE"
    obj.shape_key_add(name="Basis")
    key = obj.shape_key_add(name="Up")
    key.data[0].co.z += 1
    key.slider_max = 2
    key.value = 0.25
    key.keyframe_insert("value", frame=1)
    key.value = 0.75
    key.keyframe_insert("value", frame=20)


def build_armature():
    new_scene()
    arm = bpy.data.armatures.new("Arm")
    rig = add("Rig", arm)
    target = add("Target", None, (0, 0, 4))
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode="EDIT")
    a = arm.edit_bones.new("A")
    a.head, a.tail, a.roll = (0, 0, 0), (0, 0, 1), 0.3
    b = arm.edit_bones.new("B")
    b.head, b.tail, b.parent, b.use_connect = (0, 0, 1), (0, 1, 2), a, True
    bpy.ops.object.mode_set(mode="OBJECT")
    pb = rig.pose.bones["B"]
    pb.rotation_mode, pb.rotation_euler = "XYZ", (0.2, 0.3, 0.4)
    con = pb.constraints.new("IK")
    con.target, con.chain_count = target, 2
    con = pb.constraints.new("LIMIT_LOCATION")
    con.use_min_x, con.min_x = True, -0.4
    rig.hide_viewport = True
    lattice = add("Cage", bpy.data.lattices.new("Cage"), (3, 0, 0))
    skin = None
    for kind in ("BONE", "ARMATURE", "LATTICE", "VERTEX", "VERTEX_3"):
        child = add("On" + kind, cube_mesh("On" + kind), (0.5, 0, 0))
        child.parent = (lattice if kind == "LATTICE" else
                        skin if kind.startswith("VERTEX") else rig)
        child.parent_type = kind
        if kind == "BONE":
            child.parent_bone = "B"
        elif kind == "ARMATURE":
            skin = child
        elif kind.startswith("VERTEX"):
            child.parent_vertices = (3, 5, 6)


def build_scenes():
    sc = new_scene()
    sc.name = "Main"
    sc.frame_start, sc.frame_end, sc.render.fps = 5, 99, 30
    sc.render.resolution_x, sc.render.resolution_percentage = 640, 50
    sc.render.film_transparent = True
    sc.view_settings.exposure = 0.5
    sc.unit_settings.system, sc.unit_settings.scale_length = "IMPERIAL", 0.1
    add("InMain", cube_mesh())
    world = bpy.data.worlds.new("Sky")
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs[0].default_value = (0.1, 0.2, 0.9, 1)
    sc.world = world
    other = bpy.data.scenes.new("Other")
    other.frame_end = 12
    if hasattr(other.view_settings, "white_balance_temperature"):  # 4.3
        other.view_settings.white_balance_temperature = 5000
    other.world = bpy.data.worlds.new("Night")
    add("InOther", cube_mesh("OtherMesh"), collection=other.collection)


TEXT = 'a = "\\n\\t"\n# comment\n"""doc"""\n\'\'\'x\'\'\'\n   # indented\nend\\'


def build_texts():
    new_scene()
    bpy.data.texts.new("script.py").write(TEXT)
    bpy.data.texts.new("trailing").write("a\n\nb\n")
    bpy.data.texts.new("empty")


def build_images():
    new_scene()
    packed = bpy.data.images.new("Packed", 4, 2)
    packed.pixels = [i / 40 for i in range(32)]
    packed.pack()
    packed.alpha_mode = "CHANNEL_PACKED"
    data = bpy.data.images.new("Data", 8, 8, is_data=True)
    data.pack()
    grid = bpy.data.images.new("Grid", 32, 16)
    grid.generated_type = "UV_GRID"
    blank = bpy.data.images.new("Blank", 16, 16)
    blank.generated_color = (1, 0.5, 0.25, 1)
    path = os.path.join(tempfile.gettempdir(), "blend_to_code_test.png")
    packed.save(filepath=path)
    on_disk = bpy.data.images.load(path)
    on_disk.name = "On disk"
    packed_file = bpy.data.images.load(path)
    packed_file.name = "Packed file"
    packed_file.pack()
    mat = bpy.data.materials.new("Textured")
    mat.use_nodes = True
    for image in (packed, data, grid, blank, on_disk, packed_file):
        node = mat.node_tree.nodes.new("ShaderNodeTexImage")
        node.name = image.name
        node.image = image
    add("Cube", cube_mesh()).data.materials.append(mat)


SCENES = {k[6:]: v for k, v in list(globals().items()) if k.startswith("build_")}


# ------------------------------------------------------------ describing
def fcurves(adt):
    """F-Curves of an animated data-block, old and new action format."""
    action = adt and adt.action
    if not action:
        return []
    if not hasattr(action, "layers"):  # before Blender 4.4
        return list(action.fcurves)
    return [fc for la in action.layers for st in la.strips
            for bag in st.channelbags for fc in bag.fcurves
            if bag.slot_handle == adt.action_slot_handle]


SKIP = {"rna_type", "bl_rna", "original", "id_data", "is_evaluated",
        "session_uid", "users", "tag", "is_library_indirect", "preview",
        "type_info", "error_location", "error_rotation", "is_active",
        "execution_time", "is_valid", "select", "show_expanded", "warning_eval",
        "persistent_uid", "is_override_data", "identifier", "dimensions_eval",
        "width", "height", "width_hidden", "location_absolute", "is_missing",
        "color_tag", "show_group_selector", "open_output_attributes_panel",
        "open_bake_panel", "open_bake_data_blocks_panel", "ui_order", "bl_idname_eval"}


def props(owner, out, path, only=None):
    """All plain properties of `owner`."""
    for p in owner.bl_rna.properties:
        name = p.identifier
        if name in SKIP or name.startswith("bl_") or (only and name not in only):
            continue
        if p.type == "COLLECTION" or (p.is_readonly and not only):
            continue
        try:
            v = getattr(owner, name)
        except Exception:
            continue
        if p.type == "POINTER":
            if v is None or isinstance(v, bpy.types.ID):
                out[f"{path}.{name}"] = v.name if v else None
            continue
        out[f"{path}.{name}"] = plain(v)


def plain(v):
    if isinstance(v, (str, bool, int)):
        return v
    if isinstance(v, float):
        return round(v, 4)
    if isinstance(v, bpy.types.ID):
        return v.name
    if isinstance(v, set):
        return sorted(v)
    try:
        return [plain(x) for x in v]
    except TypeError:
        return str(type(v))


def describe_tree(tree, out, path):
    for n in tree.nodes:
        np = f"{path}[{n.name}]"
        out[np + ".type"] = n.bl_idname
        props(n, out, np)
        for kind in ("inputs", "outputs"):
            if kind == "outputs" and n.type not in ("VALUE", "RGB"):
                continue
            for i, s in enumerate(getattr(n, kind)):
                if hasattr(s, "default_value"):
                    out[f"{np}.{kind}[{i} {s.name}]"] = plain(s.default_value)
        if n.type == "VALTORGB":
            ramp = n.color_ramp
            out[np + ".ramp"] = [ramp.interpolation, ramp.color_mode] + [
                plain([e.position, *e.color]) for e in ramp.elements]
        if hasattr(n, "mapping") and hasattr(n.mapping, "curves"):
            out[np + ".curves"] = [
                [plain(p.location) for p in c.points] for c in n.mapping.curves]
    out[path + ".links"] = sorted(
        [ln.from_node.name, list(ln.from_node.outputs).index(ln.from_socket),
         ln.to_node.name, list(ln.to_node.inputs).index(ln.to_socket)]
        for ln in tree.links)
    if tree.name in bpy.data.node_groups:
        out[path + ".interface"] = [
            [i.name, i.in_out, i.socket_type,
             plain(getattr(i, "default_value", None))
             if "Geometry" not in i.socket_type else None]
            for i in tree.interface.items_tree]


def describe():
    out = {}
    bpy.context.view_layer.update()
    for me in bpy.data.meshes:
        p = f"mesh[{me.name}]"
        out[p + ".verts"] = [plain(v.co) for v in me.vertices]
        out[p + ".faces"] = [list(f.vertices) for f in me.polygons]
        out[p + ".edges"] = sorted(
            [sorted(e.vertices), e.use_edge_sharp, e.use_seam] for e in me.edges)
        out[p + ".smooth"] = [f.use_smooth for f in me.polygons]
        out[p + ".mat"] = [f.material_index for f in me.polygons]
        out[p + ".materials"] = [m and m.name for m in me.materials]
        out[p + ".uv"] = [[u.name, [plain(d.uv) for d in u.data]]
                          for u in me.uv_layers]
        out[p + ".attributes"] = {
            a.name: [plain(d.value) for d in a.data] for a in me.attributes
            if a.name in ("face_id", "crease_edge")}
    for cu in bpy.data.curves:
        p = f"curve[{cu.name}]"
        props(cu, out, p)
        for i, sp in enumerate(cu.splines if cu.bl_rna.identifier != "TextCurve" else []):
            props(sp, out, f"{p}[{i}]")
            out[f"{p}[{i}].points"] = [
                [plain(b.co), plain(b.handle_left), plain(b.handle_right),
                 plain(b.radius)] for b in sp.bezier_points] + [
                [plain(b.co), plain(b.radius)] for b in sp.points]
    for coll in ("lights", "cameras", "materials", "worlds"):
        for b in getattr(bpy.data, coll):
            props(b, out, f"{coll}[{b.name}]")
            if coll == "cameras":
                props(b.dof, out, f"{coll}[{b.name}].dof")
            if getattr(b, "node_tree", None) and b.node_tree.nodes:
                describe_tree(b.node_tree, out, f"{coll}[{b.name}].nodes")
    for ng in bpy.data.node_groups:
        describe_tree(ng, out, f"group[{ng.name}]")
    for obj in bpy.data.objects:
        p = f"object[{obj.name}]"
        props(obj, out, p)
        out[p + ".matrix"] = [plain(r) for r in obj.matrix_world]
        out[p + ".collections"] = sorted(c.name for c in obj.users_collection)
        out[p + ".custom"] = {k: [type(v).__name__, plain(v)]
                              for k, v in obj.items()
                              if not k.startswith("cycles")}
        out[p + ".slots"] = [[s.link, s.material and s.material.name]
                             for s in obj.material_slots]
        out[p + ".weights"] = {
            g.name: [[v.index, plain(w.weight)] for v in obj.data.vertices
                     for w in v.groups if w.group == g.index]
            for g in obj.vertex_groups}
        for m in obj.modifiers:
            props(m, out, f"{p}.mod[{m.name}]")
            if m.type == "NODES" and m.node_group:
                # identifiers differ in the rebuilt group, so go by position
                items = m.node_group.interface.items_tree
                out[f"{p}.mod[{m.name}].inputs"] = [
                    plain(node_input(m, i.identifier)) for i in items
                    if i.in_out == "INPUT"
                    and i.socket_type != "NodeSocketGeometry"]
        for c in obj.constraints:
            props(c, out, f"{p}.con[{c.name}]")
        for b in obj.pose.bones if obj.pose else []:
            props(b, out, f"{p}.bone[{b.name}]", {
                "location", "rotation_euler", "rotation_mode", "scale", "matrix"})
            bone = b.bone
            out[f"{p}.bone[{b.name}].rest"] = [
                plain(bone.head_local), plain(bone.tail_local),
                plain(bone.matrix_local), bone.use_connect,
                bone.parent and bone.parent.name]
            for c in b.constraints:
                props(c, out, f"{p}.bone[{b.name}].con[{c.name}]")
        keys = getattr(obj.data, "shape_keys", None)
        for label, adt in (
                ("", obj.animation_data),
                (".keys", keys and keys.animation_data),
                (".data", getattr(obj.data, "animation_data", None)),
                *((f".mat{i}", m.node_tree.animation_data) for i, m in
                  enumerate(getattr(obj.data, "materials", [])) if m and m.node_tree)):
            for fc in fcurves(adt):
                out[f"{p}{label}.anim[{fc.data_path} {fc.array_index}]"] = [
                    fc.extrapolation, [m.type for m in fc.modifiers]] + [
                    [plain(k.co), k.interpolation, k.easing,
                     k.handle_left_type, plain(k.handle_left),
                     plain(k.handle_right)] for k in fc.keyframe_points]
            for fc in adt.drivers if adt else []:
                d = fc.driver
                out[f"{p}{label}.driver[{fc.data_path} {fc.array_index}]"] = [
                    d.type, d.expression] + [
                    [v.name, v.type] + [
                        [t.id and t.id.name, t.data_path, t.transform_type,
                         t.transform_space] for t in v.targets]
                    for v in d.variables]
        if keys:
            out[p + ".shapes"] = [[k.name, plain(k.value), k.slider_max, k.mute,
                                   k.relative_key.name, [plain(d.co) for d in k.data]]
                                  for k in keys.key_blocks]
    for c in bpy.data.collections:
        out[f"collection[{c.name}]"] = [sorted(o.name for o in c.objects),
                                        sorted(x.name for x in c.children)]
    for sc in bpy.data.scenes:
        p = f"scene[{sc.name}]"
        out[p + ".objects"] = sorted(o.name for o in sc.collection.all_objects)
        out[p + ".links"] = [m and m.name for m in (sc.camera, sc.world)]
        props(sc, out, p, {"frame_start", "frame_end", "frame_current"})
        props(sc.unit_settings, out, p + ".units")
        props(sc.view_settings, out, p + ".view")
        props(sc.render, out, p + ".render", {
            "engine", "fps", "resolution_x", "resolution_y",
            "resolution_percentage", "film_transparent"})
    for image in bpy.data.images:
        out[f"image[{image.name}]"] = [
            list(image.size), image.source, image.alpha_mode,
            image.colorspace_settings.name, bool(image.packed_file),
            image.filepath,
            [round(p, 2) for p in image.pixels]]
        if image.source == "GENERATED":
            out[f"image[{image.name}].generated"] = [
                image.generated_type, plain(image.generated_color)]
    for t in bpy.data.texts:
        out[f"text[{t.name}]"] = t.as_string()
    out["active scene"] = bpy.context.scene.name
    return out
