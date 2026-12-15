"""Render a preprocessed C&C W3X model in Blender.

This script is executed by Blender itself:

    blender --background --factory-startup --python blender/w3x_render.py -- job.json

The job JSON is produced by w3x2shp.py. This file only depends on Blender's
bundled Python and the standard library.
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import bpy
from mathutils import Vector


NS_URI = "uri:ea.com:eala:asset"
NS = "{%s}" % NS_URI
BASE_DIR = Path(__file__).resolve().parent


def log(msg: str) -> None:
    print("[w3x] " + msg, flush=True)


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def find_file(names, search_dirs):
    """Find a file case-insensitively in the given search directories."""
    if not names:
        return None
    candidates = []
    for raw in names:
        raw = (raw or "").strip().replace("\\", "/")
        if not raw:
            continue
        candidates.append(raw)
        base, ext = os.path.splitext(raw)
        if not ext:
            candidates.extend([raw + ".dds", raw + ".png", raw + ".tga"])
        # RA3 commonly stores the diffuse texture as <name>_D.dds and keeps
        # the shader argument as <name>.
        if raw.lower().endswith(".dds"):
            candidates.append(raw[:-4] + "_D.dds")
        else:
            candidates.append(raw + "_D.dds")
    for d in search_dirs:
        if not d:
            continue
        d = Path(d)
        if not d.exists():
            continue
        lower_map = None
        for cand in candidates:
            p = d / cand
            if p.is_file():
                return p
            if lower_map is None:
                lower_map = {x.name.lower(): x for x in d.iterdir() if x.is_file()}
            p = lower_map.get(os.path.basename(cand).lower())
            if p is not None:
                return p
    return None


def parse_container(container_path: Path):
    """Return the primary W3DContainer and its mesh/collision mappings."""
    root = ET.parse(container_path).getroot()
    containers = [e for e in root.iter() if local_name(e.tag) == "W3DContainer"]
    if not containers:
        raise ValueError("no W3DContainer in %s" % container_path)
    return containers, root


def pick_container(path: Path, wanted: str | None = None):
    containers, _ = parse_container(path)
    if wanted:
        for c in containers:
            if c.get("id") == wanted:
                return c
        raise ValueError("container id %r not found in %s" % (wanted, path))

    def score(c):
        ident = (c.get("id") or "").upper()
        s = 0
        if ident.endswith("_SKN"):
            s += 100
        if ident.endswith("_COL"):
            s += 40
        if "_SKN" in ident:
            s += 50
        if any(x in ident for x in ("_FX", "_LIGHTS", "_LIGHT")):
            s -= 100
        s += len(list(c))
        return s

    return max(containers, key=score)


def container_meshes(container, root):
    by_id = {}
    for e in root.iter():
        if local_name(e.tag) == "W3DMesh" and e.get("id"):
            by_id[e.get("id")] = e

    result = []
    for sub in container:
        if local_name(sub.tag) != "SubObject":
            continue
        sub_id = sub.get("SubObjectID", "")
        bone_index = int(sub.get("BoneIndex", "0") or 0)
        for render_obj in sub:
            if local_name(render_obj.tag) != "RenderObject":
                continue
            for item in render_obj:
                if local_name(item.tag) != "Mesh" or not (item.text or "").strip():
                    continue
                mesh_id = item.text.strip()
                mesh_el = by_id.get(mesh_id)
                if mesh_el is None:
                    log("WARNING: mesh %s referenced by container but not merged" % mesh_id)
                    continue
                result.append(
                    {
                        "subobject_id": sub_id,
                        "bone_index": bone_index,
                        "mesh_id": mesh_id,
                        "element": mesh_el,
                        "element_id": mesh_el.get("id"),
                    }
                )
    return result


def px(el, names, default=(0.0, 0.0, 0.0)):
    if el is None:
        return default
    return tuple(float(el.get(n, default[i])) for i, n in enumerate(names))


def parse_mesh(mesh_el):
    def children(name):
        el = mesh_el.find(NS + name)
        return list(el) if el is not None else []

    verts = [px(v, ("X", "Y", "Z")) for v in children("Vertices")]
    if not verts:
        return None
    normals = [px(n, ("X", "Y", "Z")) for n in children("Normals")]
    uvs = [px(t, ("X", "Y")) for t in children("TexCoords")]
    tris = []
    for tri in children("Triangles"):
        idx = []
        for v in tri:
            if local_name(v.tag) == "V" and (v.text or "").strip():
                idx.append(int(float(v.text)))
        if len(idx) >= 3:
            tris.append(idx[:3])

    influences = []
    bi = mesh_el.find(NS + "BoneInfluences")
    if bi is not None:
        for inf in bi:
            if local_name(inf.tag) == "I":
                influences.append((int(inf.get("Bone", "0")), float(inf.get("Weight", "1"))))

    shader = mesh_el.find(NS + "FXShader")
    shader_name = shader.get("ShaderName") if shader is not None else ""
    textures = {}
    constants = {}
    if shader is not None:
        c = shader.find(NS + "Constants")
        if c is not None:
            for entry in c:
                tag = local_name(entry.tag)
                value_el = entry.find(NS + "Value")
                if value_el is None:
                    value = None
                else:
                    value = (value_el.text or "").strip()
                if tag == "Texture":
                    textures[entry.get("Name", "")] = value
                else:
                    constants[entry.get("Name", "")] = value

    return {
        "geometry_type": mesh_el.get("GeometryType", "Normal"),
        "cast_shadow": (mesh_el.get("CastShadow", "true").lower() != "false"),
        "vertices": verts,
        "normals": normals,
        "uvs": uvs,
        "triangles": tris,
        "influences": influences,
        "shader_name": shader_name,
        "textures": textures,
        "constants": constants,
    }


def mesh_diffuse_candidates(textures):
    for key in ("DiffuseTexture", "BaseTexture", "Texture_0", "Texture0", "Texture"):
        if textures.get(key):
            return [textures[key]]
    # Some FX/terrain shaders put the texture under another name.
    vals = [v for v in textures.values() if v]
    return vals[:1]


def build_material(name, info, search_dirs, scene_cfg):
    diffuse = find_file(mesh_diffuse_candidates(info["textures"]), search_dirs)
    if diffuse is None:
        return None, "missing diffuse (%s)" % (mesh_diffuse_candidates(info["textures"]) or "none")

    mat = bpy.data.materials.new("W3X_" + name)
    mat.use_nodes = True
    mat.use_backface_culling = False
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    bsdf = nodes.get("Principled BSDF")
    if bsdf is None:
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")

    tex = nodes.new("ShaderNodeTexImage")
    tex.image = bpy.data.images.load(str(diffuse), check_existing=True)
    tex.image.colorspace_settings.name = "sRGB"
    tex.interpolation = "Linear"
    links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])

    alpha = info["textures"].get("AlphaTexture")
    alpha_path = find_file([alpha], search_dirs) if alpha else None
    if alpha_path:
        atex = nodes.new("ShaderNodeTexImage")
        atex.image = bpy.data.images.load(str(alpha_path), check_existing=True)
        atex.image.colorspace_settings.name = "Non-Color"
        links.new(atex.outputs["Color"], bsdf.inputs["Alpha"])
        mat.surface_render_method = "DITHERED"
    elif _image_has_alpha(tex.image):
        links.new(tex.outputs["Alpha"], bsdf.inputs["Alpha"])
        mat.surface_render_method = "DITHERED"

    normal = info["textures"].get("NormalMap")
    npath = find_file([normal], search_dirs) if normal else None
    if npath and scene_cfg.get("use_normal_map", True):
        ntex = nodes.new("ShaderNodeTexImage")
        ntex.image = bpy.data.images.load(str(npath), check_existing=True)
        ntex.image.colorspace_settings.name = "Non-Color"
        nmap = nodes.new("ShaderNodeNormalMap")
        nmap.inputs["Strength"].default_value = float(scene_cfg.get("normal_strength", 0.8))
        links.new(ntex.outputs["Color"], nmap.inputs["Color"])
        links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])

    bsdf.inputs["Roughness"].default_value = float(scene_cfg.get("roughness", 0.6))
    bsdf.inputs["Metallic"].default_value = float(scene_cfg.get("metallic", 0.0))
    bsdf.inputs["Specular IOR Level"].default_value = float(scene_cfg.get("specular", 0.35))

    if info["constants"].get("UseAdditiveBlend") == "true" or "Additive" in info["shader_name"]:
        mat.surface_render_method = "DITHERED"
    return mat, str(diffuse)


def _image_has_alpha(image) -> bool:
    try:
        return image.depth == 32 or image.channels == 4 and image.alpha_mode != "NONE"
    except Exception:
        return False


def compute_bounds(all_meshes):
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    for info in all_meshes:
        for v in info["vertices"]:
            for i in range(3):
                lo[i] = min(lo[i], v[i])
                hi[i] = max(hi[i], v[i])
    center = Vector(((lo[0] + hi[0]) * 0.5, (lo[1] + hi[1]) * 0.5, (lo[2] + hi[2]) * 0.5))
    radius = 0.0
    for info in all_meshes:
        for v in info["vertices"]:
            radius = max(radius, (Vector(v) - center).length)
    return Vector(lo), Vector(hi), center, radius


def create_object(name, info, material, center):
    verts = [tuple(Vector(v) - center) for v in info["vertices"]]
    faces = [tuple(t) for t in info["triangles"]]
    mesh = bpy.data.meshes.new(name + "_mesh")
    mesh.from_pydata(verts, [], faces)
    mesh.update(calc_edges=True)

    uvs = info["uvs"]
    if uvs:
        uv_layer = mesh.uv_layers.new(name="UVMap")
        for poly in mesh.polygons:
            for li in poly.loop_indices:
                vi = mesh.loops[li].vertex_index
                if vi < len(uvs):
                    # Match the 3ds Max importer: W3X TexCoords are used as-is.
                    uv_layer.data[li].uv = (uvs[vi][0], uvs[vi][1])

    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    if material is not None:
        mesh.materials.append(material)

    # W3X normals are per vertex for normal meshes, and per vertex for skinned
    # meshes as well. Use them when the count matches; otherwise let Blender
    # compute normals.
    normals = info["normals"]
    if normals and len(normals) == len(verts):
        try:
            mesh.normals_split_custom_set_from_vertices(normals)
            mesh.shade_smooth()
        except Exception as exc:
            log("normal import skipped for %s: %s" % (name, exc))
    else:
        mesh.shade_flat()
    return obj


def setup_world(ambient_color, ambient_strength):
    scene = bpy.context.scene
    world = scene.world or bpy.data.worlds.new("W3XWorld")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    bg.inputs[0].default_value = (*ambient_color, 1.0)
    bg.inputs[1].default_value = ambient_strength


def add_sun(name, direction, energy, color=(1, 1, 1), angle_deg=6.0):
    data = bpy.data.lights.new(name, "SUN")
    data.energy = energy
    data.color = color
    data.angle = math.radians(angle_deg)
    obj = bpy.data.objects.new(name, data)
    bpy.context.collection.objects.link(obj)
    direction = Vector(direction).normalized()
    obj.rotation_euler = direction.to_track_quat("Z", "Y").to_euler()
    return obj


def setup_camera(scene_cfg, radius):
    scene = bpy.context.scene
    cam_data = bpy.data.cameras.new("W3XCamera")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = max(0.001, 2.0 * radius * float(scene_cfg.get("margin", 1.15)))
    cam = bpy.data.objects.new("W3XCamera", cam_data)
    bpy.context.collection.objects.link(cam)
    elev = math.radians(float(scene_cfg.get("elevation", 30.0)))
    distance = max(radius * 6.0, 10.0)
    # Camera sits south of the model (-Y), looking north (+Y), elevated.
    cam.location = (0.0, -distance * math.cos(elev), distance * math.sin(elev))
    cam.rotation_euler = (Vector((0, 0, 0)) - cam.location).to_track_quat("-Z", "Y").to_euler()
    scene.camera = cam
    return cam


def setup_render(scene_cfg):
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = int(scene_cfg.get("resolution", 512))
    scene.render.resolution_y = int(scene_cfg.get("resolution", 512))
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.image_settings.color_depth = "8"
    scene.render.image_settings.compression = 15
    scene.render.film_transparent = True
    scene.render.use_file_extension = True
    try:
        scene.eevee.taa_render_samples = int(scene_cfg.get("samples", 32))
    except Exception:
        pass
    try:
        scene.view_settings.view_transform = scene_cfg.get("view_transform", "Standard")
        scene.view_settings.look = scene_cfg.get("look", "None")
    except Exception as exc:
        log("view transform fallback: %s" % exc)
    scene.view_settings.exposure = float(scene_cfg.get("exposure", 0.0))
    scene.view_settings.gamma = float(scene_cfg.get("gamma", 1.0))


def setup_lighting(scene_cfg):
    lighting = scene_cfg.get("lighting", {})
    ambient_color = lighting.get("ambient_color", [0.55, 0.58, 0.65])
    setup_world(ambient_color, float(lighting.get("ambient_strength", 0.35)))

    key = lighting.get("key", {})
    add_sun(
        "KeyLight",
        key.get("direction", [-0.55, -0.65, 0.70]),
        float(key.get("energy", 3.0)),
        tuple(key.get("color", [1.0, 0.98, 0.94])),
        float(key.get("angle", 6.0)),
    )
    fill = lighting.get("fill", {})
    if float(fill.get("energy", 0.0)) > 0:
        add_sun(
            "FillLight",
            fill.get("direction", [0.6, -0.2, 0.45]),
            float(fill.get("energy", 0.6)),
            tuple(fill.get("color", [0.80, 0.88, 1.0])),
            float(fill.get("angle", 20.0)),
        )
    rim = lighting.get("rim", {})
    if float(rim.get("energy", 0.0)) > 0:
        add_sun(
            "RimLight",
            rim.get("direction", [0.2, 0.8, 0.35]),
            float(rim.get("energy", 0.8)),
            tuple(rim.get("color", [1.0, 1.0, 1.0])),
            float(rim.get("angle", 12.0)),
        )


def main():
    start = time.time()
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    if not argv:
        raise SystemExit("usage: blender --background --python w3x_render.py -- job.json")
    job_path = Path(argv[0]).resolve()
    job = json.loads(job_path.read_text(encoding="utf-8"))
    scene_cfg = job.get("scene", {})

    # Start from a completely empty file so results are deterministic.
    bpy.ops.wm.read_factory_settings(use_empty=True)
    setup_render(scene_cfg)

    container_path = Path(job["container"]).resolve()
    containers, root = parse_container(container_path)

    wanted = job.get("container_id")
    container = None
    if wanted:
        for c in containers:
            if c.get("id") == wanted:
                container = c
                break
        if container is None:
            # MakeSKN merges containers, but a hand-picked file may still hold
            # more than one. Fall back to the heuristic.
            log("container id %s not present, auto-selecting" % wanted)
    if container is None:
        container = pick_container(container_path, None)
    container_id = container.get("id", "")
    log("container: %s (hierarchy=%s)" % (container_id, container.get("Hierarchy")))

    search_dirs = [container_path.parent]
    for d in job.get("texture_dirs", []):
        if d and Path(d) not in search_dirs:
            search_dirs.append(Path(d))
    for d in scene_cfg.get("texture_dirs", []):
        if d and Path(d) not in search_dirs:
            search_dirs.append(Path(d))

    meshes = []
    skipped = []
    for item in container_meshes(container, root):
        info = parse_mesh(item["element"])
        if info is None or not info["triangles"]:
            skipped.append({"mesh": item["mesh_id"], "reason": "empty mesh"})
            continue
        info.update(item)
        meshes.append(info)

    if not meshes:
        raise SystemExit("no renderable meshes in container %s" % container_id)

    # Drop FX/helper meshes when the real model is available. A mesh whose
    # diffuse texture is not present is usually an additive effect layer.
    skip_missing = bool(job.get("skip_missing_textures", True))
    renderable = []
    for info in meshes:
        diff = find_file(mesh_diffuse_candidates(info["textures"]), search_dirs)
        if diff is None and skip_missing:
            skipped.append({"mesh": info["mesh_id"], "reason": "diffuse texture missing",
                            "textures": mesh_diffuse_candidates(info["textures"])})
            continue
        info["diffuse_path"] = str(diff) if diff else None
        renderable.append(info)
    if not renderable:
        raise SystemExit("no meshes with available textures; missing: %s" %
                         [m["mesh_id"] for m in meshes])
    excluded_id = set(job.get("exclude_ids", []))
    if excluded_id:
        renderable = [m for m in renderable if m["mesh_id"] not in excluded_id and m["subobject_id"] not in excluded_id]
    only_id = set(job.get("only_ids", []))
    if only_id:
        renderable = [m for m in renderable if m["mesh_id"] in only_id or m["subobject_id"] in only_id]

    log("meshes: %d renderable, %d skipped" % (len(renderable), len(skipped)))
    for s in skipped:
        log("  skipped %s: %s" % (s["mesh"], s["reason"]))

    lo, hi, center, radius = compute_bounds(renderable)
    log("bounds min=%s max=%s center=%s radius=%.3f" %
        (tuple(round(x, 3) for x in lo), tuple(round(x, 3) for x in hi),
         tuple(round(x, 3) for x in center), radius))

    root_empty = bpy.data.objects.new("W3XRoot", None)
    bpy.context.collection.objects.link(root_empty)
    root_empty.empty_display_size = max(radius * 0.2, 0.1)

    material_cache = {}
    imported = []
    imported_ids = []
    for idx, info in enumerate(renderable):
        cache_key = tuple(sorted(info["textures"].items())) + (info["shader_name"],)
        if cache_key not in material_cache:
            mat, mat_info = build_material("%s_%d" % (container_id, idx), info, search_dirs, scene_cfg)
            material_cache[cache_key] = mat
            if mat is None:
                skipped.append({"mesh": info["mesh_id"], "reason": mat_info})
                continue
            log("material %s -> %s" % (info["mesh_id"], mat_info))
        else:
            mat = material_cache[cache_key]
        if mat is None:
            continue
        safe_name = (info["mesh_id"] or "mesh").replace(".", "_")
        obj = create_object(safe_name, info, mat, center)
        obj.parent = root_empty
        imported.append(obj)
        imported_ids.append(info["mesh_id"])

    if not imported:
        raise SystemExit("no objects imported")

    setup_lighting(scene_cfg)
    setup_camera(scene_cfg, radius)

    directions = int(job.get("directions", scene_cfg.get("directions", 8)))
    yaw_offset = float(job.get("yaw_offset", scene_cfg.get("yaw_offset", 0.0)))
    prefix = job.get("frame_prefix", "A")
    start_number = int(job.get("frame_start", 1))
    out_dir = Path(job["out_dir"]).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    # One preview/static frame per requested direction.
    frame_count = int(job.get("frames_per_direction", 1))
    rendered = []
    for direction_idx in range(directions):
        angle = yaw_offset - direction_idx * (360.0 / directions)
        root_empty.rotation_euler = (0.0, 0.0, math.radians(angle))
        bpy.context.view_layer.update()
        for sub in range(frame_count):
            number = start_number + direction_idx * frame_count + sub
            out_path = out_dir / ("%s%04d.png" % (prefix, number))
            bpy.context.scene.render.filepath = str(out_path)
            bpy.ops.render.render(write_still=True)
            rendered.append(str(out_path))

    meta = {
        "container": str(container_path),
        "container_id": container_id,
        "hierarchy": container.get("Hierarchy"),
        "meshes": imported_ids,
        "skipped": skipped,
        "bounds": {"min": list(lo), "max": list(hi), "center": list(center), "radius": radius},
        "directions": directions,
        "files": rendered,
        "elapsed_sec": time.time() - start,
    }
    (out_dir / "render_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    log("rendered %d frames in %.1fs -> %s" % (len(rendered), time.time() - start, out_dir))


if __name__ == "__main__":
    main()
