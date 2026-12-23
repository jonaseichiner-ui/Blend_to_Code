"""Makes old_file.blend, a file of Blender 4.2 for test_versions.py.

Run it with the module bpy 4.2: python tests/files/make_old_file.py
"""

import pathlib

import bpy

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.use_nodes = True
tree = scene.node_tree
tree.nodes.clear()


def node(kind, name, **props):
    new = tree.nodes.new("CompositorNode" + kind)
    new.name = name
    for key, value in props.items():
        setattr(new, key, value)
    return new


def link(source, target, index=0):
    tree.links.new(source.outputs[0], target.inputs[index])


for axis in ("X", "Y", "XY"):
    node("Flip", "flip " + axis, axis=axis)
for space, key, limit in (("RGB", "B", "G"), ("HSV", "S", "V"),
                          ("YUV", "G", "V"), ("YCC", "CR", "Y")):
    node("ChannelMatte", "matte " + space, color_space=space,
         matte_channel=key, limit_channel=limit)
node("Glare", "glow", glare_type="FOG_GLOW", size=7, threshold=0.8, mix=-0.25)
node("Glare", "ghosts", glare_type="GHOSTS", iterations=4)
node("Crop", "crop", min_x=10, max_x=300, min_y=200, max_y=20,
     use_crop_size=True)
node("DBlur", "blur", zoom=0.5, iterations=3)
node("Bilateralblur", "bilateral", iterations=4, sigma_space=2.5)
node("DoubleEdgeMask", "edges", inner_mode="ADJACENT_ONLY",
     edge_mode="KEEP_IN")
node("MapUV", "uv", filter_type="NEAREST")
node("Lensdist", "lens", use_projector=True)
node("ColorSpill", "spill", channel="B", limit_method="AVERAGE", ratio=0.5)
node("CornerPin", "pin").inputs[1].default_value = (0.1, 0.9, 0)
layers = node("RLayers", "layers")
size = node("Blur", "gauss", size_x=6, size_y=3)
size.inputs["Size"].default_value = 0.5
balance = node("ColorBalance", "balance", lift=(1, 1, 1.2),
               gain=(1.1, 1, 0.9))
output = node("Composite", "output")
link(layers, balance, 1)
link(balance, size)
link(size, output)

data = bpy.data.grease_pencils.new("Drawing")
data.pixel_factor = 2
data.materials.append(bpy.data.materials.new("Ink"))
obj = bpy.data.objects.new("Drawing", data)
scene.collection.objects.link(obj)
obj.vertex_groups.new(name="Group")
for name in ("Lines", "Fills"):
    layer = data.layers.new(name)
    for number in (1, 10):
        for size in (4, 7):
            stroke = layer.frames.new(number).strokes.new() if size == 4 \
                else layer.frames[-1].strokes.new()
            stroke.line_width = 10 * size
            stroke.use_cyclic = size == 7
            stroke.points.add(size)
            for i, point in enumerate(stroke.points):
                point.co = (i, size, number / 10)
                point.pressure = 0.5 + i / 10
                point.strength = 1 - i / 10
            stroke.points.weight_set(
                vertex_group_index=0, point_index=2, weight=0.25)
thick = obj.grease_pencil_modifiers.new("Thick", "GP_THICK")
thick.use_normalized_thickness = True
thick.thickness = 8

bpy.ops.wm.save_as_mainfile(
    filepath=str(pathlib.Path(__file__).resolve().with_name("old_file.blend")),
    compress=True)
