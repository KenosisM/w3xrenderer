"""Convert C&C Generals W3D files to W3X using the bundled OpenSAGE plugin.

Run inside Blender:

    blender --background --factory-startup --python w3d_to_w3x.py -- <src> <out>

All .w3d files in <src> are imported one by one and exported to <out> as .w3x.
Models/skeletons become W3DContainer files; animation files become W3DAnimation
files, matching the existing W3X scan path.
"""

from __future__ import annotations

import sys
import traceback
from pathlib import Path

import bpy


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    if len(argv) < 2:
        print("W3D2W3X_FAILED missing arguments", flush=True)
        return 2
    source = Path(argv[0])
    output = Path(argv[1])
    output.mkdir(parents=True, exist_ok=True)
    files = sorted(
        (p for p in source.iterdir() if p.is_file() and p.suffix.lower() == ".w3d"),
        key=lambda p: p.name.lower(),
    )
    if not files:
        print("W3D2W3X_FAILED no .w3d files in " + str(source), flush=True)
        return 1

    for path in files:
        try:
            bpy.ops.wm.read_factory_settings(use_empty=True)
            bpy.ops.preferences.addon_enable(module="io_mesh_w3d")
            bpy.ops.import_mesh.westwood_w3d(filepath=str(path))
            meshes = [o for o in bpy.data.objects if o.type == "MESH"]
            actions = list(bpy.data.actions)
            if meshes and actions:
                mode = "HAM"
            elif actions:
                mode = "A"
            elif meshes:
                mode = "HM"
            else:
                mode = "H"
            target = output / (path.stem + ".w3x")
            bpy.ops.export_mesh.westwood_w3d(
                filepath=str(target), file_format="W3X", export_mode=mode,
            )
            print(
                "W3D2W3X_OK %s mode=%s meshes=%d actions=%d -> %s"
                % (path.name, mode, len(meshes), len(actions), target.name),
                flush=True,
            )
        except Exception as exc:  # keep converting the remaining files
            print("W3D2W3X_FAILED %s: %r" % (path.name, exc), flush=True)
            traceback.print_exc()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
