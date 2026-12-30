import * as THREE from "three";
import { GLTFLoader } from "./vendor/addons/loaders/GLTFLoader.js";

const canvas = document.getElementById("live3DCanvas");
const renderer = canvas ? new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true }) : null;
if (renderer) {
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setClearColor(0x000000, 0);
}

const scene = new THREE.Scene();
const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.01, 10000);
const ambient = new THREE.HemisphereLight(0xffffff, 0x30343a, 2.2);
scene.add(ambient);
const key = new THREE.DirectionalLight(0xffffff, 2.4);
key.position.set(4, 6, 5);
scene.add(key);
const fill = new THREE.DirectionalLight(0xbfd2ff, 1.0);
fill.position.set(-5, 2, -4);
scene.add(fill);

const loader = new GLTFLoader();
const textureLoader = new THREE.TextureLoader();
let model = null;
let modelGroup = null;
let materialByName = new Map();
let meshByName = new Map();
let mixer = null;
let actions = new Map();
let activeAction = null;
let activeActionName = "";
let lastFrameTime = performance.now();
let currentId = "";
let currentProject = null;
let userYaw = 0;
let userPitch = 0;
let distanceScale = 1;
let drag = null;
let textureToken = 0;
const modelRadius = { value: 1 };
const modelCenter = new THREE.Vector3();
const meshKey = value => String(value || "").replace(/[^A-Za-z0-9]/g, "");

function currentSceneSettings(project, state) {
  const scenes = state?.settings?.baseScenes || [];
  return scenes.find(s => s.id === (project?.baseScene || "")) || null;
}

function updateOrthoFrustum(project, state) {
  const cfg = currentSceneSettings(project, state)?.camera || {};
  const fov = Number(cfg.fov) || 100.389;
  const distance = Number(cfg.distance) || 158.272;
  const modelScale = Math.max(0.05, Number(project?.canvas?.modelScale) || 1);
  // M3/GLB source units have arbitrary scales; match the Blender M3
  // fit-to-model framing while keeping the selected base scene direction.
  // W3X uses the fixed reference framing from the base scene, matching the
  // offline W3X camera.
  const isM3 = project?.sourceKind === "m3" || !!project?.glbFile;
  const height = isM3
    ? 2 * Math.max(0.001, modelRadius.value) * 1.12 / modelScale
    : 2 * distance * Math.tan(fov * Math.PI / 360) / modelScale;
  const aspect = camera.aspect || 1;
  camera.left = -height * aspect / 2;
  camera.right = height * aspect / 2;
  camera.top = height / 2;
  camera.bottom = -height / 2;
  camera.near = 0.01;
  camera.far = Math.max(10000, distance * 10);
  camera.updateProjectionMatrix();
}

function liveState() {
  return window.SHP_STATE || null;
}
function resize() {
  if (!renderer || !canvas) return;
  const w = Math.max(1, canvas.clientWidth);
  const h = Math.max(1, canvas.clientHeight);
  const ratio = renderer.getPixelRatio();
  const pw = Math.round(w * ratio), ph = Math.round(h * ratio);
  if (canvas.width !== pw || canvas.height !== ph) {
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }
}
function disposeModel() {
  if (!modelGroup) return;
  scene.remove(modelGroup);
  modelGroup.traverse(obj => {
    if (obj.geometry) obj.geometry.dispose();
    if (obj.material) {
      const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
      for (const mat of mats) {
        for (const value of Object.values(mat)) {
          if (value && value.isTexture) value.dispose();
        }
        mat.dispose();
      }
    }
  });
  modelGroup = null;
  model = null;
  materialByName = new Map();
  meshByName = new Map();
  if (mixer) mixer.stopAllAction();
  mixer = null;
  actions = new Map();
  activeAction = null;
  activeActionName = "";
}
async function load(project) {
  const kind = project?.sourceKind || "w3x";
  if (!project || !project.id ||
      !(project.glbFile || kind === "w3x" || kind === "vxl") || !renderer) return false;
  if (currentId === project.id && modelGroup) {
    currentProject = project;
    await refreshTextures();
    return true;
  }
  currentId = project.id;
  currentProject = project;
  userYaw = 0;
  userPitch = 0;
  distanceScale = 1;
  disposeModel();
  const query = `?v=${Date.now()}`;
  const gltf = await loader.loadAsync(`/api/projects/${encodeURIComponent(project.id)}/model.glb${query}`);
  model = gltf.scene;
  modelGroup = new THREE.Group();
  const box = new THREE.Box3().setFromObject(model);
  const center = box.getCenter(new THREE.Vector3());
  const size = box.getSize(new THREE.Vector3());
  model.position.sub(center);
  modelGroup.add(model);
  scene.add(modelGroup);
  modelCenter.set(0, 0, 0);
  const sphere = box.getBoundingSphere(new THREE.Sphere());
  modelRadius.value = Math.max(sphere.radius, 1);
  materialByName = new Map();
  meshByName = new Map();
  if (mixer) mixer.stopAllAction();
  mixer = null;
  actions = new Map();
  activeAction = null;
  activeActionName = "";
  model.traverse(obj => {
    if (!obj.isMesh) return;
    if (obj.name) meshByName.set(meshKey(obj.name), obj);
    const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
    for (const mat of mats) {
      if (mat && mat.name) materialByName.set(mat.name, mat);
      if (mat) {
        // Embedded M3 emissive/normal maps are often DDS, which WebGL cannot
        // decode.  Leaving a white emissive factor would blow the whole model
        // out to a white silhouette in the live viewport.
        if (mat.emissive) mat.emissive.setRGB(0, 0, 0);
        mat.emissiveMap = null;
        mat.needsUpdate = true;
      }
    }
  });
  if (gltf.animations && gltf.animations.length) {
    mixer = new THREE.AnimationMixer(model);
    actions = new Map(gltf.animations.map(clip => [clip.name, mixer.clipAction(clip)]));
  }
  await refreshTextures();
  window.dispatchEvent(new CustomEvent("live3d-loaded"));
  return true;
}
async function refreshTextures() {
  const state = liveState();
  const project = state?.project || currentProject;
  if (!project || !modelGroup || !project.id) return;
  const token = ++textureToken;
  let data;
  try {
    data = await fetch(`/api/projects/${encodeURIComponent(project.id)}/textures`).then(r => {
      if (!r.ok) throw new Error("texture list failed");
      return r.json();
    });
  } catch (e) {
    return;
  }
  const stateName = project.assetType === "building"
    ? (state?.buildingState || "normal")
    : "normal";
  for (const tex of data.textures || []) {
    const names = [];
    if (tex.glb_material) names.push(tex.glb_material);
    else {
      names.push(tex.key);
      for (const meshId of tex.mesh_ids || []) names.push("W3X_" + meshId);
    }
    try {
      const url = `/api/projects/${encodeURIComponent(project.id)}/textures/${encodeURIComponent(tex.key)}/composite/${encodeURIComponent(stateName)}?v=${Date.now()}`;
      const image = await textureLoader.loadAsync(url);
      if (token !== textureToken) return;
      image.colorSpace = THREE.SRGBColorSpace;
      // GLTFLoader textures use flipY=false.  TextureLoader defaults to
      // flipY=true, so replacing an embedded glTF map without matching this
      // convention vertically mirrors the atlas as soon as this async refresh
      // completes.  Keep the original sampler state too.
      image.flipY = false;
      for (const materialName of names) {
        const mat = materialByName.get(materialName);
        if (!mat) continue;
        if (mat.map) {
          image.wrapS = mat.map.wrapS;
          image.wrapT = mat.map.wrapT;
          image.minFilter = mat.map.minFilter;
          image.magFilter = mat.map.magFilter;
        }
        if (mat.map) mat.map.dispose();
        mat.map = image;
        mat.needsUpdate = true;
      }
      image.needsUpdate = true;
      // W3X meshes exported from Blender can lose their material slots.  Bind
      // the composite diffuse by mesh id as a fallback so the live preview is
      // textured even without GLB materials.
      for (const meshId of tex.mesh_ids || []) {
        const object = meshByName.get(meshKey(meshId));
        if (!object) continue;
        let mat = object.material && !Array.isArray(object.material) ? object.material : null;
        if (!mat) {
          mat = new THREE.MeshStandardMaterial({ roughness: 0.85, metalness: 0.0 });
          object.material = mat;
        }
        if (mat.map) mat.map.dispose();
        image.flipY = false;
        mat.map = image;
        mat.needsUpdate = true;
        if (mat.name) materialByName.set(mat.name, mat);
      }
    } catch (e) {
      // Material without a readable diffuse stays as the GLB default.
    }
  }
}
function render() {
  if (!renderer) return;
  resize();
  const state = liveState();
  const project = state?.project || currentProject;
  if (modelGroup && project) {
    const deg = Math.PI / 180;
    const cfg = currentSceneSettings(project, state)?.camera || {};
    const baseDirection = new THREE.Vector3(
      Number(cfg.direction?.[0] ?? 0),
      Number(cfg.direction?.[1] ?? 0.8660254),
      Number(cfg.direction?.[2] ?? 0.5000016),
    ).normalize();
    const distance = Number(cfg.distance) || 158.272;
    modelGroup.rotation.order = "XYZ";
    modelGroup.rotation.set(
      (Number(project.modelRotationX) || 0) * deg,
      (Number(project.modelRotationY) || 0) * deg,
      (Number(project.modelRotationZ) || 0) * deg,
    );
    const directionCount = project.assetType === "building"
      ? 8
      : Math.max(1, Number(project.directions) || 8);
    const directionYaw = -((Number(state?.directionIndex) || 0) * Math.PI * 2) / directionCount;
    const sceneYaw = (Number(project.sceneRotation) || 0) * deg;
    const baseAzimuth = Math.atan2(baseDirection.x, baseDirection.z);
    const basePolar = Math.acos(Math.max(-1, Math.min(1, baseDirection.y)));
    const azimuth = baseAzimuth + userYaw - directionYaw - sceneYaw;
    const polar = Math.max(0.08, Math.min(1.45, basePolar + userPitch));
    const radius = Math.max(1, distance) * distanceScale;
    camera.position.set(
      Math.sin(azimuth) * Math.cos(polar) * radius,
      Math.sin(polar) * radius,
      Math.cos(azimuth) * Math.cos(polar) * radius,
    );
    camera.lookAt(0, 0, 0);
    updateOrthoFrustum(project, state);
  }
  if (mixer && actions.size) {
    const target = desiredAnimationName(project, state);
    if (!target && activeAction) {
      activeAction.stop();
      activeAction = null;
      activeActionName = "";
    }
    if (target && target !== activeActionName) {
      const next = actions.get(target) || actions.values().next().value;
      if (next) {
        if (activeAction) activeAction.stop();
        activeAction = next;
        activeActionName = target;
        activeAction.reset().play();
      }
    }
    if (activeAction) {
      const clip = liveClip(project, state);
      const playbackControlled = project.assetType !== "building";
      const shouldPlay = !playbackControlled || !!state?.playback;
      activeAction.paused = !shouldPlay;
      if (clip) {
        const fps = Math.max(1, Number(clip.fps) || 30);
        const start = Number(clip.sourceStart) || 0;
        const sourceFrame = Math.max(start, Number(state?.sourceFrame) || start);
        const duration = Math.max(0, activeAction.getClip().duration - 0.0001);
        activeAction.time = Math.min(Math.max(0, (sourceFrame - start) / fps), duration);
      }
      // The workbench timeline owns the source frame.  Always evaluate the
      // action at that frame instead of letting the mixer free-run.
      mixer.update(0);
    }
  }
  renderer.render(scene, camera);
}

function desiredAnimationName(project, state) {
  if (!project) return "";
  const clip = liveClip(project, state);
  if (!clip) return "";
  if (actions.has(clip.id)) return clip.id;
  if (clip.uid && actions.has(clip.uid)) return clip.uid;
  return actions.keys().next().value || "";
}

function liveClip(project, state) {
  if (!project) return null;
  const clips = project.clips || [];
  if (project.assetType === "building") {
    return clips.find(c => c.m3Idle) || clips[0] || null;
  }
  return clips.find(c => c.uid === state?.selectedClipUid) || null;
}

if (canvas) {
  canvas.addEventListener("pointerdown", e => {
    if (e.button !== 0) return;
    e.stopPropagation();
    drag = { x: e.clientX, y: e.clientY };
    canvas.setPointerCapture?.(e.pointerId);
    e.preventDefault();
  });
  canvas.addEventListener("pointermove", e => {
    if (!drag) return;
    const dx = e.clientX - drag.x;
    const dy = e.clientY - drag.y;
    drag.x = e.clientX; drag.y = e.clientY;
    userYaw -= dx * 0.006;
    userPitch = Math.max(-0.64, Math.min(0.73, userPitch + dy * 0.006));
  });
  canvas.addEventListener("pointerup", () => { drag = null; });
  canvas.addEventListener("pointercancel", () => { drag = null; });
  canvas.addEventListener("lostpointercapture", () => { drag = null; });
  canvas.addEventListener("wheel", e => {
    e.preventDefault();
    distanceScale = Math.max(0.25, Math.min(5, distanceScale * (e.deltaY > 0 ? 1.12 : 0.89)));
  }, { passive: false });
}
window.addEventListener("pointerup", () => { drag = null; });
window.addEventListener("pointercancel", () => { drag = null; });
window.addEventListener("blur", () => { drag = null; });

window.Live3D = {
  isReady: true,
  load,
  refreshTextures,
  fit() {
    userYaw = 0;
    userPitch = 0;
    distanceScale = 1;
  },
  screenshot() {
    if (!renderer) return "";
    renderer.render(scene, camera);
    return canvas.toDataURL("image/png");
  },
};
window.dispatchEvent(new CustomEvent("live3d-ready"));
renderer?.setAnimationLoop(render);
