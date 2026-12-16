from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .core import ROOT, data_root, load_app_config, resolve_config_path


class W3DError(RuntimeError):
    pass


def find_w3d_files(source_dir: Path) -> list[Path]:
    return sorted(
        (p for p in Path(source_dir).iterdir() if p.is_file() and p.suffix.lower() == ".w3d"),
        key=lambda p: p.name.lower(),
    )


def plugin_scripts_dir() -> Path:
    return ROOT / "bin" / "w3d-to-w3x" / "scripts"


def _blender_exe() -> str:
    cfg = load_app_config()
    exe = resolve_config_path(cfg.get("blender", ""))
    if not exe.is_file():
        raise W3DError("Blender executable not found: " + str(exe))
    return str(exe)


def convert_w3d_directory(source_dir: Path, output_dir: Path,
                          timeout: int = 1800) -> str:
    """Convert every W3D in source_dir to W3X in output_dir.

    Uses the bundled OpenSAGE Blender plugin. Model/skeleton and animation
    files become the same W3X container/animation records used by the W3X
    pipeline, so scanning, texture overrides and rendering stay identical.
    """
    source_dir = Path(source_dir)
    output_dir = Path(output_dir)
    if not source_dir.is_dir():
        raise W3DError("W3D source directory not found: " + str(source_dir))
    scripts = plugin_scripts_dir()
    if not (scripts / "addons" / "io_mesh_w3d").is_dir():
        raise W3DError("bundled W3D Blender plugin not found: " + str(scripts))
    output_dir.mkdir(parents=True, exist_ok=True)
    script = ROOT / "blender" / "w3d_to_w3x.py"
    env = os.environ.copy()
    env["BLENDER_USER_SCRIPTS"] = str(scripts)
    user_dir = data_root() / "cache" / "w3d_blender_user"
    (user_dir / "config").mkdir(parents=True, exist_ok=True)
    env["BLENDER_USER_CONFIG"] = str(user_dir / "config")
    env["BLENDER_USER_DATAFILES"] = str(user_dir / "datafiles")
    env["BLENDER_USER_EXTENSIONS"] = str(user_dir / "extensions")
    proc = subprocess.run(
        [
            _blender_exe(), "--background", "--factory-startup",
            "--python", str(script), "--", str(source_dir), str(output_dir),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, env=env,
    )
    text = (proc.stdout or "") + (proc.stderr or "")
    log_dir = data_root() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "w3d_to_w3x.log").write_text(text, encoding="utf-8")
    outputs = list(output_dir.glob("*.w3x"))
    if proc.returncode not in (0, None) or not outputs:
        detail = text[-2000:] if text else "no output"
        raise W3DError("W3D -> W3X conversion failed: " + detail)
    return text
