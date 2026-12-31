"""Print the meshes of a model, and whether each one is shown, as one JSON line.

blender --background --factory-startup --python list-pieces.py -- MODEL
"""
import json
import sys
from pathlib import Path

import bpy

source = Path(sys.argv[sys.argv.index("--") + 1])
suffix = source.suffix.lower()
if suffix == ".blend":
    bpy.ops.wm.open_mainfile(filepath=str(source), load_ui=False, use_scripts=False)
else:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if suffix in {".gltf", ".glb"}:
        bpy.ops.import_scene.gltf(filepath=str(source))
    elif suffix == ".fbx":
        bpy.ops.import_scene.fbx(filepath=str(source))
    elif suffix == ".obj":
        bpy.ops.wm.obj_import(filepath=str(source))
handles = {bone.custom_shape for obj in bpy.context.scene.objects if obj.type == "ARMATURE" and obj.pose
           for bone in obj.pose.bones if bone.custom_shape}
pieces = {}
for obj in sorted(bpy.context.scene.objects, key=lambda o: o.name):
    if obj.type == "MESH" and obj.data.polygons and not obj.name.startswith("WGT-") and obj not in handles:
        shown = obj.name in bpy.context.view_layer.objects and obj.visible_get() and not obj.hide_render
        pieces[obj.name] = "worn" if shown else "hidden"
print("PIECES " + json.dumps(pieces, ensure_ascii=False), flush=True)
