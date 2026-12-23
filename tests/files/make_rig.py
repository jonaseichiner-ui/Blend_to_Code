"""Makes rig.blend for test_server_cli.py: a cube with a shape key that
a custom property of its armature drives.

Run it with the module bpy: python tests/files/make_rig.py
"""

import pathlib

import bpy

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.object.armature_add()
rig = bpy.context.object
rig.name = "Rig"
rig["Mouth"] = 0.0
rig.id_properties_ui("Mouth").update(min=0, max=1)
bpy.ops.mesh.primitive_cube_add()
cube = bpy.context.object
cube.shape_key_add(name="Basis")
key = cube.shape_key_add(name="Open")
key.data[0].co.z -= 1
key.value = 0
driver = key.driver_add("value").driver
var = driver.variables.new()
var.targets[0].id, var.targets[0].data_path = rig, '["Mouth"]'
driver.type = "AVERAGE"
bpy.ops.wm.save_as_mainfile(
    filepath=str(pathlib.Path(__file__).with_name("rig.blend")),
    compress=True)
