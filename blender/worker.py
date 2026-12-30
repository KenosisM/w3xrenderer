"""Persistent headless Blender worker for the W3X render workbench.

Protocol: newline-delimited JSON on stdin/stdout.
Responses are prefixed with ``@@W3X@@`` so Blender's own log output can be
ignored by the backend.

Commands:
  {"id": 1, "cmd": "load", "payload": {...}}
  {"id": 2, "cmd": "render", "payload": {...}}
  {"id": 3, "cmd": "shutdown"}
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
import traceback
import xml.etree.ElementTree as ET
from pathlib import Path

import bpy
import bmesh
import numpy as np
from mathutils import Matrix, Quaternion, Vector

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

MARK = "@@W3X@@"
NS_URI = "uri:ea.com:eala:asset"
NS = "{%s}" % NS_URI


# ---------------------------------------------------------------------------
# XML helpers
# ---------------------------------------------------------------------------

def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def txt(el) -> str:
    return (el.text or "").strip()


def srgb_to_linear(v: float) -> float:
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def fattr(el, name, default=0.0):
    try:
        return float(el.get(name, default))
    except (TypeError, ValueError):
        return default


def vec(el, names=("X", "Y", "Z")):
    return tuple(fattr(el, n) for n in names)


def find_case_insensitive(directory: Path, filename: str) -> Path | None:
    p = directory / filename
    if p.is_file():
        return p
    low = filename.lower()
    try:
        for f in directory.iterdir():
            if f.is_file() and f.name.lower() == low:
                return f
    except OSError:
        pass
    return None


def resolve_hierarchy_file(directory: Path, hname: str) -> Path | None:
    """Find the W3DHierarchy file, not always named after its asset id.

    RA3 assets often include the skeleton from a differently named file
    (e.g. Tanya's AUCOMMANDOTECH1_SKL lives in "0 tanyabone.w3x"). Try the
    conventional filename first, then likely skeleton filenames, then a
    directory scan of the smallest .w3x files.
    """
    if not hname:
        return None
    direct = find_case_insensitive(directory, hname + ".w3x")
    if direct is not None:
        return direct
    try:
        files = [f for f in directory.iterdir() if f.is_file() and f.suffix.lower() == ".w3x"]
    except OSError:
        return None

    def has_hierarchy(f: Path) -> bool:
        try:
            root = ET.parse(f).getroot()
        except Exception:
            return False
        for el in root.iter():
            if local(el.tag) == "W3DHierarchy" and (el.get("id") or "") == hname:
                return True
        return False

    files.sort(key=lambda f: f.stat().st_size)
    for f in files:
        low = f.name.lower()
        if any(k in low for k in ("bone", "skl", "skel", "hier")):
            if has_hierarchy(f):
                return f
    for f in files:
        if has_hierarchy(f):
            return f
    return None


# ---------------------------------------------------------------------------
# Geometry / hierarchy / animation parsing
# ---------------------------------------------------------------------------

def parse_hierarchy(path: Path | None) -> list[dict]:
    pivots = []
    if path is None or not path.is_file():
        return pivots
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return pivots
    for el in root:
        if local(el.tag) != "W3DHierarchy":
            continue
        for p in el:
            if local(p.tag) != "Pivot":
                continue
            tr = p.find(NS + "Translation")
            ro = p.find(NS + "Rotation")
            t = vec(tr) if tr is not None else (0.0, 0.0, 0.0)
            q = vec(ro, ("X", "Y", "Z", "W")) if ro is not None else (0.0, 0.0, 0.0, 1.0)
            try:
                parent = int(p.get("Parent", "-1"))
            except ValueError:
                parent = -1
            pivots.append({
                "name": p.get("Name", ""),
                "parent": parent,
                "translation": t,
                "rotation": q,  # X, Y, Z, W
            })
        break
    return pivots


def parse_animation_file(path: Path):
    """Return {pivot: {"scalars": {type: (first, [values])}, "quats": (first, [(x,y,z,w)])}}."""
    root = ET.parse(path).getroot()
    anim_el = None
    for el in root:
        if local(el.tag) == "W3DAnimation":
            anim_el = el
            break
    if anim_el is None:
        raise ValueError("no W3DAnimation in " + str(path))
    channels = anim_el.find(NS + "Channels")
    data: dict[int, dict] = {}
    if channels is None:
        return data
    for ch in channels:
        tag = local(ch.tag)
        if tag not in ("ChannelScalar", "ChannelQuaternion"):
            continue
        try:
            pivot = int(ch.get("Pivot", "0"))
            first = int(ch.get("FirstFrame", "0"))
        except ValueError:
            continue
        entry = data.setdefault(pivot, {"scalars": {}, "quats": None})
        if tag == "ChannelScalar":
            ctype = ch.get("Type", "")
            vals = []
            for fr in ch:
                if local(fr.tag) != "Frame":
                    continue
                try:
                    vals.append(float(txt(fr)))
                except ValueError:
                    vals.append(0.0)
            entry["scalars"][ctype] = (first, vals)
        else:
            vals = []
            for fr in ch:
                if local(fr.tag) != "Frame":
                    continue
                vals.append(vec(fr, ("X", "Y", "Z", "W")))
            entry["quats"] = (first, vals)
    return data


def parse_mesh_el(mesh_el):
    if mesh_el is None:
        return None

    def arrays(name):
        return [el for el in mesh_el if local(el.tag) == name]

    vert_streams = [[vec(v) for v in el] for el in arrays("Vertices")]
    if not vert_streams or not vert_streams[0]:
        return None
    verts = vert_streams[0]
    tris = []
    for tris_el in arrays("Triangles"):
        for tri in tris_el:
            idx = []
            for v in tri:
                if local(v.tag) == "V" and txt(v):
                    try:
                        idx.append(int(float(txt(v))))
                    except ValueError:
                        pass
            if len(idx) >= 3:
                tris.append(tuple(idx[:3]))
    norm_streams = [[vec(n) for n in el] for el in arrays("Normals")]
    uv_streams = [[vec(t, ("X", "Y")) for t in el] for el in arrays("TexCoords")]
    influence_streams = []
    for el in arrays("BoneInfluences"):
        influences = []
        for inf in el:
            if local(inf.tag) == "I":
                try:
                    bone = int(inf.get("Bone", "0"))
                except ValueError:
                    bone = 0
                try:
                    weight = float(inf.get("Weight", "1"))
                except ValueError:
                    weight = 0.0
                influences.append((bone, weight))
        influence_streams.append(influences)
    normals = norm_streams[0] if norm_streams else []
    uvs = uv_streams[0] if uv_streams else []
    influences = [b for b, _ in influence_streams[0]] if influence_streams else []
    geo_type = mesh_el.get("GeometryType") or ""
    if not geo_type:
        gt = mesh_el.find(NS + "GeometryType")
        if gt is not None:
            geo_type = txt(gt)
    return {
        "geometry_type": geo_type or "Normal",
        "vertices": verts,
        "normals": normals,
        "uvs": uvs,
        "triangles": tris,
        "influences": influences,
        # A Skin mesh can carry one vertex/normal/influence stream per
        # influencing bone.  The 3ds Max importer concatenates these
        # streams; we use the first stream for faces/topology and all
        # streams for linear-blend skinning.
        "vertex_streams": vert_streams,
        "normal_streams": norm_streams,
        "uv_streams": uv_streams,
        "influence_streams": influence_streams,
    }


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------

class RenderWorker:
    def __init__(self):
        self.scene = None
        self.objects = []        # dicts: obj, mesh_id, bone_index, geo_type, skinned, rest_v, normals, influences, ...
        self.hierarchy = []
        self.rest_world = []
        self.container = None
        self.container_file = None
        self.hierarchy_file = None
        self.center = Vector((0, 0, 0))
        self.radius = 1.0
        self.min_z = 0.0
        self.anim_cache = {}
        self.image_cache = {}
        self.mat_cache = {}
        self.camera = None
        self.offset_root = None
        self.rot_root = None
        self.shadow_plane = None
        self.key_light = None
        self.lights = []
        self.loaded = False
        self.light_cfg = None
        self.elevation = 30.0
        self.last_engine = None
        self.rotation_pre_multiply = False
        self.translation_absolute = False
        self.rotation_mode = os.environ.get("W3X_ROTATION_MODE", "delta_post")
        self.translation_mode = os.environ.get("W3X_TRANSLATION_MODE", "delta")
        self.skin_mode = os.environ.get("W3X_SKIN_MODE", "rigid_max")
        self.attach_weapons = os.environ.get("W3X_ATTACH_WEAPONS", "1") != "0"
        self.bow_hand = os.environ.get("W3X_BOW_HAND", "left")
        self.weapon_attachments = None
        self.scene_preset = None
        self.camera_cfg = {}
        self.light_body_flags = []
        self.shadow_light_index = 0
        self.light_original_angles = []
        self.light_base_rotations = []
        self.rig_orbit = 0.0
        self.source_kind = "w3x"
        self.w3d_normal_pivots = False
        self.glb_file = None
        self.m3_actions = {}
        self.m3_action_owner = None
        self.m3_action_owners = []
        self.m3_house_nodes = []
        self.m3_house_masks = {}
        self.m3_root = None
        self.m3_part_objects = {}
        self.vxl_sections = []
        self.vxl_root = None
        self.vxl_palette_image = None
        self.vxl_material = None
        self.vxl_house_mask_material = None
        self.shadow_ray_override_base = None
        self.hd2d = False
        self.asset_type = ""
        self.top_view_meta = None
        self.side_view_meta = None

    # -- scene setup -------------------------------------------------------
    def _clear_scene(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        self.scene = bpy.context.scene
        self.objects = []
        self.mat_cache = {}
        self.lights = []
        self.camera = None
        self.shadow_plane = None
        self.offset_root = None
        self.rot_root = None
        self.asset_type = ""
        self.source_kind = "w3x"
        self.w3d_normal_pivots = False
        self.glb_file = None
        self.m3_actions = {}
        self.m3_action_owner = None
        self.m3_action_owners = []
        self.m3_house_nodes = []
        self.m3_house_masks = {}
        self.m3_root = None
        self.m3_part_objects = {}
        self.vxl_sections = []
        self.vxl_root = None
        self.vxl_palette_image = None
        self.vxl_material = None
        self.vxl_house_mask_material = None
        self.shadow_ray_override_base = None
        self.hd2d = False
        self.loaded = False

    def _setup_world_and_lights(self, lighting: dict, scene_preset=None):
        scene = self.scene
        self.lighting = lighting or {}
        self.light_body_flags = []
        self.light_original_angles = []
        scene_lights = (scene_preset or {}).get("lights")
        if scene_lights:
            ambient = scene_preset.get("ambient", [0.0, 0.0, 0.0])
            ambient_strength = float(scene_preset.get("ambient_strength", 0.0))
        else:
            ambient = self.lighting.get("ambient_color", [0.55, 0.58, 0.65])
            ambient_strength = float(self.lighting.get("ambient_strength", 0.35))
        world = scene.world or bpy.data.worlds.new("W3XWorld")
        scene.world = world
        world.use_nodes = True
        bg = world.node_tree.nodes.get("Background")
        bg.inputs[0].default_value = (*ambient, 1.0)
        bg.inputs[1].default_value = ambient_strength

        def add_sun(name, direction, energy, color=(1, 1, 1), angle_deg=6.0):
            data = bpy.data.lights.new(name, "SUN")
            data.energy = float(energy)
            data.color = color
            data.angle = math.radians(float(angle_deg))
            obj = bpy.data.objects.new(name, data)
            scene.collection.objects.link(obj)
            v = Vector(direction).normalized()
            obj.rotation_euler = v.to_track_quat("Z", "Y").to_euler()
            self.lights.append(obj)
            return obj

        if scene_lights:
            for i, spec in enumerate(scene_lights):
                obj = add_sun(
                    "Scene_%02d_%s" % (i, spec.get("name", "Light")),
                    spec.get("direction", [0.0, 0.0, 1.0]),
                    spec.get("energy", 1.0),
                    tuple(spec.get("color", [1.0, 1.0, 1.0])),
                    spec.get("angle", 2.0),
                )
                self.light_body_flags.append(bool(spec.get("body", True)))
                self.light_original_angles.append(obj.data.angle)
            self.shadow_light_index = int((scene_preset or {}).get("shadow_light", 0))
            self.key_light = self.lights[0] if self.lights else None
            return

        lighting = self.lighting
        key = lighting.get("key", {})
        self.key_light = add_sun("KeyLight", key.get("direction", [-0.55, -0.65, 0.70]),
                                 key.get("energy", 3.0), tuple(key.get("color", [1, 0.98, 0.94])),
                                 key.get("angle", 6.0))
        self.light_body_flags.append(True)
        self.light_original_angles.append(self.key_light.data.angle)
        self.key_angle_original = float(key.get("angle", 6.0))
        fill = lighting.get("fill", {})
        if float(fill.get("energy", 0.0)) > 0:
            obj = add_sun("FillLight", fill.get("direction", [0.6, -0.2, 0.45]),
                          fill.get("energy", 0.6), tuple(fill.get("color", [0.8, 0.88, 1.0])),
                          fill.get("angle", 20.0))
            self.light_body_flags.append(True)
            self.light_original_angles.append(obj.data.angle)
        rim = lighting.get("rim", {})
        if float(rim.get("energy", 0.0)) > 0:
            obj = add_sun("RimLight", rim.get("direction", [0.2, 0.8, 0.35]),
                          rim.get("energy", 0.8), tuple(rim.get("color", [1, 1, 1])),
                          rim.get("angle", 12.0))
            self.light_body_flags.append(True)
            self.light_original_angles.append(obj.data.angle)
        self.shadow_light_index = 0

    def _capture_light_rig(self):
        self.light_base_rotations = [obj.rotation_euler.copy() for obj in self.lights]

    def _orbit_lights(self, angle: float):
        """Orbit the sun rig around the world origin while the model stays put."""
        if not self.light_base_rotations:
            return
        rz = Matrix.Rotation(float(angle), 3, "Z")
        for obj, base in zip(self.lights, self.light_base_rotations):
            obj.rotation_euler = (rz @ base.to_matrix()).to_euler()

    def _shadow_ray_direction(self):
        """Direction of the selected shadow light's rays (local -Z of a Sun)."""
        if self.shadow_ray_override_base is not None:
            return (Matrix.Rotation(self.rig_orbit, 3, "Z") @ self.shadow_ray_override_base).normalized()
        if not self.lights:
            return Vector((0.0, 0.0, -1.0))
        idx = max(0, min(len(self.lights) - 1, int(self.shadow_light_index)))
        light = self.lights[idx]
        d = light.rotation_euler.to_matrix() @ Vector((0.0, 0.0, -1.0))
        return d.normalized()

    def _binary_shadow_material(self):
        mat = bpy.data.materials.get("W3XBinaryShadow")
        if mat is not None:
            return mat
        mat = bpy.data.materials.new("W3XBinaryShadow")
        mat.diffuse_color = (0.0, 0.0, 0.0, 1.0)
        mat.use_nodes = True
        nodes = mat.node_tree.nodes
        nodes.clear()
        out = nodes.new("ShaderNodeOutputMaterial")
        em = nodes.new("ShaderNodeEmission")
        em.inputs[0].default_value = (0.0, 0.0, 0.0, 1.0)
        em.inputs[1].default_value = 1.0
        mat.node_tree.links.new(em.outputs[0], out.inputs[0])
        try:
            mat.use_backface_culling = False
        except Exception:
            pass
        return mat

    def _make_shadow_projection(self, ground_z: float):
        """Flatten all visible triangles along the shadow light onto the ground.

        Games use a hard shadow mask (presence/absence), not a soft lighting
        pass.  Projecting the actual triangles gives the same binary
        silhouette while staying in cheap EEVEE.
        """
        light_dir = self._shadow_ray_direction()
        lz = float(light_dir.z)
        if lz > -1e-4:
            # Degenerate/horizontal light: fall back to a straight-down shadow.
            light_dir = Vector((0.0, 0.0, -1.0))
            lz = -1.0
        lx, ly = float(light_dir.x), float(light_dir.y)
        verts_chunks = []
        tris_chunks = []
        offset = 0
        depsgraph = bpy.context.evaluated_depsgraph_get() if self.source_kind in ("m3", "vxl") else None
        for rec in self.objects:
            obj = rec["obj"]
            if obj.hide_render:
                continue
            if self.source_kind in ("m3", "vxl"):
                eo = obj.evaluated_get(depsgraph)
                em = eo.to_mesh()
                em.calc_loop_triangles()
                tri_count = len(em.loop_triangles)
                if tri_count:
                    flat = np.empty(tri_count * 3, dtype=np.int32)
                    em.loop_triangles.foreach_get("vertices", flat)
                    tris = flat.reshape(-1, 3)
                else:
                    tris = np.zeros((0, 3), dtype=np.int32)
                if len(tris) == 0:
                    eo.to_mesh_clear()
                    continue
                count = len(em.vertices)
                co = np.empty(count * 3, dtype=np.float32)
                em.vertices.foreach_get("co", co)
                co = co.reshape(-1, 3)
                mw = np.asarray(eo.matrix_world, dtype=np.float32)
                world = co @ mw[:3, :3].T + mw[:3, 3]
                eo.to_mesh_clear()
            else:
                mesh = obj.data
                mesh.calc_loop_triangles()
                tris = rec.get("shadow_tris")
                if tris is None:
                    tri_count = len(mesh.loop_triangles)
                    if tri_count:
                        flat = np.empty(tri_count * 3, dtype=np.int32)
                        mesh.loop_triangles.foreach_get("vertices", flat)
                        tris = flat.reshape(-1, 3)
                    else:
                        tris = np.zeros((0, 3), dtype=np.int32)
                    rec["shadow_tris"] = tris
                if len(tris) == 0:
                    continue
                count = len(mesh.vertices)
                co = np.empty(count * 3, dtype=np.float32)
                mesh.vertices.foreach_get("co", co)
                co = co.reshape(-1, 3)
                mw = np.asarray(obj.matrix_world, dtype=np.float32)
                world = co @ mw[:3, :3].T + mw[:3, 3]
            t = (float(ground_z) - world[:, 2]) / lz
            projected = np.empty((count, 3), dtype=np.float32)
            projected[:, 0] = world[:, 0] + t * lx
            projected[:, 1] = world[:, 1] + t * ly
            projected[:, 2] = float(ground_z)
            verts_chunks.append(projected)
            tris_chunks.append(tris + np.int32(offset))
            offset += count
        if not verts_chunks:
            return None, None
        verts = np.concatenate(verts_chunks, axis=0)
        tris = np.concatenate(tris_chunks, axis=0)
        mesh = bpy.data.meshes.new("ABinaryShadowMesh")
        mesh.from_pydata(verts.tolist(), [], tris.tolist())
        mesh.update(calc_edges=False)
        obj = bpy.data.objects.new("BinaryShadow", mesh)
        self.scene.collection.objects.link(obj)
        mesh.materials.append(self._binary_shadow_material())
        return obj, mesh

    def _make_floor_occluder(self, ground_z: float):
        """Invisible floor that hides geometry below the game ground plane."""
        span = max(1000.0, float(self.radius) * 200.0)
        z = float(ground_z)
        mesh = bpy.data.meshes.new("FloorOccluderMesh")
        mesh.from_pydata(
            [(-span, -span, z), (span, -span, z), (span, span, z), (-span, span, z)],
            [],
            [(0, 1, 2, 3)],
        )
        mesh.update(calc_edges=False)
        obj = bpy.data.objects.new("FloorOccluder", mesh)
        self.scene.collection.objects.link(obj)
        mat = bpy.data.materials.new("FloorOccluderMat")
        mat.use_nodes = True
        mat.use_backface_culling = False
        nt = mat.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        hold = nt.nodes.new("ShaderNodeHoldout")
        nt.links.new(hold.outputs[0], out.inputs[0])
        mesh.materials.append(mat)
        return obj, mesh, mat

    def _setup_camera_lights(self):
        scene = self.scene
        data = bpy.data.cameras.new("W3XCamera")
        data.type = "ORTHO"
        data.clip_start = 0.01
        data.clip_end = 100000.0
        cam = bpy.data.objects.new("W3XCamera", data)
        scene.collection.objects.link(cam)
        scene.camera = cam
        self.camera = cam
        self.elevation = 30.0

        self.offset_root = bpy.data.objects.new("OffsetRoot", None)
        scene.collection.objects.link(self.offset_root)
        self.rot_root = bpy.data.objects.new("RotRoot", None)
        scene.collection.objects.link(self.rot_root)
        self.rot_root.parent = self.offset_root

    # -- load --------------------------------------------------------------
    def cmd_load(self, payload):
        t0 = time.time()
        self._clear_scene()
        self.light_cfg = payload.get("lighting") or {}
        self.elevation = float(payload.get("elevation", 30.0))
        self.scene_preset = payload.get("scene_preset") or None
        self.camera_cfg = (self.scene_preset or {}).get("camera") or {}
        self.rotation_pre_multiply = bool(payload.get("rotation_pre_multiply", False))
        self.translation_absolute = bool(payload.get("translation_absolute", False))
        scene = self.scene
        self.source_kind = payload.get("source_kind") or "w3x"
        self.w3d_normal_pivots = bool(payload.get("w3d_normal_pivots", False))
        self.asset_type = str(payload.get("asset_type") or "").lower()
        if self.source_kind == "m3":
            return self._load_glb(payload, t0)
        if self.source_kind == "vxl":
            return self._load_vxl(payload, t0)
        self.container_file = Path(payload["container_file"])
        wanted = payload.get("container_id") or ""
        only_ids = set(payload.get("mesh_ids") or [])
        root = ET.parse(self.container_file).getroot()

        by_mesh = {}
        for e in root.iter():
            if local(e.tag) == "W3DMesh" and e.get("id"):
                by_mesh[e.get("id")] = e
        containers = [e for e in root.iter() if local(e.tag) == "W3DContainer"]
        container = None
        for c in containers:
            if c.get("id") == wanted:
                container = c
                break
        if container is None:
            if not containers:
                raise RuntimeError("no W3DContainer in " + str(self.container_file))
            container = containers[0]
        self.container = container

        # hierarchy
        hname = container.get("Hierarchy") or ""
        self.hierarchy_file = resolve_hierarchy_file(self.container_file.parent, hname)
        self.hierarchy = parse_hierarchy(self.hierarchy_file)
        self.rest_world = self._compute_rest_world()

        # subobject -> mesh data
        mesh_list = []
        for sub in container:
            if local(sub.tag) != "SubObject":
                continue
            try:
                bone_index = int(sub.get("BoneIndex", "0") or 0)
            except ValueError:
                bone_index = 0
            for ro in sub:
                if local(ro.tag) != "RenderObject":
                    continue
                for item in ro:
                    if local(item.tag) != "Mesh" or not txt(item):
                        continue
                    mesh_id = txt(item)
                    if only_ids and mesh_id not in only_ids:
                        continue
                    mel = by_mesh.get(mesh_id)
                    if mel is None:
                        continue
                    info = parse_mesh_el(mel)
                    if info is None or not info["triangles"]:
                        continue
                    mesh_list.append({
                        "mesh_id": mesh_id,
                        "subobject_id": sub.get("SubObjectID", ""),
                        "bone_index": bone_index,
                        "info": info,
                    })
        if not mesh_list:
            raise RuntimeError("no renderable meshes in container " + container.get("id", ""))

        # Bounds must be measured from the assembled rest pose. For Skin
        # meshes the XML vertices are bone-local; Normal meshes are already
        # in model space.
        lo = np.array([float("inf")] * 3)
        hi = np.array([-float("inf")] * 3)
        for item in mesh_list:
            info = item["info"]
            vs = np.asarray(info["vertices"], dtype=np.float32)
            geo = str(info.get("geometry_type") or "Normal").lower()
            vstreams = info.get("vertex_streams") or [info["vertices"]]
            istreams = info.get("influence_streams") or []
            skinned = (
                geo == "skin"
                and bool(self.rest_world)
                and any(
                    len(vstreams[s]) == len(vs) and len(istreams[s]) == len(vs)
                    for s in range(min(len(vstreams), len(istreams)))
                )
            )
            if skinned:
                rest, rest_normals, inf_bones, inf_weights = self._skin_rest_geometry(info)
                if inf_bones.shape[0] == 0:
                    skinned = False
            else:
                rest = vs
                rest_normals = np.asarray(info["normals"], dtype=np.float32) if len(info["normals"]) == len(vs) else None
                if (self.w3d_normal_pivots
                        and 0 <= int(item.get("bone_index", 0)) < len(self.rest_world)):
                    bone = int(item["bone_index"])
                    mat = np.asarray(self.rest_world[bone], dtype=np.float32)
                    rest = rest @ mat[:3, :3].T + mat[:3, 3]
                    if rest_normals is not None:
                        try:
                            inv = np.linalg.inv(mat[:3, :3])
                            rest_normals = rest_normals @ inv.T
                            lengths = np.linalg.norm(rest_normals, axis=1, keepdims=True)
                            lengths[lengths < 1e-8] = 1.0
                            rest_normals = rest_normals / lengths
                        except Exception:
                            pass
            item["skinned"] = skinned
            item["rest_geometry"] = rest
            item["rest_normals"] = rest_normals
            item["influence_bones"] = inf_bones if skinned else None
            item["influence_weights"] = inf_weights if skinned else None
            lo = np.minimum(lo, rest.min(axis=0))
            hi = np.maximum(hi, rest.max(axis=0))
        center = (lo + hi) * 0.5
        radius = 0.0
        for item in mesh_list:
            rest = item["rest_geometry"]
            if len(rest):
                d = np.linalg.norm(rest - center, axis=1)
                radius = max(radius, float(d.max()))
        self.center = Vector(tuple(float(v) for v in center))
        self.radius = max(float(radius), 0.001)
        self.min_z = float(lo[2])

        # create Blender geometry (centered at model center)
        for item in mesh_list:
            info = item["info"]
            vs = item["rest_geometry"] - center
            tris = info["triangles"]
            mesh = bpy.data.meshes.new(item["mesh_id"] + "_mesh")
            mesh.from_pydata([tuple(float(c) for c in v) for v in vs], [], tris)
            mesh.update(calc_edges=True)
            uvs = info["uvs"]
            if uvs:
                uv_layer = mesh.uv_layers.new(name="UVMap")
                for poly in mesh.polygons:
                    for li in poly.loop_indices:
                        vi = mesh.loops[li].vertex_index
                        if vi < len(uvs):
                            # The 3ds Max importer uses the W3X TexCoords
                            # directly; do not flip V here.
                            uv_layer.data[li].uv = (uvs[vi][0], uvs[vi][1])
            obj = bpy.data.objects.new(item["mesh_id"], mesh)
            scene.collection.objects.link(obj)
            obj.parent = self.rot_root
            obj["mesh_id"] = item["mesh_id"]

            skinned = bool(item.get("skinned"))
            record = {
                "obj": obj,
                "mesh_id": item["mesh_id"],
                "bone_index": item["bone_index"],
                "geo_type": info["geometry_type"],
                "skinned": skinned,
                "rest_v": vs.copy(),
                "normals": item.get("rest_normals"),
                "influence_bones": item.get("influence_bones"),
                "influence_weights": item.get("influence_weights"),
            }
            self.objects.append(record)

            if record["normals"] is not None:
                try:
                    mesh.normals_split_custom_set_from_vertices([tuple(float(c) for c in n) for n in record["normals"]])
                    mesh.shade_smooth()
                except Exception:
                    pass
            else:
                mesh.shade_flat()

        self._setup_world_and_lights(self.light_cfg, self.scene_preset)
        shadow_preset = payload.get("shadow_scene_preset") or None
        if shadow_preset:
            spec_lights = shadow_preset.get("lights") or []
            si = max(0, min(len(spec_lights) - 1, int(shadow_preset.get("shadow_light", 0))))
            if spec_lights:
                # The shadow pass may intentionally use a different scene
                # (e.g. VXL body + Aircraft shadow for air units).  Only the
                # shadow light ray is needed; body lights stay from the VXL
                # scene.
                self.shadow_ray_override_base = -Vector(spec_lights[si].get("direction", [0.0, 0.0, 1.0])).normalized()
        self._capture_light_rig()
        self._setup_camera_lights()
        # Objects were created before the root empties existed; attach them now
        # so direction rotation and pixel offsets actually affect the model.
        for rec in self.objects:
            rec["obj"].parent = self.rot_root
        self._setup_render_common()
        self.loaded = True
        return {
            "container_id": container.get("id", ""),
            "hierarchy": hname,
            "mesh_ids": [r["mesh_id"] for r in self.objects],
            "bones": len(self.hierarchy),
            "bounds": {"min": [float(v) for v in lo], "max": [float(v) for v in hi],
                       "center": [float(v) for v in self.center], "radius": self.radius},
            "elapsed_sec": time.time() - t0,
        }

    def _setup_render_common(self):
        scene = self.scene
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_mode = "RGBA"
        scene.render.image_settings.color_depth = "8"
        scene.render.image_settings.compression = 15
        scene.render.film_transparent = True
        scene.render.resolution_percentage = 100
        scene.render.use_file_extension = True
        try:
            scene.render.use_persistent_data = True
        except Exception:
            pass
        try:
            scene.eevee.taa_render_samples = 16
        except Exception:
            pass
        try:
            scene.view_settings.view_transform = "Standard"
            scene.view_settings.look = "None"
        except Exception:
            pass
        scene.view_settings.exposure = 0.0
        scene.view_settings.gamma = 1.0

    def _m3_turret_bone_names(self, armatures) -> set[str]:
        names = set()
        for arm in armatures:
            bones = list(arm.data.bones)
            roots = []
            for bone in bones:
                if "turret" not in bone.name.lower():
                    continue
                parent = bone.parent
                top = True
                while parent is not None:
                    if "turret" in parent.name.lower():
                        top = False
                        break
                    parent = parent.parent
                if top:
                    roots.append(bone)
            def add(bone):
                names.add(bone.name)
                for child in bone.children:
                    add(child)
            for bone in roots:
                add(bone)
        return names

    def _delete_mesh_vertices_except(self, mesh, keep: set[int]):
        bm = bmesh.new()
        bm.from_mesh(mesh)
        bm.verts.ensure_lookup_table()
        doomed = [v for v in bm.verts if v.index not in keep]
        if doomed:
            bmesh.ops.delete(bm, geom=doomed, context="VERTS")
        bm.to_mesh(mesh)
        bm.free()
        mesh.update()

    def _split_m3_turret_meshes(self, meshes, armatures, enabled: bool):
        self.m3_part_objects = {"body": [], "turret": []}
        if not enabled or not meshes:
            self.m3_part_objects["body"] = list(meshes)
            return meshes
        turret_names = self._m3_turret_bone_names(armatures)
        if not turret_names:
            self.m3_part_objects["body"] = list(meshes)
            return meshes
        original_meshes = list(meshes)
        result = []
        for obj in meshes:
            groups = {vg.index for vg in obj.vertex_groups if vg.name in turret_names}
            keep_turret = []
            if groups:
                for v in obj.data.vertices:
                    weight = sum(g.weight for g in v.groups if g.group in groups)
                    if weight > 0.5:
                        keep_turret.append(v.index)
            if not keep_turret:
                self.m3_part_objects["body"].append(obj)
                result.append(obj)
                continue
            if len(keep_turret) == len(obj.data.vertices):
                self.m3_part_objects["turret"].append(obj)
                result.append(obj)
                continue
            turret = obj.copy()
            turret.data = obj.data.copy()
            self.scene.collection.objects.link(turret)
            turret.name = obj.name + "__turret"
            self._delete_mesh_vertices_except(turret.data, set(keep_turret))
            body_keep = set(range(len(obj.data.vertices))) - set(keep_turret)
            self._delete_mesh_vertices_except(obj.data, body_keep)
            self.m3_part_objects["body"].append(obj)
            self.m3_part_objects["turret"].append(turret)
            result.extend([obj, turret])
        # Some M3 vehicles (for example DarkPhoenix) attach every mesh under
        # turret bones.  An empty body preview would make the whole model look
        # missing when the default body part is selected; fall back to the
        # original un-split mesh list in that case.
        if not self.m3_part_objects["body"]:
            self.m3_part_objects = {"body": original_meshes, "turret": []}
            return original_meshes
        return result

    def _set_m3_part(self, part: str = "body"):
        part_objects = getattr(self, "m3_part_objects", {})
        # If a model has only turret-weighted meshes, show the whole model in
        # the body part instead of an empty preview.
        if part == "body":
            body_objs = part_objects.get("body") or []
            if not any(obj is not None and len(obj.data.polygons) for obj in body_objs):
                for rec in self.objects:
                    obj = rec.get("obj")
                    if obj is not None:
                        obj.hide_render = False
                bpy.context.view_layer.update()
                return
        for part_name, objects in getattr(self, "m3_part_objects", {}).items():
            visible = (part_name == "body" and part == "body") or (
                part_name == "turret" and part == "turret"
            )
            for obj in objects:
                obj.hide_render = not visible
        bpy.context.view_layer.update()

    def _load_glb(self, payload: dict, t0: float):
        self.source_kind = "m3"
        self.glb_file = Path(payload["glb_file"])
        if not self.glb_file.is_file():
            raise RuntimeError("GLB file not found: " + str(self.glb_file))
        self.scene.render.fps = 30
        bpy.ops.import_scene.gltf(filepath=str(self.glb_file))
        scene = self.scene
        for coll in bpy.data.collections:
            if coll.name == "glTF_not_exported":
                coll.hide_render = True
                for obj in coll.objects:
                    obj.hide_render = True
        model_objects = []
        for obj in scene.objects:
            if obj.type not in ("MESH", "ARMATURE"):
                continue
            if any(c.name == "glTF_not_exported" for c in obj.users_collection):
                continue
            model_objects.append(obj)
        meshes = [o for o in model_objects if o.type == "MESH"]
        armatures = [o for o in model_objects if o.type == "ARMATURE"]
        if not meshes:
            raise RuntimeError("no renderable mesh in GLB: " + str(self.glb_file))
        meshes = self._split_m3_turret_meshes(
            meshes, armatures, bool(payload.get("m3_auto_split_turret")),
        )
        for mesh in meshes:
            if mesh not in model_objects:
                model_objects.append(mesh)

        self.m3_actions = {a.name: a for a in bpy.data.actions}
        owners = [
            o for o in scene.objects
            if o.animation_data and (o.animation_data.action or o.animation_data.nla_tracks)
        ]
        self.m3_action_owners = owners
        self.m3_action_owner = next((o for o in owners if o.type == "ARMATURE"),
                                    owners[0] if owners else None)
        for obj in owners:
            ad = obj.animation_data
            ad.use_nla = False
            for track in list(ad.nla_tracks):
                ad.nla_tracks.remove(track)
            ad.action = None
        scene.frame_set(0)
        bpy.context.view_layer.update()

        deps = bpy.context.evaluated_depsgraph_get()
        point_sets = []
        for obj in meshes:
            eo = obj.evaluated_get(deps)
            em = eo.to_mesh()
            co = np.empty(len(em.vertices) * 3, dtype=np.float32)
            em.vertices.foreach_get("co", co)
            co = co.reshape(-1, 3)
            mw = np.asarray(eo.matrix_world, dtype=np.float32)
            point_sets.append(co @ mw[:3, :3].T + mw[:3, 3])
            eo.to_mesh_clear()
        if not point_sets:
            raise RuntimeError("no vertices in GLB: " + str(self.glb_file))
        points = np.concatenate(point_sets, axis=0)
        lo = points.min(axis=0)
        hi = points.max(axis=0)
        center = (lo + hi) * 0.5
        radius = float(np.linalg.norm(points - center, axis=1).max())

        # Parent the imported hierarchy under one empty so the existing camera
        # orbit and canvas offsets can move it without touching the armature.
        roots = set()
        for obj in model_objects:
            root = obj
            while root.parent is not None:
                root = root.parent
            roots.add(root)
        self.m3_root = bpy.data.objects.new("M3Root", None)
        scene.collection.objects.link(self.m3_root)
        for root in roots:
            world = root.matrix_world.copy()
            root.parent = self.m3_root
            root.matrix_world = world
        # Preserve the M3 ground origin in Z; the floor occluder below hides
        # parts that the animation pushes below ground.
        self.m3_root.location = Vector((-float(center[0]), -float(center[1]), 0.0))
        self.center = Vector((0.0, 0.0, 0.0))
        self.radius = max(radius, 0.001)
        self.min_z = 0.0
        self.objects = [{"obj": obj, "mesh_id": obj.name} for obj in meshes]
        self._apply_glb_texture_overrides(payload.get("glb_texture_overrides") or {})
        self.m3_house_masks = payload.get("glb_house_masks") or {}
        self._prepare_m3_materials(meshes)
        self._prepare_m3_house_materials(meshes)

        self._setup_world_and_lights(self.light_cfg, self.scene_preset)
        self._capture_light_rig()
        self._setup_camera_lights()
        self.m3_root.parent = self.rot_root
        self._setup_render_common()
        self.loaded = True
        return {
            "container_id": payload.get("container_id", ""),
            "hierarchy": payload.get("container_id", ""),
            "mesh_ids": [o.name for o in meshes],
            "bones": sum(len(a.data.bones) for a in armatures),
            "actions": sorted(self.m3_actions),
            "bounds": {"min": [float(lo[0] - center[0]), float(lo[1] - center[1]), float(lo[2])],
                       "max": [float(hi[0] - center[0]), float(hi[1] - center[1]), float(hi[2])],
                       "center": [0.0, 0.0, 0.0], "radius": self.radius},
            "elapsed_sec": time.time() - t0,
        }

    def _set_vxl_palette(self, colors):
        image = self.vxl_palette_image
        if image is None:
            return
        arr = np.zeros((256, 4), dtype=np.float32)
        for i, color in enumerate(list(colors or [])[:256]):
            if not color or len(color) < 3:
                continue
            arr[i, 0] = srgb_to_linear(max(0.0, min(255.0, float(color[0]))) / 255.0)
            arr[i, 1] = srgb_to_linear(max(0.0, min(255.0, float(color[1]))) / 255.0)
            arr[i, 2] = srgb_to_linear(max(0.0, min(255.0, float(color[2]))) / 255.0)
            arr[i, 3] = 1.0
        image.pixels.foreach_set(arr.ravel())
        image.update()

    def _make_vxl_material(self):
        image = bpy.data.images.new("VXL_Palette", width=256, height=1, alpha=False)
        image.colorspace_settings.name = "Non-Color"
        self.vxl_palette_image = image
        mat = bpy.data.materials.new("VXL_PaletteMaterial")
        mat.use_nodes = True
        mat.use_backface_culling = False
        nt = mat.node_tree
        bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf is None:
            bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = image
        tex.interpolation = "Closest"
        tex.extension = "EXTEND"
        tex.label = "VXL palette"
        nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        bsdf.inputs["Roughness"].default_value = 0.62
        bsdf.inputs["Metallic"].default_value = 0.0
        try:
            bsdf.inputs["Specular IOR Level"].default_value = 0.3
        except Exception:
            pass
        self.vxl_material = mat
        return mat

    def _new_mask_material(self, name: str):
        mat = bpy.data.materials.new(name)
        mat.use_nodes = True
        nt = mat.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        emission = nt.nodes.new("ShaderNodeEmission")
        emission.inputs[1].default_value = 1.0
        nt.links.new(emission.outputs[0], out.inputs["Surface"])
        return mat, nt, emission

    def _mask_material_from_image(self, name: str, image, channel: str | None = None,
                                  invert: bool = False):
        mat, nt, emission = self._new_mask_material(name)
        if image is None:
            emission.inputs[0].default_value = (0.0, 0.0, 0.0, 1.0)
            return mat
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = image
        tex.interpolation = "Linear"
        source = tex.outputs.get("Color")
        if channel and channel.upper() == "A":
            source = tex.outputs.get("Alpha")
        elif channel and channel.upper() in ("R", "G", "B"):
            sep = nt.nodes.new("ShaderNodeSeparateColor")
            nt.links.new(tex.outputs.get("Color"), sep.inputs[0])
            source = sep.outputs[{"R": "Red", "G": "Green", "B": "Blue"}[channel.upper()]]
        if source is None:
            source = tex.outputs.get("Color") or tex.outputs[0]
        if invert:
            inv = nt.nodes.new("ShaderNodeMath")
            inv.operation = "SUBTRACT"
            inv.use_clamp = True
            inv.inputs[0].default_value = 1.0
            nt.links.new(source, inv.inputs[1])
            source = inv.outputs[0]
        nt.links.new(source, emission.inputs[0])
        return mat

    def _vxl_house_mask_material(self):
        if getattr(self, "vxl_house_mask_material", None) is not None:
            return self.vxl_house_mask_material
        image = bpy.data.images.new("VXL_HouseMask", width=256, height=1, alpha=False)
        image.colorspace_settings.name = "Non-Color"
        arr = np.zeros((1, 256, 4), dtype=np.float32)
        arr[0, 16:32, :] = 1.0
        arr[:, :, 3] = 1.0
        image.pixels.foreach_set(arr.ravel())
        image.update()
        self.vxl_house_mask_material = self._mask_material_from_image(
            "VXL_HouseMaskMaterial", image,
        )
        return self.vxl_house_mask_material

    def _apply_house_mask_materials(self, payload: dict):
        saved = []
        def replace(obj, materials):
            saved.append((obj, list(obj.data.materials)))
            obj.data.materials.clear()
            for mat in materials:
                obj.data.materials.append(mat)
        if self.source_kind == "vxl":
            mat = self._vxl_house_mask_material()
            for rec in self.objects:
                replace(rec["obj"], [mat] * max(1, len(rec["obj"].data.materials)))
        elif self.source_kind == "m3":
            channel = str(payload.get("m3_house_channel") or "A").upper()
            by_name = {}
            if channel in ("A", "R", "G", "B"):
                cache = {}
                for rec in self.m3_house_nodes:
                    mask_path = str(self.m3_house_masks.get(rec["mat"].name) or "")
                    if mask_path and Path(mask_path).is_file():
                        if mask_path not in cache:
                            image = bpy.data.images.load(mask_path, check_existing=True)
                            try:
                                image.colorspace_settings.name = "Non-Color"
                            except Exception:
                                pass
                            cache[mask_path] = image
                        by_name[rec["mat"].name] = self._mask_material_from_image(
                            rec["mat"].name + "__house_mask",
                            cache[mask_path],
                        )
                    else:
                        by_name[rec["mat"].name] = self._mask_material_from_image(
                            rec["mat"].name + "__house_mask",
                            rec["image"].image, channel, invert=True,
                        )
            black = self._mask_material_from_image(
                "M3_house_mask_black", None,
            )
            for rec in self.objects:
                obj = rec["obj"]
                mats = []
                for old in obj.data.materials:
                    mats.append(by_name.get(old.name if old else "", black))
                replace(obj, mats or [black])
        else:
            paths = payload.get("house_mask_map") or {}
            cache = {}
            black = self._mask_material_from_image("W3X_house_mask_black", None)
            for rec in self.objects:
                obj = rec["obj"]
                mesh_id = rec.get("mesh_id") or ""
                path = paths.get(mesh_id)
                mat = black
                if path:
                    if path not in cache:
                        image = bpy.data.images.load(path, check_existing=True)
                        try:
                            image.colorspace_settings.name = "Non-Color"
                        except Exception:
                            pass
                        cache[path] = self._mask_material_from_image(
                            "W3X_house_mask", image,
                        )
                    mat = cache[path]
                replace(obj, [mat] * max(1, len(obj.data.materials)))
        bpy.context.view_layer.update()
        return saved

    def _make_normal_material(self):
        """Camera-space normal pass material (RGB = normal * 0.5 + 0.5)."""
        mat = bpy.data.materials.new("VXL_NormalPassMaterial")
        mat.use_nodes = True
        nt = mat.node_tree
        for node in list(nt.nodes):
            nt.nodes.remove(node)
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        emit = nt.nodes.new("ShaderNodeEmission")
        geo = nt.nodes.new("ShaderNodeNewGeometry")
        transform = nt.nodes.new("ShaderNodeVectorTransform")
        transform.vector_type = "NORMAL"
        transform.convert_from = "WORLD"
        transform.convert_to = "CAMERA"
        mul = nt.nodes.new("ShaderNodeVectorMath")
        mul.operation = "MULTIPLY"
        mul.inputs[1].default_value = (0.5, 0.5, 0.5)
        add = nt.nodes.new("ShaderNodeVectorMath")
        add.operation = "ADD"
        add.inputs[1].default_value = (0.5, 0.5, 0.5)
        nt.links.new(geo.outputs["Normal"], transform.inputs["Vector"])
        nt.links.new(transform.outputs["Vector"], mul.inputs[0])
        nt.links.new(mul.outputs["Vector"], add.inputs[0])
        nt.links.new(add.outputs["Vector"], emit.inputs["Color"])
        nt.links.new(emit.outputs[0], out.inputs["Surface"])
        return mat

    def _make_albedo_material(self):
        """Unlit palette colour pass used by the screen-space surface shader."""
        mat = bpy.data.materials.new("VXL_AlbedoPassMaterial")
        mat.use_nodes = True
        nt = mat.node_tree
        for node in list(nt.nodes):
            nt.nodes.remove(node)
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        emit = nt.nodes.new("ShaderNodeEmission")
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = self.vxl_palette_image
        tex.interpolation = "Closest"
        tex.extension = "EXTEND"
        nt.links.new(tex.outputs["Color"], emit.inputs["Color"])
        nt.links.new(emit.outputs[0], out.inputs["Surface"])
        return mat

    def _load_vxl(self, payload: dict, t0: float):
        from w3xrenderer import vxl as vxlsrc
        from w3xrenderer import hd2d as hd2dsrc

        self.source_kind = "vxl"
        self.hd2d = bool(payload.get("hd2d"))
        vxl_path = Path(payload["vxl_file"])
        if not vxl_path.is_file():
            raise RuntimeError("VXL file not found: " + str(vxl_path))
        vxl_data = vxlsrc.read_vxl(vxl_path)
        hva_data = None
        hva_path = payload.get("hva_file") or ""
        if hva_path:
            hp = Path(hva_path)
            if hp.is_file():
                hva_data = vxlsrc.read_hva(hp)
        part_specs = [("body", vxl_data, hva_data)]
        if payload.get("turret_file"):
            turret_path = Path(payload["turret_file"])
            if not turret_path.is_file():
                raise RuntimeError("turret VXL file not found: " + str(turret_path))
            turret_data = vxlsrc.read_vxl(turret_path)
            turret_hva = None
            turret_hva_path = payload.get("turret_hva_file") or ""
            if turret_hva_path and Path(turret_hva_path).is_file():
                turret_hva = vxlsrc.read_hva(Path(turret_hva_path))
            part_specs.append(("turret", turret_data, turret_hva))
            if payload.get("barrel_file"):
                barrel_path = Path(payload["barrel_file"])
                if not barrel_path.is_file():
                    raise RuntimeError("barrel VXL file not found: " + str(barrel_path))
                barrel_data = vxlsrc.read_vxl(barrel_path)
                barrel_hva = None
                barrel_hva_path = payload.get("barrel_hva_file") or ""
                if barrel_hva_path and Path(barrel_hva_path).is_file():
                    barrel_hva = vxlsrc.read_hva(Path(barrel_hva_path))
                part_specs.append(("barrel", barrel_data, barrel_hva))
        self.scene.render.fps = 30
        smooth_surfaces = bool(payload.get("vxl_smooth", True))
        material = self._make_vxl_material()
        palette = payload.get("vxl_palette") or []
        self._set_vxl_palette(palette)
        color_map = None
        if self.hd2d:
            color_map = hd2dsrc.build_color_map(
                [section for _, part_data, _ in part_specs
                 for section in part_data.get("sections", [])], palette,
                int(payload.get("hd2d_color_threshold", 128) or 0),
            )
        scene = self.scene
        self.vxl_root = bpy.data.objects.new("VXLRoot", None)
        scene.collection.objects.link(self.vxl_root)
        self.vxl_part_objects = {}
        point_sets = []

        def build_part(part_name, part_data, part_hva, collect_points=False):
            part_points = []
            for section in part_data.get("sections", []):
                build_section = section
                if color_map is not None:
                    build_section = dict(section)
                    build_section["voxels"] = hd2dsrc.apply_color_map(
                        np.asarray(section["voxels"], dtype=np.uint8), color_map
                    )
                if self.hd2d:
                    mesh_data = hd2dsrc.build_section_hd2d(
                        build_section, smooth=smooth_surfaces,
                    )
                else:
                    mesh_data = vxlsrc.build_section_mesh(
                        section, smooth=smooth_surfaces,
                    )
                if not mesh_data["quads"]:
                    continue
                tag = "%s_%d" % (part_name, section["index"])
                mesh = bpy.data.meshes.new("VXL_" + tag)
                mesh.from_pydata(mesh_data["vertices"], [], mesh_data["quads"])
                mesh.update(calc_edges=True)
                uv_layer = mesh.uv_layers.new(name="UVMap")
                for poly, color_index in zip(mesh.polygons, mesh_data["colors"]):
                    u = (int(color_index) + 0.5) / 256.0
                    for li in poly.loop_indices:
                        uv_layer.data[li].uv = (u, 0.5)
                mesh.materials.append(material)
                mesh.shade_smooth()
                loop_normals = []
                if mesh_data.get("loop_normals"):
                    for normals in mesh_data["loop_normals"]:
                        loop_normals.extend([tuple(n) for n in normals])
                else:
                    for normal in mesh_data["normals"]:
                        loop_normals.extend([tuple(normal)] * 4)
                try:
                    mesh.normals_split_custom_set(loop_normals)
                except Exception:
                    pass
                obj = bpy.data.objects.new("VXL_" + tag, mesh)
                scene.collection.objects.link(obj)
                obj.parent = self.vxl_root
                mesh_id = "%s_%d" % (part_name, section["index"])
                self.objects.append({"obj": obj, "mesh_id": mesh_id, "part": part_name})
                self.vxl_part_objects.setdefault(part_name, []).append(obj)
                raw_hva = None
                if part_hva and section["index"] < part_hva.get("section_count", 0):
                    raw_hva = part_hva["matrices"][:, section["index"], :]
                self.vxl_sections.append({
                    "obj": obj,
                    "mesh_id": mesh_id,
                    "part": part_name,
                    "hva_raw": raw_hva,
                    "hva_multiplier": float(section.get("hva_multiplier", 1.0)),
                    "scale": list(mesh_data.get("scale") or [1.0, 1.0, 1.0]),
                })
                if collect_points:
                    part_points.append(np.asarray(mesh_data["vertices"], dtype=np.float32))
            return part_points

        for part_name, part_data, part_hva in part_specs:
            if part_name == "body":
                point_sets.extend(build_part(part_name, part_data, part_hva, True))
            else:
                build_part(part_name, part_data, part_hva)
        if not self.objects:
            raise RuntimeError("no renderable VXL sections in " + str(vxl_path))
        if not point_sets:
            raise RuntimeError("no renderable body VXL sections in " + str(vxl_path))
        points = np.concatenate(point_sets, axis=0)
        lo = points.min(axis=0)
        hi = points.max(axis=0)
        center = (lo + hi) * 0.5
        radius = float(np.linalg.norm(points - center, axis=1).max())
        # VXL/VOX are authored facing ↓.  Bake the default 180° flip into the
        # model root at load time, so top/side views and thumbnails also show
        # the default direction as ↑.  The renderer yaw offset no longer adds
        # this 180° separately.
        self.vxl_root.location = Vector((float(center[0]), float(center[1]), 0.0))
        self.vxl_root.rotation_euler = (0.0, 0.0, math.pi)
        self.center = Vector((0.0, 0.0, 0.0))
        self.radius = max(radius, 0.001)
        self.min_z = 0.0
        self._setup_world_and_lights(self.light_cfg, self.scene_preset)
        self._capture_light_rig()
        self._setup_camera_lights()
        self.vxl_root.parent = self.rot_root
        self._setup_render_common()
        self.loaded = True
        return {
            "container_id": payload.get("container_id", ""),
            "hierarchy": payload.get("container_id", ""),
            "mesh_ids": [r["mesh_id"] for r in self.objects],
            "sections": len(self.vxl_sections),
            "quads": sum(len(s["obj"].data.polygons) for s in self.vxl_sections),
            "bounds": {
                "min": [float(lo[0] - center[0]), float(lo[1] - center[1]), float(lo[2])],
                "max": [float(hi[0] - center[0]), float(hi[1] - center[1]), float(hi[2])],
                "center": [0.0, 0.0, 0.0],
                "radius": self.radius,
            },
            "elapsed_sec": time.time() - t0,
        }

    def _apply_vxl_frame(self, frame: int):
        for rec in self.vxl_sections:
            obj = rec["obj"]
            raw = rec.get("hva_raw")
            if raw is None or len(raw) == 0:
                obj.matrix_basis = Matrix.Identity(4)
                continue
            index = max(0, min(len(raw) - 1, int(frame)))
            h = raw[index]
            mult = float(rec.get("hva_multiplier", 1.0))
            scale = rec.get("scale") or [1.0, 1.0, 1.0]
            obj.matrix_basis = Matrix((
                (float(h[0]), float(h[1]), float(h[2]), float(h[3]) * mult * scale[0]),
                (float(h[4]), float(h[5]), float(h[6]), float(h[7]) * mult * scale[1]),
                (float(h[8]), float(h[9]), float(h[10]), float(h[11]) * mult * scale[2]),
                (0.0, 0.0, 0.0, 1.0),
            ))
        bpy.context.view_layer.update()

    def _set_vxl_part(self, part: str = "body"):
        """Show only one logical VXL layer for the current render pass."""
        show = {"turret", "barrel"} if part == "turret" else {"body"}
        for part_name, objects in getattr(self, "vxl_part_objects", {}).items():
            visible = part_name in show
            for obj in objects:
                obj.hide_render = not visible
        bpy.context.view_layer.update()

    def _prepare_m3_materials(self, meshes):
        """Use SC2 emissive masks correctly in glTF materials.

        SC2 M3 files often store the emissive mask in the emissive texture's
        alpha channel while RGB is pure white.  glTF ignores texture alpha for
        emission, so a white texture would wash out the whole model.  Multiply
        the emissive RGB by its own alpha before feeding the Principled BSDF.
        """
        for obj in meshes:
            for mat in obj.data.materials:
                if mat is None or not mat.use_nodes:
                    continue
                nt = mat.node_tree
                bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
                if bsdf is None:
                    continue
                em = bsdf.inputs.get("Emission Color") or bsdf.inputs.get("Emission")
                if em is None or not em.is_linked:
                    continue
                link = em.links[0]
                src = link.from_node
                if src.type != "TEX_IMAGE" or src.image is None:
                    continue
                if src.get("m3_emissive_alpha_fixed"):
                    continue
                alpha = src.outputs.get("Alpha")
                color = src.outputs.get("Color") or src.outputs[0]
                if alpha is None:
                    continue
                mix = nt.nodes.new("ShaderNodeMixRGB")
                mix.blend_type = "MULTIPLY"
                mix.label = "SC2 emission mask"
                mix.inputs[0].default_value = 1.0
                nt.links.remove(link)
                nt.links.new(color, mix.inputs[1])
                nt.links.new(alpha, mix.inputs[2])
                nt.links.new(mix.outputs[0], em)
                src["m3_emissive_alpha_fixed"] = True

    def _apply_glb_texture_overrides(self, overrides: dict):
        """Replace glTF material images with manually selected files."""
        for material_name, channels in (overrides or {}).items():
            material = bpy.data.materials.get(material_name)
            if material is None or not material.use_nodes:
                continue
            nt = material.node_tree
            bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
            if bsdf is None:
                continue
            for channel, path in (channels or {}).items():
                if not path or not Path(path).is_file():
                    continue
                if channel == "diffuse":
                    socket = bsdf.inputs.get("Base Color")
                    colorspace = "sRGB"
                elif channel == "normal":
                    socket = bsdf.inputs.get("Normal")
                    colorspace = "Non-Color"
                elif channel == "emissive":
                    socket = bsdf.inputs.get("Emission Color") or bsdf.inputs.get("Emission")
                    colorspace = "sRGB"
                else:
                    continue
                if socket is None or not socket.is_linked:
                    continue
                node = socket.links[0].from_node
                seen = set()
                while node is not None and node.type != "TEX_IMAGE" and node not in seen:
                    seen.add(node)
                    # M3 house colour inserts a MixRGB between the base image
                    # and Base Color.  Follow its Color1 input back to the
                    # diffuse image instead of its Fac/mask branch.
                    if node.type == "MIX_RGB" and len(node.inputs) > 1 and node.inputs[1].is_linked:
                        node = node.inputs[1].links[0].from_node
                        continue
                    node = next(
                        (inp.links[0].from_node for inp in node.inputs if inp.is_linked),
                        None,
                    )
                if node is None or node.type != "TEX_IMAGE":
                    continue
                image = bpy.data.images.load(path, check_existing=True)
                try:
                    image.colorspace_settings.name = colorspace
                except Exception:
                    pass
                node.image = image

    def _prepare_m3_house_materials(self, meshes):
        """Wire the SC2 texture's built-in channel in as the team-color mask."""
        seen = set()
        for obj in meshes:
            for mat in obj.data.materials:
                if mat is None or not mat.use_nodes or mat.name in seen:
                    continue
                seen.add(mat.name)
                nt = mat.node_tree
                bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
                if bsdf is None:
                    continue
                base = bsdf.inputs.get("Base Color")
                if base is None or not base.is_linked:
                    continue
                link = base.links[0]
                src = link.from_node
                if src.type != "TEX_IMAGE" or src.image is None:
                    continue
                color_out = src.outputs.get("Color") or src.outputs[0]
                if color_out is None:
                    continue
                sep = nt.nodes.new("ShaderNodeSeparateColor")
                nt.links.new(color_out, sep.inputs[0])
                inv = nt.nodes.new("ShaderNodeMath")
                inv.operation = "SUBTRACT"
                inv.use_clamp = True
                inv.inputs[0].default_value = 1.0
                mix = nt.nodes.new("ShaderNodeMixRGB")
                mix.label = "SC2 team color"
                mix.inputs[0].default_value = 0.0
                nt.links.remove(link)
                nt.links.new(color_out, mix.inputs[1])
                nt.links.new(mix.outputs[0], base)
                self.m3_house_nodes.append({
                    "mat": mat, "nt": nt, "image": src, "sep": sep, "inv": inv, "mix": mix,
                })

    def _apply_m3_house_color(self, payload: dict):
        if not self.m3_house_nodes:
            return
        raw = str(payload.get("house_color") or "#7B2FD1").strip().lstrip("#")
        if len(raw) == 3:
            raw = "".join(c * 2 for c in raw)
        try:
            if len(raw) != 6:
                raise ValueError
            srgb = [int(raw[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
        except ValueError:
            srgb = [123 / 255.0, 47 / 255.0, 209 / 255.0]
        def linear(v):
            return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
        house = [linear(v) for v in srgb]
        on = bool(payload.get("house_color_on", True))
        channel = str(payload.get("m3_house_channel") or "A").strip().upper()
        blend_raw = str(payload.get("house_blend") or "multiply").lower()
        if blend_raw == "add":
            blend = "ADD"
        elif blend_raw == "color":
            blend = "COLOR"
        else:
            blend = "MULTIPLY"
        names = {"R": "Red", "G": "Green", "B": "Blue"}
        for rec in self.m3_house_nodes:
            mix = rec["mix"]
            inv = rec["inv"]
            nt = rec["nt"]
            for link in list(mix.inputs[0].links):
                nt.links.remove(link)
            mask_node = None
            mask_path = str(self.m3_house_masks.get(rec["mat"].name) or "")
            if on and mask_path and Path(mask_path).is_file():
                mask_node = rec.get("mask_node")
                if mask_node is None:
                    mask_node = nt.nodes.new("ShaderNodeTexImage")
                    rec["mask_node"] = mask_node
                try:
                    mask_node.image = bpy.data.images.load(mask_path, check_existing=True)
                    try:
                        mask_node.image.colorspace_settings.name = "Non-Color"
                    except Exception:
                        pass
                except Exception:
                    mask_node = None
            if mask_node is not None and mask_node.image is not None:
                nt.links.new(mask_node.outputs["Color"], mix.inputs[0])
            elif on and (channel == "A" or channel in names):
                if channel == "A":
                    mask = rec["image"].outputs.get("Alpha")
                else:
                    mask = rec["sep"].outputs.get(names[channel])
                if mask is not None:
                    for link in list(inv.inputs[1].links):
                        nt.links.remove(link)
                    nt.links.new(mask, inv.inputs[1])
                    nt.links.new(inv.outputs[0], mix.inputs[0])
            mix.inputs[0].default_value = 0.0
            mix.inputs[2].default_value = (house[0], house[1], house[2], 1.0)
            mix.blend_type = blend

    def _reset_m3_pose(self):
        for obj in self.m3_action_owners:
            ad = obj.animation_data
            if ad is not None:
                try:
                    ad.use_nla = False
                except Exception:
                    pass
                ad.action = None
        self.scene.frame_set(0)
        bpy.context.view_layer.update()

    def _apply_m3_action(self, action_name: str, frame: int):
        action = self.m3_actions.get(action_name)
        if action is None:
            raise RuntimeError("M3 animation not found in GLB: " + str(action_name))
        applied = 0
        for obj in self.m3_action_owners:
            ad = obj.animation_data
            if ad is None:
                continue
            slot = None
            try:
                slots = list(action.slots)
            except Exception:
                slots = []
            for candidate in slots:
                ident = str(getattr(candidate, "identifier", "") or "").lower()
                if obj.name.lower() in ident:
                    slot = candidate
                    break
            if slots and slot is None:
                # Single-slot armature actions are the normal glTF case.
                if len(slots) == 1:
                    slot = slots[0]
                else:
                    continue
            ad.use_nla = False
            ad.action = action
            if slot is not None and hasattr(ad, "action_slot"):
                try:
                    ad.action_slot = slot
                except Exception:
                    pass
            applied += 1
        if not applied:
            raise RuntimeError("M3 animation has no action slot for this armature: " + str(action_name))
        self.scene.frame_set(int(frame))
        bpy.context.view_layer.update()

    # -- hierarchy / animation --------------------------------------------
    def _skin_rest_geometry(self, info):
        """Assemble a Skin mesh from all per-influence vertex streams.

        W3X stores one vertex/normal/influence stream per influencing bone.
        The 3ds Max importer concatenates all vertex and UV arrays and uses
        the first influence stream; for rendering we instead blend every
        stream by its bone weight. At the rest pose the streams describe the
        same world position, so this does not change the silhouette.
        """
        vstreams = info.get("vertex_streams") or [info["vertices"]]
        istreams = info.get("influence_streams") or []
        nstreams = info.get("normal_streams") or []
        vs0 = np.asarray(vstreams[0], dtype=np.float32)
        n = len(vs0)
        if n == 0 or not istreams or not self.rest_world:
            normals = info.get("normals") or []
            rest_n = np.asarray(normals, dtype=np.float32) if len(normals) == n else None
            return vs0, rest_n, np.zeros((0, n), dtype=np.int32), np.zeros((0, n), dtype=np.float32)

        streams = []
        for s in range(min(len(vstreams), len(istreams))):
            if len(vstreams[s]) != n or len(istreams[s]) != n:
                continue
            vs = np.asarray(vstreams[s], dtype=np.float32)
            inf = istreams[s]
            bones = np.asarray([b for b, _ in inf], dtype=np.int32)
            weights = np.asarray([max(0.0, w) for _, w in inf], dtype=np.float32)
            normals = None
            if s < len(nstreams) and len(nstreams[s]) == n:
                normals = np.asarray(nstreams[s], dtype=np.float32)
            streams.append((vs, bones, weights, normals))
        if not streams:
            normals = info.get("normals") or []
            rest_n = np.asarray(normals, dtype=np.float32) if len(normals) == n else None
            return vs0, rest_n, np.zeros((0, n), dtype=np.int32), np.zeros((0, n), dtype=np.float32)

        rest_acc = np.zeros((n, 3), dtype=np.float32)
        norm_acc = np.zeros((n, 3), dtype=np.float32)
        wsum = np.zeros(n, dtype=np.float32)
        nsum = np.zeros(n, dtype=np.float32)
        bone_table = np.zeros((len(streams), n), dtype=np.int32)
        weight_table = np.zeros((len(streams), n), dtype=np.float32)
        for s, (vs, bones, weights, normals) in enumerate(streams):
            bone_table[s] = bones
            weight_table[s] = weights
            valid = (weights > 0) & (bones >= 0) & (bones < len(self.rest_world))
            for b in np.unique(bones[valid]):
                idx = valid & (bones == b)
                m = np.array(self.rest_world[int(b)], dtype=np.float32)
                r = m[:3, :3]
                t = m[:3, 3]
                rest_acc[idx] += weights[idx, None] * (vs[idx] @ r.T + t)
                wsum[idx] += weights[idx]
                if normals is not None:
                    norm_acc[idx] += weights[idx, None] * (normals[idx] @ r.T)
                    nsum[idx] += weights[idx]

        good = wsum > 1e-8
        rest = vs0.copy()
        rest[good] = rest_acc[good] / wsum[good, None]
        # Vertices without any usable influence keep their first-stream local
        # position. They are normally unused padding vertices.
        out_n = None
        if nsum.sum() > 0:
            out_n = np.zeros((n, 3), dtype=np.float32)
            ngood = nsum > 1e-8
            out_n[ngood] = norm_acc[ngood] / nsum[ngood, None]
            ln = np.linalg.norm(out_n, axis=1, keepdims=True)
            ln[ln < 1e-8] = 1.0
            out_n = out_n / ln
        weights_total = weight_table.sum(axis=0)
        good_w = weights_total > 1e-8
        weight_table[:, good_w] /= weights_total[good_w]
        weight_table[:, ~good_w] = 0.0
        # This pipeline uses rigid skinning: each vertex follows exactly one
        # bone. The default picks the dominant (highest-weight) influence,
        # breaking ties in XML stream order. W3X_SKIN_MODE is a calibration
        # hook for comparing against the 3ds Max importer.
        if self.skin_mode == "soft":
            pass
        elif bone_table.shape[0] > 1:
            eligible = (bone_table >= 0) & (bone_table < len(self.rest_world))
            select_w = np.where(eligible, weight_table, 0.0)
            if self.skin_mode in ("rigid_first", "rigid_first_active"):
                chosen = np.zeros(n, dtype=np.int32)
                if self.skin_mode == "rigid_first_active":
                    active = select_w > 1e-8
                    has = active.any(axis=0)
                    chosen[has] = np.argmax(active[:, has], axis=0)
                selected_w = select_w[chosen, np.arange(n)]
                bone_table = bone_table[chosen, np.arange(n)][None, :]
                weight_table = (selected_w > 1e-8).astype(np.float32)[None, :]
            else:
                best = np.argmax(select_w, axis=0)
                cols = np.arange(n)
                best_bones = bone_table[best, cols]
                best_w = select_w[best, cols]
                bone_table = best_bones[None, :]
                weight_table = (best_w > 1e-8).astype(np.float32)[None, :]
        return rest, out_n, bone_table, weight_table

    def _compute_rest_world(self):
        n = len(self.hierarchy)
        if n == 0:
            return []
        rest = [Matrix.Identity(4) for _ in range(n)]
        done = [False] * n

        def calc(i):
            if done[i]:
                return rest[i]
            p = self.hierarchy[i]
            t = Vector(p["translation"])
            q = Quaternion((p["rotation"][3], p["rotation"][0], p["rotation"][1], p["rotation"][2]))
            local = Matrix.Translation(t) @ q.to_matrix().to_4x4()
            parent = p["parent"]
            if 0 <= parent < n and parent != i:
                rest[i] = calc(parent) @ local
            else:
                rest[i] = local
            done[i] = True
            return rest[i]

        for i in range(n):
            calc(i)
        return rest

    def _get_animation(self, path: Path):
        key = str(path)
        if key in self.anim_cache:
            return self.anim_cache[key]
        data = parse_animation_file(path)
        self.anim_cache[key] = data
        return data

    def _ensure_weapon_attachments(self):
        """Find root-level weapon/prop bones and attach them to the nearest hand.

        RA3 weapon props (Tanya's props1/props2, the archer's b_bow_center and
        arrow, Desolator's b_lnozzle/b_rnozzle) live at the hierarchy root
        instead of under a hand. The game attaches them at runtime; the W3X
        animation only gives their own local motion. For preview/export we
        attach each prop root to the nearest hand bone and keep the prop's
        animated rotation.
        """
        if self.weapon_attachments is not None:
            return
        self.weapon_attachments = {}
        if not self.attach_weapons or not self.hierarchy or not self.rest_world:
            return
        hands = []
        for i, p in enumerate(self.hierarchy):
            name = str(p.get("name", "")).lower()
            if "hand" in name and 0 <= i < len(self.rest_world):
                hands.append(i)
        if not hands:
            return
        weapon_tokens = ("bow", "arrow", "weapon", "props", "prop_", "gun", "pistol", "muzzle",
                         "nozzle")
        for i, p in enumerate(self.hierarchy):
            name = str(p.get("name", "")).lower()
            if not any(tok in name for tok in weapon_tokens):
                continue
            parent = int(p.get("parent", -1))
            if parent not in (-1, 0) or i == 0:
                continue
            if not (0 <= i < len(self.rest_world)):
                continue
            own = np.array(self.rest_world[i], dtype=np.float32)[:3, 3]
            candidates = hands
            if "bow" in name and self.bow_hand in ("left", "right"):
                side = "left" if self.bow_hand == "left" else "right"
                side_hands = []
                for h in hands:
                    hn = str(self.hierarchy[h].get("name", "")).lower()
                    if side in hn or hn.endswith("_" + side[0]) or hn.endswith(side[0]):
                        side_hands.append(h)
                if side_hands:
                    candidates = side_hands
            best_hand = None
            best_dist = float("inf")
            for h in candidates:
                hw = np.array(self.rest_world[h], dtype=np.float32)[:3, 3]
                d = float(np.linalg.norm(own - hw))
                if d < best_dist:
                    best_dist = d
                    best_hand = h
            if best_hand is not None:
                self.weapon_attachments[i] = best_hand

    def _sample_scalar(self, first, vals, frame):
        if not vals:
            return 0.0
        idx = frame - first
        if idx < 0:
            idx = 0
        if idx >= len(vals):
            idx = len(vals) - 1
        return vals[idx]

    def _sample_quat(self, first, vals, frame):
        if not vals:
            return None
        idx = frame - first
        if idx < 0:
            idx = 0
        if idx >= len(vals):
            idx = len(vals) - 1
        x, y, z, w = vals[idx]
        q = Quaternion((w, x, y, z))
        try:
            q.normalize()
        except Exception:
            pass
        return q

    def _compute_deltas(self, animation_path: Path | None, frame: int):
        n = len(self.hierarchy)
        if n == 0:
            return []
        self._ensure_weapon_attachments()
        anim = self._get_animation(animation_path) if animation_path else {}
        world = [Matrix.Identity(4) for _ in range(n)]
        done = [False] * n

        def calc(i):
            if done[i]:
                return world[i]
            p = self.hierarchy[i]
            t = list(p["translation"])
            q = Quaternion((p["rotation"][3], p["rotation"][0], p["rotation"][1], p["rotation"][2]))
            ch = anim.get(i) if anim else None
            if ch:
                for ctype, (first, vals) in ch.get("scalars", {}).items():
                    v = self._sample_scalar(first, vals, frame)
                    if ctype == "XTranslation":
                        if self.translation_mode == "absolute_zero":
                            t = [v, 0.0, 0.0]
                        elif self.translation_mode == "absolute":
                            t[0] = v
                        else:
                            t[0] += v
                    elif ctype == "YTranslation":
                        if self.translation_mode == "absolute_zero":
                            t = [0.0, v, 0.0]
                        elif self.translation_mode == "absolute":
                            t[1] = v
                        else:
                            t[1] += v
                    elif ctype == "ZTranslation":
                        if self.translation_mode == "absolute_zero":
                            t = [0.0, 0.0, v]
                        elif self.translation_mode == "absolute":
                            t[2] = v
                        else:
                            t[2] += v
                if ch.get("quats"):
                    first, vals = ch["quats"]
                    qq = self._sample_quat(first, vals, frame)
                    if qq is not None:
                        if self.rotation_mode == "absolute":
                            q = qq
                        elif self.rotation_mode == "pre":
                            q = qq @ q
                        else:
                            # delta relative to the skeleton's rest local
                            # rotation.
                            q = q @ qq
                        try:
                            q.normalize()
                        except Exception:
                            pass
            local = Matrix.Translation(Vector(t)) @ q.to_matrix().to_4x4()
            attachment_hand = self.weapon_attachments.get(i) if self.attach_weapons else None
            if attachment_hand is not None:
                world[i] = calc(attachment_hand) @ q.to_matrix().to_4x4()
                done[i] = True
                return world[i]
            parent = p["parent"]
            if 0 <= parent < n and parent != i:
                world[i] = calc(parent) @ local
            else:
                world[i] = local
            done[i] = True
            return world[i]

        for i in range(n):
            calc(i)
        deltas = []
        for i in range(n):
            try:
                delta = world[i] @ self.rest_world[i].inverted()
            except Exception:
                delta = Matrix.Identity(4)
            deltas.append(delta)
        return deltas

    def _reset_pose(self):
        for rec in self.objects:
            obj = rec["obj"]
            obj.matrix_basis = Matrix.Identity(4)
            if rec.get("rest_v") is not None:
                mesh = obj.data
                mesh.vertices.foreach_set("co", rec["rest_v"].astype(np.float32).ravel())
                mesh.update()
                if rec.get("normals") is not None:
                    try:
                        mesh.normals_split_custom_set_from_vertices([tuple(float(c) for c in n) for n in rec["normals"]])
                        mesh.shade_smooth()
                    except Exception:
                        pass

    def _apply_pose(self, animation_path: Path | None, frame: int):
        deltas = self._compute_deltas(animation_path, frame) if animation_path else []
        center = np.asarray(self.center, dtype=np.float32)
        for rec in self.objects:
            obj = rec["obj"]
            if rec.get("skinned"):
                bones_table = rec.get("influence_bones")
                weights_table = rec.get("influence_weights")
                rest_v = rec["rest_v"]
                normals = rec["normals"]
                if deltas and bones_table is not None and weights_table is not None and bones_table.shape[0] > 0:
                    out = np.zeros_like(rest_v)
                    out_n = np.zeros_like(normals) if normals is not None else None
                    wsum = np.zeros(len(rest_v), dtype=np.float32)
                    nsum = np.zeros(len(rest_v), dtype=np.float32) if normals is not None else None
                    for s in range(bones_table.shape[0]):
                        bones = bones_table[s]
                        weights = weights_table[s]
                        active = weights > 0
                        if not np.any(active):
                            continue
                        for b in np.unique(bones[active]):
                            idx = active & (bones == b)
                            w = weights[idx, None]
                            if b < 0 or b >= len(deltas):
                                out[idx] += w * rest_v[idx]
                                wsum[idx] += weights[idx]
                                if normals is not None:
                                    out_n[idx] += w * normals[idx]
                                    nsum[idx] += weights[idx]
                                continue
                            m = deltas[int(b)]
                            mnp = np.array(m, dtype=np.float32)
                            r = mnp[:3, :3]
                            t = mnp[:3, 3]
                            out[idx] += w * ((rest_v[idx] + center) @ r.T + t - center)
                            wsum[idx] += weights[idx]
                            if normals is not None:
                                try:
                                    inv_r = np.linalg.inv(r)
                                    nn = normals[idx] @ inv_r
                                except Exception:
                                    nn = normals[idx]
                                out_n[idx] += w * nn
                                nsum[idx] += weights[idx]
                    good_w = wsum > 1e-8
                    out[good_w] /= wsum[good_w, None]
                    out[~good_w] = rest_v[~good_w]
                    if out_n is not None:
                        good_n = nsum > 1e-8
                        out_n[good_n] /= nsum[good_n, None]
                        out_n[~good_n] = normals[~good_n]
                        ln = np.linalg.norm(out_n, axis=1, keepdims=True)
                        ln[ln < 1e-8] = 1.0
                        out_n = out_n / ln
                else:
                    out = rest_v
                    out_n = normals
                mesh = obj.data
                mesh.vertices.foreach_set("co", out.astype(np.float32).ravel())
                mesh.update()
                if out_n is not None:
                    try:
                        mesh.normals_split_custom_set_from_vertices([tuple(float(c) for c in n) for n in out_n])
                        mesh.shade_smooth()
                    except Exception:
                        pass
                obj.matrix_basis = Matrix.Identity(4)
            else:
                obj.matrix_basis = Matrix.Identity(4)
                if deltas:
                    b = int(rec.get("bone_index", 0))
                    if 0 <= b < len(deltas):
                        m = deltas[b]
                        try:
                            correction = Matrix.Translation(m @ self.center - self.center) @ m
                            obj.matrix_basis = correction
                        except Exception:
                            obj.matrix_basis = Matrix.Identity(4)

    # -- materials ---------------------------------------------------------
    def _image(self, path: str, colorspace="sRGB"):
        if not path:
            return None
        p = Path(path)
        if not p.is_file():
            return None
        key = (str(p), colorspace, p.stat().st_mtime_ns)
        if key in self.image_cache:
            return self.image_cache[key]
        try:
            img = bpy.data.images.load(str(p), check_existing=True)
            try:
                img.colorspace_settings.name = colorspace
            except Exception:
                pass
            self.image_cache[key] = img
            return img
        except Exception:
            return None

    def _make_material(self, mesh_id: str, m: dict, toggles: dict):
        sig = (
            mesh_id,
            m.get("diffuse", ""), m.get("normal", ""), m.get("spec", ""), m.get("emissive", ""),
            bool(toggles.get("normalMap", True)), bool(toggles.get("specMap", True)),
            bool(toggles.get("emissive", True)),
        )
        if sig in self.mat_cache:
            return self.mat_cache[sig]
        diff = self._image(m.get("diffuse", ""), "sRGB")
        if diff is None:
            return None
        mat = bpy.data.materials.new("W3X_" + mesh_id)
        mat.use_nodes = True
        mat.use_backface_culling = False
        nodes = mat.node_tree.nodes
        links = mat.node_tree.links
        bsdf = nodes.get("Principled BSDF")
        if bsdf is None:
            bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        tex = nodes.new("ShaderNodeTexImage")
        tex.image = diff
        tex.interpolation = "Linear"
        links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        bsdf.inputs["Roughness"].default_value = 0.6
        bsdf.inputs["Metallic"].default_value = 0.0
        try:
            bsdf.inputs["Specular IOR Level"].default_value = 0.35
        except Exception:
            pass

        if toggles.get("normalMap", True) and m.get("normal"):
            nimg = self._image(m["normal"], "Non-Color")
            if nimg is not None:
                ntex = nodes.new("ShaderNodeTexImage")
                ntex.image = nimg
                nmap = nodes.new("ShaderNodeNormalMap")
                nmap.inputs["Strength"].default_value = 0.8
                links.new(ntex.outputs["Color"], nmap.inputs["Color"])
                links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])

        if toggles.get("specMap", True) and m.get("spec"):
            simg = self._image(m["spec"], "Non-Color")
            if simg is not None:
                stex = nodes.new("ShaderNodeTexImage")
                stex.image = simg
                bw = nodes.new("ShaderNodeRGBToBW")
                links.new(stex.outputs["Color"], bw.inputs["Color"])
                try:
                    links.new(bw.outputs["Val"], bsdf.inputs["Specular IOR Level"])
                except Exception:
                    pass

        if toggles.get("emissive", True) and m.get("emissive"):
            eimg = self._image(m["emissive"], "sRGB")
            if eimg is not None:
                etex = nodes.new("ShaderNodeTexImage")
                etex.image = eimg
                try:
                    links.new(etex.outputs["Color"], bsdf.inputs["Emission Color"])
                    bsdf.inputs["Emission Strength"].default_value = 1.0
                except Exception:
                    pass

        self.mat_cache[sig] = mat
        return mat

    def _apply_materials(self, material_map: dict, toggles: dict):
        for rec in self.objects:
            obj = rec["obj"]
            m = material_map.get(rec["mesh_id"])
            if not m:
                obj.hide_render = True
                continue
            mat = self._make_material(rec["mesh_id"], m, toggles)
            if mat is None:
                obj.hide_render = True
                continue
            obj.hide_render = False
            if not obj.data.materials:
                obj.data.materials.append(mat)
            else:
                obj.data.materials[0] = mat

    # -- render ------------------------------------------------------------
    @staticmethod
    def _ground_offset(right, up, offset_x: float, offset_y: float, world_per_px: float):
        """Translate only on the Z=0 ground plane.

        The old implementation moved along the camera's right/up vectors, so
        offsetY also lifted the model off the shadow plane.  Solve for the
        world-XY translation that produces the requested screen-space X/Y
        shift at the camera target while keeping Z at exactly zero.
        """
        tx = float(offset_x) * world_per_px
        ty = -float(offset_y) * world_per_px
        a, b = right.x, right.y
        c, d = up.x, up.y
        det = a * d - b * c
        if abs(det) < 1e-8:
            return Vector((0.0, 0.0, 0.0))
        return Vector(((tx * d - b * ty) / det, (a * ty - tx * c) / det, 0.0))

    def _apply_top_camera(self, canvas: dict, radius: float, right, up,
                          normal_world_per_px: float, normal_world_width: float):
        """Orthographic world-XY view for positioning the model.

        The image is centred on the world origin.  The model is shown at the
        same ground-plane position that the normal preview uses for the current
        pixel offsets, so dragging it in this view maps back to those offsets.
        """
        w = max(1, int(canvas.get("width", 512)))
        h = max(1, int(canvas.get("height", 512)))
        ground = self._ground_offset(
            right, up,
            float(canvas.get("offset_x", 0.0)),
            float(canvas.get("offset_y", 0.0)),
            normal_world_per_px,
        )
        ground.z = float(canvas.get("offset_z", 0.0) or 0.0)
        self.offset_root.location = ground

        try:
            top_span = float(canvas.get("top_span") or 0.0)
        except Exception:
            top_span = 0.0
        if top_span <= 0:
            center = self.center
            radius = max(float(radius), 0.001)
            half_w = max(radius * 1.2, abs(ground.x + center.x) + radius * 1.2)
            half_h = max(radius * 1.2, abs(ground.y + center.y) + radius * 1.2)
            top_span = max(radius * 4.4, 2.0 * half_w, 2.0 * half_h * float(w) / float(h))
        top_world_per_px = top_span / float(w)

        cam = self.camera
        cam.data.type = "ORTHO"
        try:
            cam.data.sensor_fit = "HORIZONTAL"
        except Exception:
            pass
        cam.data.ortho_scale = top_span
        top_z = max(float(self.center.z), ground.z) + float(radius) * 3.0 + 10.0
        cam.location = (0.0, 0.0, top_z)
        # Keep the top view's horizontal axes aligned with the normal preview
        # so dragging up/right here feels the same as in the rendered view.
        cam.rotation_euler = (0.0, 0.0, math.pi)
        cam.data.clip_start = 0.01
        cam.data.clip_end = max(1000.0, abs(top_z) + float(radius) * 8.0)

        scale = top_world_per_px / max(float(normal_world_per_px), 1e-9)
        self.top_view_meta = {
            "world_per_pixel": top_world_per_px,
            "span": top_span,
            "width": w,
            "height": h,
            "origin": [w / 2.0, h / 2.0],
            # Top-view screen delta [dx, dy] -> stored canvas-offset delta.
            "offset_per_pixel": [
                [-scale * right.x, scale * right.y],
                [scale * up.x, -scale * up.y],
            ],
            "normal_world_per_pixel": normal_world_per_px,
            "normal_world_width": normal_world_width,
        }

    def _apply_side_camera(self, canvas: dict, radius: float, right, up,
                           normal_world_per_px: float, normal_world_width: float):
        """Orthographic side view used to set the model's vertical offset.

        The camera looks along -X from +X, with +Z up.  The target stays at the
        world origin, so screen row h/2 is ground z=0.  The returned metadata
        tells the UI both the world-per-pixel scale and the ground row.
        """
        w = max(1, int(canvas.get("width", 512)))
        h = max(1, int(canvas.get("height", 512)))
        ground = self._ground_offset(
            right, up,
            float(canvas.get("offset_x", 0.0)),
            float(canvas.get("offset_y", 0.0)),
            normal_world_per_px,
        )
        ground.z = float(canvas.get("offset_z", 0.0) or 0.0)
        self.offset_root.location = ground
        center = self.center
        radius = max(float(radius), 0.001)
        half_y = max(radius * 1.2, abs(ground.y + center.y) + radius * 1.2)
        half_z = max(radius * 1.2, abs(ground.z + center.z) + radius * 1.2)
        side_span = max(2.0 * half_y, 2.0 * half_z * float(w) / float(h)) * 1.08
        world_per_px = side_span / float(w)

        cam = self.camera
        cam.data.type = "ORTHO"
        try:
            cam.data.sensor_fit = "HORIZONTAL"
        except Exception:
            pass
        cam.data.ortho_scale = side_span
        side_dir = Vector((1.0, 0.0, 0.0))
        cam_dist = max(radius * 4.0 + 10.0, abs(ground.x) + radius * 4.0 + 10.0)
        cam.location = side_dir * cam_dist
        q = (Vector((0.0, 0.0, 0.0)) - cam.location).to_track_quat("-Z", "Y")
        cam.rotation_euler = q.to_euler()
        cam.data.clip_start = 0.01
        cam.data.clip_end = cam_dist + radius * 8.0 + 1000.0
        self.side_view_meta = {
            "world_per_pixel": world_per_px,
            "span": side_span,
            "width": w,
            "height": h,
            "ground_y": h / 2.0,
            "ground_z": 0.0,
            "offset_z": ground.z,
        }

    def _set_camera(self, canvas: dict, radius: float):
        scene = self.scene
        w = int(canvas.get("width", 512))
        h = int(canvas.get("height", 512))
        view = str(canvas.get("view") or "").lower()
        top_view = view == "top"
        side_view = view == "side"
        offset_z = float(canvas.get("offset_z", 0.0) or 0.0)
        model_scale = max(0.05, float(canvas.get("model_scale", 1.0)))
        cam = self.camera
        cfg = self.camera_cfg or {}
        if cfg.get("fov") and cfg.get("direction"):
            # RA2Scripts base camera: use the same direction/elevation as the
            # target camera, but render orthographically like the game and the
            # H/VEH reference frames.  FOV/distance from the config are only
            # used to derive an equivalent orthographic framing width.
            fov = math.radians(float(cfg.get("fov", 100.389)))
            direction = Vector(cfg.get("direction", [0.0, 0.8660254, 0.5000016])).normalized()
            # RA2's camera is orthographic (the game is an isometric
            # orthographic projection).  VXL/VOX keep the fixed scene-width
            # framing (1.00x = original size).  M3 assets have arbitrary
            # source unit scales, so restore the old fit-to-model framing for
            # M3 only; model_scale remains a zoom multiplier around that fit.
            if self.source_kind == "m3":
                margin = float(canvas.get("margin", 1.12))
                tan_h = math.tan(fov * 0.5)
                tan_v = tan_h * max(1, h) / max(1, w)
                limiting_half = min(fov * 0.5, math.atan(tan_v))
                dist = max(radius, 0.001) * margin / (
                    model_scale * max(math.sin(limiting_half), 1e-4)
                )
                ortho_scale = 2.0 * dist * math.tan(fov / 2.0)
            else:
                # Keep the scene's fixed reference framing: 1.00x is the raw
                # model scale, not an auto-fit to the model's bounding sphere.
                dist = max(1e-4, float(cfg.get("distance", 158.272)))
                ortho_scale = 2.0 * dist * math.tan(fov / 2.0) / model_scale
            cam.data.type = "ORTHO"
            try:
                cam.data.sensor_fit = "HORIZONTAL"
            except Exception:
                pass
            cam.data.ortho_scale = ortho_scale
            target = Vector((0.0, 0.0, 0.0))
            # This is the fixed reference camera frame used to interpret the
            # stored ground offsets.  The normal view can orbit around the
            # model for directions; the offsets stay in this fixed ground plane.
            q = (target - direction * dist).to_track_quat("-Z", "Y")
            right = q @ Vector((1, 0, 0))
            up = q @ Vector((0, 1, 0))
            world_per_px = ortho_scale / max(1, w)
            if top_view:
                self._apply_top_camera(
                    canvas, radius, right, up, world_per_px,
                    ortho_scale,
                )
                return
            if side_view:
                self._apply_side_camera(
                    canvas, radius, right, up, world_per_px,
                    ortho_scale,
                )
                return
            ground = self._ground_offset(
                right, up,
                float(canvas.get("offset_x", 0.0)),
                float(canvas.get("offset_y", 0.0)),
                world_per_px,
            )
            ground.z = offset_z
            self.offset_root.location = ground
            # Orbit the camera (and, in render(), the light rig) around the
            # stationary model for RA2-style direction changes.
            view_dir = Matrix.Rotation(getattr(self, "rig_orbit", 0.0), 3, "Z") @ direction
            cam_dist = max(dist, radius * 4.0 + abs(ground.dot(view_dir)) + 10.0)
            cam.location = view_dir * cam_dist
            q_view = (target - cam.location).to_track_quat("-Z", "Y")
            cam.rotation_euler = q_view.to_euler()
            cam.data.clip_start = 0.01
            cam.data.clip_end = cam_dist + abs(ground.dot(view_dir)) + radius * 8.0 + 1000.0
            return

        # Legacy orthographic fallback for projects without a base scene.
        margin = float(canvas.get("margin", 1.12))
        elev = math.radians(self.elevation)
        base_span = 2.0 * radius * margin / model_scale
        ortho_scale = base_span * max(1.0, w / max(1, h))
        cam.data.type = "ORTHO"
        try:
            cam.data.sensor_fit = "HORIZONTAL"
        except Exception:
            pass
        cam.data.ortho_scale = ortho_scale
        dist = max(radius * 8.0, 20.0)
        # camera looks from south (-Y) to north (+Y), elevated.
        base_loc = Vector((0.0, -dist * math.cos(elev), dist * math.sin(elev)))
        target = Vector((0.0, 0.0, 0.0))
        q = (target - base_loc).to_track_quat("-Z", "Y")
        # camera space right/up vectors in world space
        cam_q = q
        right = cam_q @ Vector((1, 0, 0))
        up = cam_q @ Vector((0, 1, 0))
        # offsets are in final output pixels; +X right, +Y down
        world_per_px = ortho_scale / max(1, w)
        if top_view:
            self._apply_top_camera(canvas, radius, right, up, world_per_px, ortho_scale)
            return
        if side_view:
            self._apply_side_camera(canvas, radius, right, up, world_per_px, ortho_scale)
            return
        ground = self._ground_offset(
            right, up,
            float(canvas.get("offset_x", 0.0)),
            float(canvas.get("offset_y", 0.0)),
            world_per_px,
        )
        ground.z = offset_z
        self.offset_root.location = ground
        view_dir = Matrix.Rotation(getattr(self, "rig_orbit", 0.0), 3, "Z") @ base_loc.normalized()
        cam_dist = max(dist, radius * 4.0 + abs(ground.dot(view_dir)) + 10.0)
        cam.location = view_dir * cam_dist
        q_view = (target - cam.location).to_track_quat("-Z", "Y")
        cam.rotation_euler = q_view.to_euler()
        cam.data.clip_start = 0.01
        cam.data.clip_end = cam_dist + abs(ground.dot(view_dir)) + radius * 8.0 + 1000.0

    def _configure_engine(self, kind: str, ss: int, width: int, height: int, draft: bool = False):
        scene = self.scene
        render_w = int(width)
        render_h = int(height)
        if draft:
            # Quick preview: half resolution for both body and shadow, scaled
            # back to canvas size by the backend. Framing/offset math still
            # uses the final canvas so nothing jumps.
            render_w = max(1, int(round(render_w * 0.5)))
            render_h = max(1, int(round(render_h * 0.5)))
        scene.render.resolution_x = render_w * int(ss)
        scene.render.resolution_y = render_h * int(ss)
        scene.render.resolution_percentage = 100
        scene.render.engine = "BLENDER_EEVEE"
        try:
            # Hard binary game-style shadows: one sample is enough because the
            # backend thresholds the coverage mask.  No soft shadow maps.
            scene.eevee.taa_render_samples = 1 if (draft or kind == "shadow") else 16
        except Exception:
            pass
        self.last_engine = kind

    def render(self, payload: dict):
        if not self.loaded:
            raise RuntimeError("worker not loaded")
        scene = self.scene
        self.top_view_meta = None
        self.side_view_meta = None
        kind = payload.get("kind", "body")
        canvas = payload.get("canvas") or {}
        width = int(canvas.get("width", 512))
        height = int(canvas.get("height", 512))
        ss = int(payload.get("supersample", 2))
        draft = bool(payload.get("draft", False))
        toggles = payload.get("materials") or {}
        mat_map = payload.get("material_textures") or {}
        direction = payload.get("direction") or {}
        didx = int(direction.get("index", 0))
        dcount = max(1, int(direction.get("count", 8)))
        yaw = float(direction.get("yaw_offset", 0.0))
        model_rotation = payload.get("model_rotation") or [0.0, 0.0, 0.0]
        animation = payload.get("animation")
        out = Path(payload["output"])
        out.parent.mkdir(parents=True, exist_ok=True)

        # material visibility + material creation
        if self.source_kind == "vxl":
            self._set_vxl_palette(payload.get("vxl_palette") or [])
            self._apply_vxl_frame(int(animation.get("frame", 0)) if animation else 0)
            self._set_vxl_part(str(payload.get("vxl_part") or "body"))
        elif self.source_kind == "m3":
            self.m3_house_masks = payload.get("glb_house_masks") or {}
            self._apply_glb_texture_overrides(payload.get("glb_texture_overrides") or {})
            self._apply_m3_house_color(payload)
            if animation and animation.get("action"):
                self._apply_m3_action(str(animation["action"]), int(animation.get("frame", 0)))
            else:
                self._reset_m3_pose()
            self._set_m3_part(str(payload.get("vxl_part") or "body"))
        else:
            self._apply_materials(mat_map, toggles)
            if animation:
                self._apply_pose(Path(animation["file"]), int(animation.get("frame", 0)))
            else:
                self._apply_pose(None, 0)

        # RA2Scripts keeps the unit itself at the origin and rotates the
        # camera/light rig (the center dummy) around it.  Do the same here so
        # changing direction never translates the feet or the model.
        top_view = str(canvas.get("view") or "").lower() == "top"
        model_yaw = math.radians(yaw - didx * 360.0 / dcount)
        self.rig_orbit = 0.0 if top_view else -model_yaw
        direction_model_yaw = 0.0
        model_angles = [
            math.radians(float(value)) for value in (list(model_rotation) + [0.0, 0.0, 0.0])[:3]
        ]
        self.rot_root.rotation_euler = (
            model_angles[0],
            model_angles[1],
            model_angles[2] + direction_model_yaw,
        )
        # Geometry is built centred on its bounding-box centre for animation;
        # put the whole unit back at the W3X/RA2Scripts origin so the feet
        # stay planted while the camera/light rig orbits around them.
        self.rot_root.location = self.center
        self._orbit_lights(self.rig_orbit)

        self._set_camera(canvas, self.radius)
        self._configure_engine(kind, ss, width, height, draft=draft)
        scene = self.scene

        shadow_obj = None
        shadow_mesh = None
        shadow_saved = None
        floor_obj = None
        floor_mesh = None
        floor_mat = None
        normal_pass = bool(payload.get("normal_pass", False))
        albedo_pass = bool(payload.get("albedo_pass", False))
        house_mask_pass = bool(payload.get("house_mask_pass", False))
        normal_mat = None
        normal_saved_materials = []
        normal_saved_view = None
        albedo_mat = None
        albedo_saved_materials = []
        albedo_saved_view = None
        mask_saved = None
        if kind == "shadow":
            ground_z = self.min_z
            bpy.context.view_layer.update()
            shadow_obj, shadow_mesh = self._make_shadow_projection(ground_z)
            shadow_saved = {
                "objects": [(rec["obj"], rec["obj"].hide_render) for rec in self.objects],
                "lights": [(light, light.hide_render) for light in self.lights],
            }
            for obj, _ in shadow_saved["objects"]:
                obj.hide_render = True
            for light, _ in shadow_saved["lights"]:
                light.hide_render = True
        else:
            for rec in self.objects:
                obj = rec["obj"]
                try:
                    obj.visible_camera = True
                except Exception:
                    pass
            for i, light in enumerate(self.lights):
                body_ok = self.light_body_flags[i] if i < len(self.light_body_flags) else True
                light.hide_render = not body_ok
                if i < len(self.light_original_angles):
                    light.data.angle = self.light_original_angles[i]
            # The game floor is an occluder for anything below z=0.  A holdout
            # plane hides those fragments without contributing a visible floor.
            # Aircraft keep their full geometry even when it dips below z=0.
            if self.asset_type != "air":
                floor_obj, floor_mesh, floor_mat = self._make_floor_occluder(0.0)

        if house_mask_pass:
            mask_saved = self._apply_house_mask_materials(payload)
        if normal_pass and kind != "shadow":
            normal_mat = self._make_normal_material()
            for rec in self.objects:
                obj = rec["obj"]
                normal_saved_materials.append((obj, list(obj.data.materials)))
                obj.data.materials.clear()
                obj.data.materials.append(normal_mat)
            normal_saved_view = scene.view_settings.view_transform
            try:
                scene.view_settings.view_transform = "Raw"
            except Exception:
                pass
        elif albedo_pass and kind != "shadow":
            albedo_mat = self._make_albedo_material()
            for rec in self.objects:
                obj = rec["obj"]
                albedo_saved_materials.append((obj, list(obj.data.materials)))
                obj.data.materials.clear()
                obj.data.materials.append(albedo_mat)
            albedo_saved_view = scene.view_settings.view_transform
            try:
                scene.view_settings.view_transform = "Standard"
            except Exception:
                pass

        scene.render.filepath = str(out)
        t0 = time.time()
        try:
            bpy.ops.render.render(write_still=True)
        finally:
            if normal_saved_materials:
                for obj, materials in normal_saved_materials:
                    obj.data.materials.clear()
                    for material in materials:
                        obj.data.materials.append(material)
            if normal_saved_view is not None:
                try:
                    scene.view_settings.view_transform = normal_saved_view
                except Exception:
                    pass
            if normal_mat is not None:
                bpy.data.materials.remove(normal_mat)
            if albedo_saved_materials:
                for obj, materials in albedo_saved_materials:
                    obj.data.materials.clear()
                    for material in materials:
                        obj.data.materials.append(material)
            if albedo_saved_view is not None:
                try:
                    scene.view_settings.view_transform = albedo_saved_view
                except Exception:
                    pass
            if albedo_mat is not None:
                bpy.data.materials.remove(albedo_mat)
            if mask_saved is not None:
                for obj, materials in mask_saved:
                    obj.data.materials.clear()
                    for material in materials:
                        obj.data.materials.append(material)
            if shadow_saved is not None:
                for obj, hidden in shadow_saved["objects"]:
                    obj.hide_render = hidden
                for light, hidden in shadow_saved["lights"]:
                    light.hide_render = hidden
                if shadow_obj is not None:
                    bpy.data.objects.remove(shadow_obj, do_unlink=True)
                if shadow_mesh is not None:
                    bpy.data.meshes.remove(shadow_mesh)
            if floor_obj is not None:
                bpy.data.objects.remove(floor_obj, do_unlink=True)
            if floor_mesh is not None:
                bpy.data.meshes.remove(floor_mesh)
            if floor_mat is not None:
                bpy.data.materials.remove(floor_mat)
        result = {"output": str(out), "kind": kind,
                  "pixels": [scene.render.resolution_x, scene.render.resolution_y],
                  "elapsed_sec": time.time() - t0}
        if self.top_view_meta is not None:
            result["top_view"] = self.top_view_meta
        if self.side_view_meta is not None:
            result["side_view"] = self.side_view_meta
        return result

    def cmd_render(self, payload):
        return self.render(payload)

    def cmd_export_glb(self, payload):
        """Export loaded meshes/materials for the browser WebGL preview."""
        out = Path(payload["output"])
        out.parent.mkdir(parents=True, exist_ok=True)
        if payload.get("material_textures"):
            self._apply_materials(payload.get("material_textures") or {}, payload.get("materials") or {})
        animations = payload.get("animations") or []
        armature = None
        if animations and self.source_kind in ("w3x", ""):
            self._apply_pose(None, 0)
            armature = self._prepare_w3x_armature()
            if armature is not None:
                self._bind_w3x_armature(armature)
                self._bake_w3x_animations(armature, animations)
        bpy.ops.object.select_all(action="DESELECT")
        selected = []
        for rec in self.objects:
            obj = rec["obj"]
            try:
                obj.hide_set(False)
                obj.select_set(True)
                selected.append(obj)
            except Exception:
                pass
        if armature is not None:
            try:
                armature.select_set(True)
                selected.append(armature)
            except Exception:
                pass
        if selected:
            bpy.context.view_layer.objects.active = selected[0]
        gltf_flipped_layers = []
        try:
            # Blender offline UVs keep the raw W3D/W3X V direction.  The glTF
            # exporter applies its own Y-flip convention, so temporarily flip
            # V only for the export and always restore the resident worker's
            # mesh afterwards.
            if self.source_kind in ("w3x", ""):
                for rec in self.objects:
                    obj = rec["obj"]
                    for layer in obj.data.uv_layers:
                        vals = [tuple(float(x) for x in d.uv) for d in layer.data]
                        gltf_flipped_layers.append((layer, vals))
                        for d, (u, v) in zip(layer.data, vals):
                            d.uv = (u, 1.0 - v)
                        obj.data.update()
            bpy.ops.export_scene.gltf(
                filepath=str(out),
                export_format="GLB",
                use_selection=True,
                export_animations=bool(animations),
                export_animation_mode="NLA_TRACKS" if animations else "ACTIVE_ACTIONS",
            )
        finally:
            for layer, vals in reversed(gltf_flipped_layers):
                for d, (u, v) in zip(layer.data, vals):
                    d.uv = (u, v)
                try:
                    layer.id_data.update()
                except Exception:
                    pass
        return {"path": str(out)}

    def _prepare_w3x_armature(self):
        """Create an armature matching the W3X hierarchy/rest matrices."""
        if not self.hierarchy:
            return None
        center = Vector(tuple(float(v) for v in self.center))
        arm_data = bpy.data.armatures.new("W3X_PreviewRig")
        arm = bpy.data.objects.new("W3X_PreviewRig", arm_data)
        self.scene.collection.objects.link(arm)
        arm.parent = self.rot_root
        arm.location = (0.0, 0.0, 0.0)
        bpy.context.view_layer.objects.active = arm
        bpy.ops.object.mode_set(mode="EDIT")
        names = []
        for i, entry in enumerate(self.hierarchy):
            eb = arm_data.edit_bones.new("bone_%d_%s" % (i, entry.get("name", "")))
            eb.head = (0.0, 0.0, 0.0)
            eb.tail = (0.0, 0.1, 0.0)
            local = Matrix.Translation(-center) @ self.rest_world[i]
            eb.matrix = local
            names.append(eb.name)
        for i, entry in enumerate(self.hierarchy):
            parent = int(entry.get("parent", -1) or -1)
            if 0 <= parent < len(names) and parent != i:
                arm_data.edit_bones[names[i]].parent = arm_data.edit_bones[names[parent]]
                arm_data.edit_bones[names[i]].use_connect = False
        bpy.ops.object.mode_set(mode="OBJECT")
        return arm

    def _bind_w3x_armature(self, arm):
        """Attach W3X meshes to the armature using their bone weights."""
        for rec in self.objects:
            obj = rec["obj"]
            obj.hide_set(False)
            obj.hide_render = False
            groups = {}
            def group_for(index):
                if index not in groups:
                    groups[index] = obj.vertex_groups.new(name="bone_%d_%s" % (
                        index, self.hierarchy[index].get("name", "") if 0 <= index < len(self.hierarchy) else ""
                    ))
                return groups[index]
            if rec.get("skinned"):
                bones = rec.get("influence_bones")
                weights = rec.get("influence_weights")
                if bones is not None and weights is not None:
                    for s in range(bones.shape[0]):
                        for vi in range(bones.shape[1]):
                            w = float(weights[s, vi])
                            if w <= 0:
                                continue
                            bi = int(bones[s, vi])
                            if 0 <= bi < len(self.hierarchy):
                                group_for(bi).add([vi], w, "ADD")
            else:
                bi = int(rec.get("bone_index", 0) or 0)
                if 0 <= bi < len(self.hierarchy):
                    group_for(bi).add(list(range(len(obj.data.vertices))), 1.0, "REPLACE")
            if obj.vertex_groups:
                mod = obj.modifiers.new("W3XPreviewArmature", "ARMATURE")
                mod.object = arm

    def _bake_w3x_animations(self, arm, animations):
        """Bake W3X animation clips into armature actions for glTF export."""
        center = Vector(tuple(float(v) for v in self.center))
        arm.animation_data_create()
        pose_bones = list(arm.pose.bones)
        for anim in animations:
            name = str(anim.get("name") or "")
            file_name = str(anim.get("file") or "")
            if not name or not file_name:
                continue
            path = Path(file_name)
            if not path.is_absolute():
                path = self.container_file.parent / path
            if not path.is_file():
                continue
            action = bpy.data.actions.new(name=name)
            arm.animation_data.action = action
            start = int(anim.get("start", 0) or 0)
            end = int(anim.get("end", start) or start)
            for frame in range(start, end + 1):
                deltas = self._compute_deltas(path, frame)
                for i, pb in enumerate(pose_bones):
                    if i >= len(deltas) or i >= len(self.rest_world):
                        continue
                    desired = Matrix.Translation(-center) @ (deltas[i] @ self.rest_world[i])
                    pb.matrix = desired
                bpy.context.view_layer.update()
                for pb in pose_bones:
                    pb.rotation_mode = "QUATERNION"
                    pb.keyframe_insert(data_path="location", frame=frame)
                    pb.keyframe_insert(data_path="rotation_quaternion", frame=frame)
                    pb.keyframe_insert(data_path="scale", frame=frame)
            try:
                arm.animation_data.action = None
                track = arm.animation_data.nla_tracks.new()
                track.name = name
                strip = track.strips.new(name, start, action)
                strip.action_frame_start = start
                strip.action_frame_end = end
            except Exception:
                pass


# ---------------------------------------------------------------------------
# IPC loop
# ---------------------------------------------------------------------------

WORKER = RenderWorker()


def response(req_id, ok, result=None, error=None):
    obj = {"id": req_id, "ok": ok}
    if result is not None:
        obj["result"] = result
    if error is not None:
        obj["error"] = error
    print(MARK + json.dumps(obj, ensure_ascii=False), flush=True)


def handle(command):
    req_id = command.get("id")
    cmd = command.get("cmd")
    payload = command.get("payload") or {}
    try:
        if cmd == "load":
            result = WORKER.cmd_load(payload)
        elif cmd == "render":
            result = WORKER.cmd_render(payload)
        elif cmd == "render_pair":
            body = WORKER.cmd_render(payload.get("body") or {})
            shadow = WORKER.cmd_render(payload.get("shadow") or {})
            result = {"body": body, "shadow": shadow}
        elif cmd == "export_glb":
            result = WORKER.cmd_export_glb(payload)
        elif cmd == "ping":
            result = {"pong": True}
        elif cmd == "shutdown":
            response(req_id, True, {"bye": True})
            raise SystemExit(0)
        else:
            raise ValueError("unknown command: " + str(cmd))
        response(req_id, True, result)
    except SystemExit:
        raise
    except Exception:
        response(req_id, False, error=traceback.format_exc())


def main():
    print(MARK + json.dumps({"event": "ready"}), flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            command = json.loads(line)
        except json.JSONDecodeError:
            continue
        handle(command)
    # stdin closed: exit
    sys.exit(0)


if __name__ == "__main__":
    main()
