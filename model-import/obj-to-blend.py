"""Save an OBJ model as a .blend beside it, keeping its materials and texture links.

blender --background --factory-startup --python obj-to-blend.py -- MODEL.obj OUTPUT.blend
"""
import sys
from pathlib import Path

import bpy

source, output = (Path(arg) for arg in sys.argv[sys.argv.index("--") + 1:])
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.wm.obj_import(filepath=str(source))
if not any(obj.type == "MESH" for obj in bpy.context.scene.objects):
    raise SystemExit(f"{source.name} contains no mesh")
missing = sorted({image.name for image in bpy.data.images if not Path(bpy.path.abspath(image.filepath)).is_file()})
if missing:
    print("Missing textures (as in the OBJ):", ", ".join(missing), flush=True)
bpy.ops.wm.save_as_mainfile(filepath=str(output), relative_remap=True, compress=True)
print(f"Saved {output.name}", flush=True)
