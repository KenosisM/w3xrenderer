#!/usr/bin/env python3
"""One-click W3X -> Blender frame renderer for Red Alert 2 sprite work.

Current stage:
    MakeSKN preprocessing (on a private copy) -> Blender import/render -> PNG frames.

SHP packing through ImageShaper is intentionally left for the next stage; the
ImageShaper path is already kept in the config so it can be wired in without
changing the render step.

Usage:
    python w3x2shp.py "path\\to\\akula" --profile vehicle32
    python w3x2shp.py "path\\to\\apoc" --profile vehicle8 --resolution 256
    python w3x2shp.py --pick --profile vehicle32
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG = ROOT / "config" / "default.json"
BLENDER_SCRIPT = ROOT / "blender" / "w3x_render.py"
NS_URI = "uri:ea.com:eala:asset"

IGNORED_COPY_EXTS = {".rar", ".zip", ".7z", ".psd", ".max", ".suo", ".exe", ".dll", ".pdb"}


def log(msg: str = "") -> None:
    print(msg, flush=True)


def deep_merge(base, override):
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_config(path: Path) -> dict:
    if not path.is_file():
        raise SystemExit("config not found: %s" % path)
    cfg = json.loads(path.read_text(encoding="utf-8"))
    # The Web settings page (config/user.json) is the single place where tool
    # paths are configured; keep the legacy CLI aligned with it.
    try:
        from w3xrenderer.core import load_app_config
        app_cfg = load_app_config()
        for key in ("blender", "makeskn_exe", "imageshaper_exe"):
            if app_cfg.get(key):
                cfg[key] = app_cfg[key]
    except Exception:
        pass
    return cfg


def resolve(value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else (ROOT / p).resolve()


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_containers(path: Path):
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return []
    return [e for e in root.iter() if local_name(e.tag) == "W3DContainer"]


def container_score(container) -> int:
    ident = (container.get("id") or "").upper()
    score = 0
    if ident.endswith("_SKN"):
        score += 100
    if ident.endswith("_COL"):
        score += 40
    if "_SKN" in ident:
        score += 50
    if any(x in ident for x in ("_FX", "_LIGHTS", "_LIGHT")):
        score -= 100
    score += 10 * len([x for x in container if local_name(x.tag) == "SubObject"])
    return score


def embedded_mesh_count(path: Path) -> int:
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return 0
    return sum(1 for e in root.iter() if local_name(e.tag) == "W3DMesh")


def select_target(input_path: Path, container_file: str | None = None, container_id: str | None = None):
    """Pick the main W3D file/container before MakeSKN has merged the parts."""
    if input_path.is_file():
        if input_path.suffix.lower() != ".w3x":
            raise SystemExit("input file must be a .w3x, got: %s" % input_path)
        files = [input_path]
    else:
        files = sorted(p for p in input_path.glob("*.w3x") if p.is_file())
        if container_file:
            wanted = container_file.lower()
            files = [p for p in files if p.name.lower() == wanted]
    if not files:
        raise SystemExit("no .w3x files found in %s" % input_path)

    choices = []
    for f in files:
        for c in parse_containers(f):
            if container_id and c.get("id") != container_id:
                continue
            choices.append((container_score(c), 1 if f.name.upper().endswith("_SKN.W3X") else 0, c, f))
    if not choices:
        raise SystemExit("no W3DContainer found (tried %d files)" % len(files))
    choices.sort(key=lambda x: (x[0], x[1], x[3].name), reverse=True)
    _, _, container, target_file = choices[0]
    return target_file, container.get("id")


def copy_asset_dir(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    def ignore(directory, names):
        return [n for n in names if Path(n).suffix.lower() in IGNORED_COPY_EXTS]
    shutil.copytree(src, dst, ignore=ignore, dirs_exist_ok=False)


def run_makeskn(exe: Path, work_dir: Path, log_path: Path) -> str:
    if not exe.is_file():
        raise SystemExit(
            "MakeSKN.exe not found: %s\n"
            "Build it from the cloned MakeSKN source or fix makeskn_exe in config/default.json." % exe
        )
    log("MakeSKN: %s" % exe)
    proc = subprocess.run([str(exe), str(work_dir)], cwd=str(exe.parent), capture_output=True, timeout=1800)
    text = proc.stdout.decode("utf-8", errors="replace") + proc.stderr.decode("utf-8", errors="replace")
    log_path.write_text(text, encoding="utf-8")
    for line in text.splitlines():
        if line.strip():
            log("  " + line.strip())
    return text


def pick_folder() -> str:
    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception as exc:
        raise SystemExit("cannot open folder dialog (%s); pass an input folder as an argument" % exc)
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    folder = filedialog.askdirectory(title="选择要渲染的 W3X 模型文件夹")
    root.destroy()
    if not folder:
        raise SystemExit("no folder selected")
    return folder


def stream_blender(cmd, env, log_path: Path, expected_files):
    log("Blender: " + " ".join('"%s"' % c if " " in str(c) else str(c) for c in cmd))
    lines = []
    with open(log_path, "w", encoding="utf-8", errors="replace") as logf:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding="utf-8", errors="replace", env=env, bufsize=1,
        )
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            lines.append(line)
            logf.write(line + "\n")
            if line.startswith("[w3x]") or "Saved:" in line or "Error" in line or "Traceback" in line:
                log("  " + line)
        proc.wait()
    missing = [p for p in expected_files if not Path(p).is_file()]
    if missing:
        tail = "\n".join(lines[-30:])
        raise SystemExit("Blender produced %d/%d frames. Last log lines:\n%s\n(log: %s)" %
                         (len(expected_files) - len(missing), len(expected_files), tail, log_path))


def make_preview(out_dir: Path, frames, columns: int = 8) -> None:
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return
    if not frames:
        return
    thumbs = []
    for p in frames:
        im = Image.open(p).convert("RGBA")
        thumbs.append(im)
    cell_w, cell_h = 160, 160
    cols = min(columns, len(thumbs))
    rows = (len(thumbs) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (58, 60, 64))
    draw = ImageDraw.Draw(sheet)
    for i, im in enumerate(thumbs):
        im.thumbnail((cell_w - 8, cell_h - 20), Image.LANCZOS)
        x = (i % cols) * cell_w + (cell_w - im.width) // 2
        y = (i // cols) * cell_h + 4
        sheet.paste(im, (x, y), im)
        draw.text(((i % cols) * cell_w + 5, (i // cols) * cell_h + cell_h - 15),
                  Path(frames[i]).stem, fill=(230, 230, 230))
    sheet.save(out_dir / "preview.png")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="W3X -> MakeSKN -> Blender frame renderer for RA2 SHP production (stage 1: PNG frames)."
    )
    parser.add_argument("input", nargs="?", help="extracted W3X asset folder (or one .w3x inside it)")
    parser.add_argument("--pick", action="store_true", help="open a folder picker if input is omitted")
    parser.add_argument("--profile", help="render profile name from config/default.json")
    parser.add_argument("--output-name", help="name of the output folder (default: input folder name)")
    parser.add_argument("--out", help="explicit output folder (overrides output_root/output-name)")
    parser.add_argument("--work", help="explicit work folder for the MakeSKN copy")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="config JSON path")
    parser.add_argument("--container-file", help="force a W3X file as the container source")
    parser.add_argument("--container-id", help="force a W3DContainer id")
    parser.add_argument("--directions", type=int, help="override number of view directions")
    parser.add_argument("--frames-per-direction", type=int, default=1, help="frames per direction (static preview default: 1)")
    parser.add_argument("--yaw-offset", type=float, help="override model yaw offset in degrees")
    parser.add_argument("--resolution", type=int, help="square output resolution in pixels")
    parser.add_argument("--samples", type=int, help="EEVEE TAA samples")
    parser.add_argument("--elevation", type=float, help="camera elevation in degrees")
    parser.add_argument("--skip-makeskn", action="store_true", help="assume assets are already merged; do not run MakeSKN")
    parser.add_argument("--reuse-work", action="store_true", help="reuse an existing work folder without recopying")
    parser.add_argument("--no-preview", action="store_true", help="do not write preview.png")
    args = parser.parse_args(argv)

    cfg = load_config(Path(args.config).resolve())
    profile_name = args.profile or cfg.get("default_profile", "vehicle32")
    profiles = cfg.get("profiles", {})
    if profile_name not in profiles:
        raise SystemExit("unknown profile %r; available: %s" % (profile_name, ", ".join(sorted(profiles))))
    profile = profiles[profile_name]
    scene = deep_merge(cfg.get("scene", {}), profile.get("scene", {}))

    if not args.input:
        if args.pick:
            args.input = pick_folder()
        else:
            parser.error("input is required (or use --pick)")
    input_path = Path(args.input).expanduser().resolve()
    if not input_path.exists():
        raise SystemExit("input not found: %s" % input_path)
    src_dir = input_path.parent if input_path.is_file() else input_path
    name = args.output_name or src_dir.name
    safe_name = re.sub(r'[<>:"/\\|?*]+', "_", name).strip(" .") or "model"
    work_dir = Path(args.work).resolve() if args.work else (resolve(cfg["work_root"]) / safe_name)
    out_dir = Path(args.out).resolve() if args.out else (resolve(cfg["output_root"]) / safe_name)
    frames_dir = out_dir / "frames"

    # Never let the work copy or the output folder overlap the input folder:
    # the work folder is deleted/recreated before preprocessing.
    def overlaps(a: Path, b: Path) -> bool:
        return a == b or a in b.parents or b in a.parents

    if overlaps(work_dir.resolve(), src_dir.resolve()):
        raise SystemExit(
            "work folder overlaps the input folder:\n  input: %s\n  work : %s\n"
            "Pass --output-name or --work with a disjoint path." % (src_dir, work_dir)
        )
    if overlaps(out_dir.resolve(), src_dir.resolve()):
        raise SystemExit(
            "output folder overlaps the input folder:\n  input: %s\n  out  : %s\n"
            "Pass --out with a disjoint path." % (src_dir, out_dir)
        )
    out_dir.mkdir(parents=True, exist_ok=True)

    log("=" * 70)
    log("input    : %s" % input_path)
    log("profile  : %s (%s)" % (profile_name, profile.get("desc", "")))
    log("work     : %s" % work_dir)
    log("output   : %s" % out_dir)
    log("=" * 70)

    # Select the container before preprocessing, when the SKN file still only
    # contains references to the mesh files.
    target_file, target_id = select_target(src_dir, args.container_file, args.container_id)
    log("target   : %s  container=%s" % (target_file.name, target_id))

    if not args.reuse_work or not work_dir.is_dir():
        log("copying assets to private work folder (originals are never modified)...")
        copy_asset_dir(src_dir, work_dir)
    work_target = work_dir / target_file.name
    if not work_target.is_file():
        raise SystemExit("target container missing in work copy: %s" % work_target)

    if args.skip_makeskn:
        log("MakeSKN skipped by request")
    else:
        before = embedded_mesh_count(work_target)
        if before > 0:
            log("MakeSKN: target already contains embedded meshes, skipping")
        else:
            run_makeskn(resolve(cfg["makeskn_exe"]), work_dir, out_dir / "makeskn.log")
            after = embedded_mesh_count(work_target)
            if after == 0:
                raise SystemExit(
                    "MakeSKN did not merge any meshes into %s. See %s" %
                    (work_target.name, out_dir / "makeskn.log")
                )
            log("MakeSKN merged %d mesh definition(s) into the target container" % after)

    # MakeSKN may have renamed nothing, but keep the final target path explicit.
    if embedded_mesh_count(work_target) == 0:
        raise SystemExit("target has no embedded W3DMesh after preprocessing: %s" % work_target)

    directions = args.directions if args.directions is not None else int(profile.get("directions", 8))
    yaw_offset = args.yaw_offset if args.yaw_offset is not None else float(profile.get("yaw_offset", 0.0))
    if args.resolution:
        scene["resolution"] = args.resolution
    if args.samples:
        scene["samples"] = args.samples
    if args.elevation is not None:
        scene["elevation"] = args.elevation

    out_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)
    for old in frames_dir.glob("*.png"):
        old.unlink()

    job = {
        "container": str(work_target),
        "container_id": target_id,
        "out_dir": str(frames_dir),
        "directions": directions,
        "frames_per_direction": args.frames_per_direction,
        "frame_prefix": "A",
        "frame_start": 1,
        "yaw_offset": yaw_offset,
        "scene": scene,
        "texture_dirs": [],
    }
    job_path = out_dir / "job.json"
    job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")

    blender = resolve(cfg["blender"])
    if not blender.is_file():
        raise SystemExit("Blender not found: %s (set blender in config/default.json)" % blender)
    if not BLENDER_SCRIPT.is_file():
        raise SystemExit("Blender script missing: %s" % BLENDER_SCRIPT)

    # Keep Blender's user config/cache inside the work folder; this avoids
    # permission errors on locked-down Windows profiles.
    buser = work_dir / ".blender_user"
    bconfig = buser / "config"
    bconfig.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["BLENDER_USER_CONFIG"] = str(bconfig)
    env["BLENDER_USER_SCRIPTS"] = str(buser / "scripts")
    env["BLENDER_USER_DATAFILES"] = str(buser / "datafiles")
    env["BLENDER_USER_EXTENSIONS"] = str(buser / "extensions")

    expected = []
    for i in range(directions * args.frames_per_direction):
        expected.append(str(frames_dir / ("A%04d.png" % (i + 1))))
    cmd = [str(blender), "--background", "--factory-startup", "--python", str(BLENDER_SCRIPT), "--", str(job_path)]
    stream_blender(cmd, env, out_dir / "blender.log", expected)

    if not args.no_preview:
        make_preview(out_dir, expected)
    log("done: %d frame(s) -> %s" % (len(expected), frames_dir))
    log("job: %s" % job_path)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
