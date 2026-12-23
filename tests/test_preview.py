"""Data of the 3D preview against the geometry that Blender builds."""
import base64
import json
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
    ("SUBSURF", {"levels": 1, "use_limit_surface": False}),
])
def test_modifiers(tmp_path, kind, props):
    O.mesh.primitive_cube_add(location=(2, 0, 0))
    ob = bpy.context.object
    ob.name = "Box"
    mod = ob.modifiers.new("M", kind)
    for k, v in props.items():
        setattr(mod, k, v)
    bpy.context.view_layer.update()
    assert same(points(preview(tmp_path), "Box"), blender_points("Box"),
                0.004)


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


# ------------------------------------------------------------------ Textures
def textured(name, images, uv="UVMap"):
    """Plane whose shader, with an image in it, is inside a node group."""
    O.mesh.primitive_plane_add()
    ob = bpy.context.object
    ob.name = name
    ob.data.uv_layers.new(name="Second")
    group = D.node_groups.new("Shader " + name, "ShaderNodeTree")
    group.interface.new_socket(
        "BSDF", in_out="OUTPUT", socket_type="NodeSocketShader")
    nodes, links = group.nodes, group.links
    out, bsdf = nodes.new("NodeGroupOutput"), nodes.new(
        "ShaderNodeBsdfPrincipled")
    mix = nodes.new("ShaderNodeMixRGB")
    where = nodes.new("ShaderNodeUVMap")
    where.uv_map = uv
    for i, image in enumerate(images):
        tex = nodes.new("ShaderNodeTexImage")
        tex.image = image
        links.new(where.outputs[0], tex.inputs[0])
        links.new(tex.outputs[0], mix.inputs[1 + i])
    links.new(mix.outputs[0], bsdf.inputs["Base Color"])
    links.new(bsdf.outputs[0], out.inputs[0])
    mat = D.materials.new(name)
    mat.use_nodes = True
    tree = mat.node_tree
    node = tree.nodes.new("ShaderNodeGroup")
    node.node_tree = group
    tree.links.new(node.outputs[0],
                   tree.nodes["Material Output"].inputs["Surface"])
    ob.data.materials.append(mat)
    return ob


def test_textures_in_groups(tmp_path):
    packed = D.images.new("packed", 4, 4)
    packed.pixels[0] = 0.5
    packed.update()
    packed.pack()
    made = D.images.new("made", 8, 8)
    made.generated_type = "COLOR_GRID"
    outside = D.images.new("outside", 4, 4)
    outside.filepath_raw = str(tmp_path / "Outside.TGA")
    outside.file_format = "TARGA"
    outside.save()
    outside.source = "FILE"
    textured("A", [packed, made], "Second")
    textured("B", [packed, outside], "Second")
    scene = preview(tmp_path)
    looks = [scene["looks"][i["l"][0]]["x"] for i in scene["items"]]
    assert len(scene["codes"]) == 1  # one shader, different images
    assert [len(x["i"]) for x in looks] == [2, 2]
    assert [x["u"] for x in looks] == [["Second"]] * 2
    images = {i["n"]: i for i in scene["images"]}
    assert images["packed"]["size"] and not images["outside"]["size"]
    assert images["made"]["made"][0] == "COLOR_GRID"
    assert images["outside"]["f"] == "Outside.TGA"
    # the file next to the .blend gets into the script if the user adds it
    data = (tmp_path / "Outside.TGA").read_bytes()
    code, _stats = b2c.export_blend_to_code(
        (tmp_path / "scene.blend").read_bytes(), "scene.blend",
        {"textures": {"outside.tga": data}})
    O.wm.read_factory_settings(use_empty=True)
    exec(compile(code, "generated.py", "exec"), {"__name__": "__main__"})
    assert D.images["outside"].packed_file.data == data


# ------------------------------------------------------------------- Sliders
def rig():
    """A figure whose sliders are bones, a custom property, shape keys."""
    data = D.armatures.new("Rig")
    ob = add("Rig", data, location=(0.5, 0, 0), rotation_euler=(0, 0, 0.4))
    bpy.context.view_layer.objects.active = ob
    O.object.mode_set(mode="EDIT")
    for name, head, tail, parent in (
            ("Root", (0, 0, 0), (0, 0, 1), None),
            ("Head", (0, 0, 1), (0, 0, 2), "Root"),
            ("Eye", (0, -1, 1.5), (0, -1.5, 1.5), "Head"),
            ("Look", (0, -4, 1.5), (0, -4, 2), "Root"),
            ("Slider", (3, 0, 0), (3, 0, 1), None)):
        bone = data.edit_bones.new(name)
        bone.head, bone.tail = head, tail
        bone.parent = data.edit_bones.get(parent or "")
    O.object.mode_set(mode="OBJECT")
    bones = ob.pose.bones
    ob["Turn"] = 0.0
    ob.id_properties_ui("Turn").update(min=-1, max=1, description="Head")
    bones["Head"].rotation_mode = "XYZ"
    bones["Slider"].lock_location = (False, True, True)
    limit = bones["Slider"].constraints.new("LIMIT_LOCATION")
    limit.owner_space = "LOCAL"
    limit.use_min_x = limit.use_max_x = True
    limit.max_x = 2.0
    track = bones["Eye"].constraints.new("DAMPED_TRACK")
    track.target, track.subtarget = ob, "Look"
    copy = bones["Eye"].constraints.new("COPY_SCALE")
    copy.target, copy.subtarget, copy.influence = ob, "Look", 0.5
    O.mesh.primitive_uv_sphere_add(segments=8, ring_count=6)
    body = bpy.context.object
    body.name = "Body"
    body.modifiers.new("Subdivision", "SUBSURF").levels = 1
    body.modifiers.new("Armature", "ARMATURE").object = ob
    for name, low in (("Root", -9), ("Head", 0.3)):
        group = body.vertex_groups.new(name=name)
        group.add([v.index for v in body.data.vertices if v.co.z > low],
                  1.0, "REPLACE")
    body.shape_key_add(name="Basis")
    for name, axis in (("Open", 0), ("Free", 1)):
        key = body.shape_key_add(name=name)
        for point in key.data:
            point.co[axis] *= 1.5
    body.data.shape_keys.key_blocks["Free"].slider_max = 3.0

    def drive(owner, path, expression, index=-1, **target):
        driver = owner.driver_add(path, index).driver
        var = driver.variables.new()
        var.name, driver.expression = "v", expression
        var.type = "TRANSFORMS" if "bone_target" in target else "SINGLE_PROP"
        var.targets[0].id = ob
        for k, v in target.items():
            setattr(var.targets[0], k, v)
    drive(body.data.shape_keys, 'key_blocks["Open"].value',
          "min(v / 2, 1) if v > 0 else 0", bone_target="Slider",
          transform_type="LOC_X", transform_space="LOCAL_SPACE")
    drive(bones["Head"], "rotation_euler", "sin(v)", 1,
          data_path='["Turn"]')
    ball = add("Ball", D.meshes.new_from_object(body), parent=ob,
               parent_type="BONE", parent_bone="Eye")
    ball.modifiers.clear()
    return ob, body, ball


def viewer(path):
    exp = b2c.BlendExporter(path.read_bytes())
    exp.open()
    exp.extract_all()
    view = b2c.ScenePreview(exp)
    scene = view.build()
    return view, scene


def moved_points(view, scene, number, changes):
    """World positions of an object with changed sliders, the way the
    viewer calculates them."""
    state = view.state(None, changes)
    item = scene["items"][number]
    geom, g = scene["geoms"][item["g"]], item["g"]
    co = list(array(geom["co"], "f"))
    for k, name in enumerate(geom.get("keys", ())):
        by = state["keys"][g][k] - geom["kv"][k]
        if by:
            index, step = view.morph(g, name)
            for n, i in enumerate(index):
                for a in range(3):
                    co[3 * i + a] += by * step[3 * n + a]
    if "bones" in geom:
        mats = array(state["bones"][g], "f")
        index, weight = array(geom["bi"], "H"), array(geom["bw"], "f")
        rest, co = co, []
        for v in range(len(rest) // 3):
            p = (*rest[3 * v:3 * v + 3], 1.0)
            co += [sum(weight[j] * sum(
                mats[12 * index[j] + 4 * r + c] * p[c] for c in range(4))
                for j in range(4 * v, 4 * v + 4)) for r in range(3)]
    m = item["m"]
    if number in state["items"]:  # otherwise no slider moves the object
        where = 12 * state["items"].index(number)
        m = array(state["places"], "f")[where:where + 12]
    return [[sum(m[4 * r + c] * co[3 * v + c] for c in range(3))
             + m[4 * r + 3] for r in range(3)] for v in range(len(co) // 3)]


def test_sliders(tmp_path):
    ob, body, ball = rig()
    path = tmp_path / "rig.blend"
    O.wm.save_as_mainfile(filepath=str(path))
    view, scene = viewer(path)
    controls = {c["n"]: c for c in scene["controls"]}
    assert set(controls) == {"Turn", "Slider", "Free"}
    assert [(controls[n]["lo"], controls[n]["hi"]) for n in (
        "Turn", "Slider", "Free")] == [(-1, 1), (0, 2), (0, 3)]
    assert controls["Turn"]["tip"] == "Head"
    assert {b[0] for b in scene["rigs"][0]["bones"]} >= {"Root", "Look"}
    changes = {controls["Turn"]["id"][0]: 0.8,
               controls["Slider"]["id"][0]: 1.5,
               controls["Free"]["id"][0]: 2.0}
    look = b2c.json.dumps(["OBJECT", "Rig", 'pose.bones["Look"].location', 0])
    changes[look] = 2.5
    view.release()  # what the server keeps must be enough
    names = [i["n"] for i in scene["items"]]
    found = {n: moved_points(view, scene, names.index(n), changes)
             for n in ("Body", "Ball")}
    ob["Turn"] = 0.8
    ob.pose.bones["Slider"].location.x = 1.5
    ob.pose.bones["Look"].location.x = 2.5
    body.data.shape_keys.key_blocks["Free"].value = 2.0
    ob.update_tag()
    bpy.context.view_layer.update()
    graph = bpy.context.evaluated_depsgraph_get()
    for thing in (body, ball):
        seen = thing.evaluated_get(graph)
        want = [seen.matrix_world @ v.co for v in seen.to_mesh().vertices]
        have = found[thing.name]
        assert len(have) == len(want)
        for w in want:
            assert min(sum((a - b) ** 2 for a, b in zip(w, h))
                       for h in have) < 1e-5


@pytest.mark.parametrize("joint", [
    {}, {"lock_ik_y": True, "lock_ik_z": True},
    {"lock_ik_x": True, "lock_ik_y": True, "use_ik_limit_z": True,
     "ik_min_z": -0.2, "ik_max_z": 0.5},
    {"use_ik_limit_x": True, "ik_min_x": -0.1, "ik_max_x": 0.1,
     "use_ik_limit_z": True, "ik_min_z": -0.4, "ik_max_z": 0.4},
    {"ik_stiffness_x": 0.8, "ik_stretch": 0.2}])
def test_ik(tmp_path, joint):
    """The hand reaches the goal, the elbow points to the pole."""
    data = D.armatures.new("Rig")
    ob = add("Rig", data)
    bpy.context.view_layer.objects.active = ob
    O.object.mode_set(mode="EDIT")
    for name, head, tail, parent in (
            ("Upper", (0, 0, 0), (1, 0.1, 0), None),
            ("Lower", (1, 0.1, 0), (2, 0, 0), "Upper"),
            ("Goal", (1.8, 0, 0), (1.8, 0, 1), None),
            ("Pole", (1, 3, 0), (1, 3, 1), None)):
        bone = data.edit_bones.new(name)
        bone.head, bone.tail = head, tail
        bone.parent = data.edit_bones.get(parent or "")
    O.object.mode_set(mode="OBJECT")
    con = ob.pose.bones["Lower"].constraints.new("IK")
    con.target, con.subtarget, con.chain_count = ob, "Goal", 2
    con.pole_target, con.pole_subtarget = ob, "Pole"
    con.pole_angle = 1.5707963
    for name in ("Upper", "Lower"):
        for k, v in joint.items():
            setattr(ob.pose.bones[name], k, v)
    path = tmp_path / "ik.blend"
    O.wm.save_as_mainfile(filepath=str(path))
    view, _scene = viewer(path)
    for move in ((-0.6, 0.3, 0.2), (0.0, -0.5, -0.4)):
        ob.pose.bones["Goal"].location = move
        bpy.context.view_layer.update()
        motion = b2c._Motion(view, None, {
            ("OBJECT", "Rig", 'pose.bones["Goal"].location', i): v
            for i, v in enumerate(move)})
        for name in ("Upper", "Lower"):
            want, have = ob.pose.bones[name].matrix, motion.bone("Rig", name)
            assert max(abs(want[r][c] - have[r][c])
                       for r in range(3) for c in range(4)) < 1e-3



# --------------------------------------------------- Moving things in the viewer
def edited(path, changes):
    """Blender's scene after running the script with the changes."""
    code, stats = b2c.export_blend_to_code(
        path.read_bytes(), options={"edits": changes})
    exec(compile(code, "generated.py", "exec"), {"__name__": "__main__"})
    bpy.context.view_layer.update()
    return stats


def test_marks(tmp_path):
    lamp = D.lights.new("Lamp", "SPOT")
    lamp.energy, lamp.color = 100, (1, 0.5, 0)
    add("Lamp", lamp, location=(1, 2, 3))
    add("Hidden", D.lights.new("Hidden", "SUN"), hide_render=True)
    add("Camera", D.cameras.new("Camera"))
    add("Empty", None, empty_display_type="CUBE", empty_display_size=0.5)
    O.mesh.primitive_cube_add()
    scene = preview(tmp_path)
    marks = {m["n"]: m for m in scene["marks"]}
    assert {"Lamp", "Camera", "Empty"} <= set(marks)
    spot = marks["Lamp"]
    assert spot["k"], spot["t"] == ("LIGHT", "SPOT")
    assert [spot["m"][i] for i in (3, 7, 11)] == [1, 2, 3]
    red, green, blue = spot["p"]
    assert red == pytest.approx(100 / (4 * 3.14159265 ** 2), rel=0.02)
    assert green == pytest.approx(red / 2, rel=0.01) and blue == 0
    assert marks["Empty"]["t"] == "CUBE" and marks["Empty"]["s"] == 0.5
    assert scene["film"][0] == bpy.context.scene.view_settings.view_transform


@pytest.mark.parametrize("name, bone", [
    ("Child", None), ("Rig", None), ("Rig", "Root"), ("Rig", "Look")])
def test_move(tmp_path, name, bone):
    """Things land where the mouse puts them, also in turned parents, and
    the script has them there."""
    ob = rig()[0]
    add("Child", None, parent=ob, location=(1, 0, 0), scale=(2, 1, 3))
    ob.scale = 1.5, 1.5, 1.5
    path = tmp_path / "rig.blend"
    O.wm.save_as_mainfile(filepath=str(path))
    view, _scene = viewer(path)
    grip = [name, bone]
    start = view.state(None, {}, "marks", grip=grip)["grip"]
    by = [0.5, -0.25, 0.75]
    found = view.state(None, {}, None, True, grip, {"by": by})
    want = [a + b for a, b in zip(start["at"], by)]
    assert found["grip"]["at"] == pytest.approx(want, abs=1e-5)
    # from where it is now, as the next drag does it
    again = view.state(None, found["set"], None, True, grip, {"by": by})
    assert again["grip"]["at"] == pytest.approx(
        [a + 2 * b for a, b in zip(start["at"], by)], abs=1e-5)
    edited(path, found["set"])
    ob = D.objects[name]
    have = ob.matrix_world @ ob.pose.bones[bone].head if bone \
        else ob.matrix_world.translation
    assert list(have) == pytest.approx(want, abs=1e-4)


@pytest.mark.parametrize("mode", ["QUATERNION", "XYZ", "AXIS_ANGLE"])
def test_turn(tmp_path, mode):
    """A bone that hangs on another one is turned instead of moved."""
    O.object.armature_add()
    ob = bpy.context.object
    ob.name, ob.rotation_euler.x = "Rig", 0.5
    O.object.mode_set(mode="EDIT")
    child = ob.data.edit_bones.new("Child")
    child.head, child.tail = (0, 0, 1), (0, 1, 2)
    child.parent, child.use_connect = ob.data.edit_bones[0], True
    O.object.mode_set(mode="OBJECT")
    bone = ob.pose.bones["Child"]
    bone.rotation_mode = "QUATERNION"
    bone.rotation_quaternion = (0.9, 0.1, 0.3, 0.2)
    bone.rotation_mode = mode
    path = tmp_path / "turn.blend"
    O.wm.save_as_mainfile(filepath=str(path))
    bpy.context.view_layer.update()
    before = (ob.matrix_world @ bone.matrix).to_quaternion()
    view, _scene = viewer(path)
    grip = view.state(None, {}, "marks", grip=["Rig", "Child"])["grip"]
    assert not grip["free"] & 7 and grip["free"] >> 3 == 7
    axis = (0.6, 0, 0.8)
    found = view.state(None, {}, None, False, ["Rig", "Child"],
                       {"turn": [axis, 0.7]})
    edited(path, found["set"])
    ob = D.objects["Rig"]
    after = (ob.matrix_world @ ob.pose.bones["Child"].matrix).to_quaternion()
    turned = after @ before.inverted()
    assert abs(turned.angle - 0.7) < 1e-3
    assert list(turned.axis) == pytest.approx(axis, abs=1e-3)


def test_locked(tmp_path):
    cube = add("Cube", None, lock_location=(True, False, False))
    cube.driver_add("location", 1).driver.expression = "2"
    path = tmp_path / "locked.blend"
    O.wm.save_as_mainfile(filepath=str(path))
    view, _scene = viewer(path)
    answer = view.state(None, {}, None, False, ["Cube", None],
                        {"by": [1, 1, 1]})
    assert answer["grip"]["free"] == 4
    assert [json.loads(k)[3] for k in answer["set"]] == [2]
    # what does not exist or cannot be moved is no reason to fail
    assert "Not there" not in str(edited(path, {
        json.dumps(["OBJECT", "Not there", "location", 0]): 1.0}))


def test_move_animated(tmp_path):
    """The whole animation of something that was moved goes with it."""
    ob = add("Ball", None)
    ob["Size"] = 1.0
    for frame, x in ((1, 0.0), (11, 4.0)):
        ob.location.x = ob["Size"] = x
        ob.keyframe_insert("location", frame=frame)
        ob.keyframe_insert('["Size"]', frame=frame)
    path = tmp_path / "moved.blend"
    O.wm.save_as_mainfile(filepath=str(path))
    view, _scene = viewer(path)
    found = view.state(11, {}, None, False, ["Ball", None],
                       {"by": [0, 0, 2]})["set"]
    base = view.stored("OBJECT", "Ball", "location", 0)
    found[json.dumps(["OBJECT", "Ball", "location", 0])] = base + 1
    found[json.dumps(["OBJECT", "Ball", '["Size"]', 0])] = 7.0
    stats = edited(path, found)
    assert any("switched off" in w for w in stats["warnings"])
    ob = D.objects["Ball"]
    for frame, x in ((1, 1.0), (11, 5.0)):
        bpy.context.scene.frame_set(frame)
        assert list(ob.location) == pytest.approx([x, 0, 2])
        assert ob["Size"] == 7.0


def test_shape_keys_in_animation(tmp_path):
    O.mesh.primitive_cube_add()
    ob = bpy.context.object
    ob.shape_key_add(name="Basis")
    key = ob.shape_key_add(name="Up")
    key.data[0].co.z += 1
    for frame, value in ((1, 0.0), (11, 1.0)):
        key.value = value
        key.keyframe_insert("value", frame=frame)
    bpy.context.scene.frame_end = 11
    scene = preview(tmp_path)
    values = scene["geoms"][0]["ka"]
    assert scene["anim"]["count"] == len(values) == 11
    assert values[0] == [0.0] and values[10] == [1.0]
    assert 0.3 < values[5][0] < 0.7
