/* W3X -> RA2 render workbench, M1 frontend (dependency-free). */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const ASSET_LABELS = { vehicle: "坦克", infantry: "步兵", building: "建筑", air: "飞行器" };
const GAME_LABELS = { ra2: "RA2", ra3: "RA3", cnc3: "C&C3", cnc4: "C&C4", sc2: "SC2", glb: "GLB", cnc_gen: "Generals", vox: "VOX", unknown: "未知" };
const LAYER_LABELS = { house: "所属色", light: "轻损", heavy: "重损", empty_damaged: "空受损", occupied_damaged: "进驻受损" };
const LAYER_DESCS = {
  house: "只标记所属色区域；渲染时按正片叠底/颜色模式改色，底层纹理保留，最终写色盘 16–31。",
  light: "普通建筑轻损本体（帧 1 / 影子 4）。",
  heavy: "普通建筑重损本体（帧 2 / 影子 5）。",
  empty_damaged: "可进驻建筑的空状态受损本体（帧 1）。",
  occupied_damaged: "可进驻建筑的进驻状态受损本体（帧 3）。",
};
const PREVIEW_BACKGROUNDS = { blue: "#0000FF", black: "#000000", magenta: "#FF00FF" };
// The scale slider is logarithmic on each side of 1.0×.  The midpoint is
// exactly 1.0× = the raw model size; the left half covers shrinking and the
// right half covers enlargement.  The camera is no longer auto-fitted.
const MODEL_SCALE_MIN = 0.2;
const MODEL_SCALE_MAX = 64;
const MODEL_SCALE_SLIDER_MAX = 1000;
function modelScaleToSlider(value) {
  const v = clamp(Number(value) || 1, MODEL_SCALE_MIN, MODEL_SCALE_MAX);
  const t = v <= 1
    ? 0.5 * Math.log(v / MODEL_SCALE_MIN) / Math.log(1 / MODEL_SCALE_MIN)
    : 0.5 + 0.5 * Math.log(v) / Math.log(MODEL_SCALE_MAX);
  return Math.round(t * MODEL_SCALE_SLIDER_MAX);
}
function sliderToModelScale(raw) {
  const t = clamp(Number(raw) / MODEL_SCALE_SLIDER_MAX, 0, 1);
  return t <= 0.5
    ? MODEL_SCALE_MIN * Math.pow(1 / MODEL_SCALE_MIN, t / 0.5)
    : Math.pow(MODEL_SCALE_MAX, (t - 0.5) / 0.5);
}
function normalizeAngle(value) {
  return ((Number(value) || 0) % 360 + 360) % 360;
}
function arrowForAngle(value) {
  return INFANTRY_ARROWS[Math.round(normalizeAngle(value) / 45) % 8];
}
function rotationNumber(value) {
  return Math.round(normalizeAngle(value) * 10) / 10;
}
function rotationArrowOptions(value, allowFree = false) {
  const v = normalizeAngle(value);
  const selected = Math.round(v / 45) % 8;
  const exact = Math.abs(v - selected * 45) < 0.05;
  let html = INFANTRY_SEQ_DIRS.map(([, arrow], i) =>
    `<option value="${i * 45}" ${exact && i === selected ? "selected" : ""}>${arrow}</option>`).join("");
  if (allowFree && !exact) {
    html += `<option value="${rotationNumber(v)}" selected>自由 ${rotationNumber(v)}°</option>`;
  }
  return html;
}
const ACTION_TYPES = [
  "Stand", "Walk", "Fire", "FireUp", "Idle1", "Idle2", "Crawl", "Die", "Die1", "Die2",
  "Cheer", "FireProne", "Tread", "Swim", "WetAttack", "WetIdle1", "WetIdle2",
  "WetDie1", "WetDie2", "Deploy", "Undeploy", "Deployed", "DeployedFire",
];
// Infantry renders from the up view counter-clockwise; vehicles from the up
// view clockwise.  Engine letters follow the arrows used by INI Weaver:
// N=↗ NE=→ E=↘ SE=↓ S=↙ SW=← W=↖ NW=↑.
const INFANTRY_SEQ_DIRS = [
  ["NW", "↑"], ["W", "↖"], ["SW", "←"], ["S", "↙"],
  ["SE", "↓"], ["E", "↘"], ["NE", "→"], ["N", "↗"],
];
const INFANTRY_ARROWS = INFANTRY_SEQ_DIRS.map(item => item[1]);
const INFANTRY_SEQ_META = {
  Stand: { kind: "multi" }, Walk: { kind: "multi" }, Fire: { kind: "multi" },
  FireUp: { kind: "multi" }, Idle1: { kind: "single_dir", dir: "S" },
  Idle2: { kind: "single_dir", dir: "E" }, Crawl: { kind: "multi" },
  Die: { kind: "single", dir: "S" }, Die1: { kind: "single", dir: "S" },
  Die2: { kind: "single", dir: "E" }, Cheer: { kind: "single_dir", dir: "E" },
  FireProne: { kind: "multi" }, Tread: { kind: "multi" }, Swim: { kind: "multi" },
  WetAttack: { kind: "multi" }, WetIdle1: { kind: "single_dir", dir: "S" },
  WetIdle2: { kind: "single_dir", dir: "E" }, WetDie1: { kind: "single", dir: "S" },
  WetDie2: { kind: "single", dir: "E" }, Deploy: { kind: "dynamic" },
  Undeploy: { kind: "dynamic" }, Deployed: { kind: "dynamic" },
  DeployedFire: { kind: "dynamic" },
};
const BUILDING_STATES = {
  normal: [
    { key: "normal", label: "正常" }, { key: "light", label: "轻损" }, { key: "heavy", label: "重损" },
  ],
  garrison: [
    { key: "empty_healthy", label: "空健康" }, { key: "empty_damaged", label: "空受损" },
    { key: "occupied_healthy", label: "进驻健康" }, { key: "occupied_damaged", label: "进驻受损" },
  ],
};
const BUILDING_FRAMES = {
  normal: [
    ["0", "正常本体"], ["1", "轻损本体"], ["2", "重损本体"],
    ["3", "正常影子"], ["4", "轻损影子"], ["5", "重损影子"],
  ],
  garrison: [
    ["0", "空健康"], ["1", "空受损"], ["2", "进驻健康"], ["3", "进驻受损"],
    ["4", "空健康影子"], ["5", "空受损影子"], ["6", "进驻健康影子"], ["7", "进驻受损影子"],
  ],
};

const S = {
  settings: null,
  setupRequired: false,
  mappingDirty: false,
  project: null,
  scanning: false,
  scanAssetType: "vehicle",
  activeTab: "render",
  selectedClipUid: null,
  directionIndex: 0,
  sourceFrame: 0,
  includeShadow: true,
  houseOn: true,
  previewPart: "body",
  showGrid: false,
  showCenter: true,
  previewBg: "blue",
  buildingState: "normal",
  playback: false,
  playTimer: null,
  loopPreview: true,
  previewSeq: 0,
  previewTimer: null,
  previewInFlight: false,
  previewPending: false,
  previewPanBaked: null,
  panDrag: null,
  panSavePromise: null,
  previewPendingQuality: "draft",
  previewPendingNoCache: false,
  previewScheduledQuality: "draft",
  previewScheduledNoCache: false,
  topView: null,
  topViewSeq: 0,
  sideView: null,
  sideViewSeq: 0,
  previewSuppressDraft: false,
  previewQuality: "draft",
  previewLayers: { composite: null, body: null, shadow: null },
  previewView: "composite",
  previewCache: null,
  previewCacheTimer: null,
  saveTimer: null,
  jobTimer: null,
  jobId: null,
  previewDataUrl: null,
  live3d: { enabled: false, supported: false, loading: false },
  parts: [],
  partsProjectId: null,

  // paint
  texturesData: null,
  selectedTextureKey: null,
  paint: {
    layer: "house", state: "normal", tool: "brush", brushSize: 24, color: "#1b1410",
    baseImg: null, baseCanvas: null, houseCanvas: null, layerCanvas: null,
    undo: [], redo: [], pointerDown: false, lastPoint: null,
    zoom: 1,
  },
  paletteSelected: 16,
  i18n: {
    language: "en-US", exact: Object.create(null), patterns: [], phrases: [],
    applying: false, observer: null,
  },
};
window.SHP_STATE = S;

// ---------------------------------------------------------------------------
// i18n: all displayed UI text comes from config/i18n.ini
// ---------------------------------------------------------------------------
const I18N_PLACEHOLDER = /\$\{[^{}]*\}|\{[^{}]*\}|%\([^)]+\)[sdifr]|%[sdifr]/g;
const I18N_CJK = /[\u4e00-\u9fff]/;

function i18nEscapeRegex(s) {
  return String(s).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function i18nTokenKey(token, counters) {
  if (token.startsWith("${")) return "js:" + token.slice(2, -1);
  if (token.startsWith("{")) return "py:" + token.slice(1, -1);
  if (token.startsWith("%(")) return "pn:" + token.slice(2, -1);
  const m = token.match(/^%([sdifr])$/);
  if (m) {
    const k = "pf:" + m[1];
    const index = counters[k] || 0;
    counters[k] = index + 1;
    return k + ":" + index;
  }
  return token;
}

function i18nTokenCapture(token) {
  if (/^%[di]$/.test(token)) return "-?\\d+";
  if (token === "%f") return "-?\\d+(?:\\.\\d+)?";
  return ".*?";
}

function i18nCompilePattern(source, target) {
  let anchored = "^";
  let loose = "";
  let last = 0;
  let group = 0;
  let literalLength = 0;
  const counters = {};
  const keyToGroups = Object.create(null);
  for (const match of source.matchAll(I18N_PLACEHOLDER)) {
    const literal = i18nEscapeRegex(source.slice(last, match.index));
    literalLength += source.slice(last, match.index).length;
    anchored += literal;
    loose += literal;
    const token = match[0];
    const key = i18nTokenKey(token, counters);
    const capture = i18nTokenCapture(token);
    anchored += "(" + capture + ")";
    loose += "(" + capture + ")";
    group += 1;
    (keyToGroups[key] = keyToGroups[key] || []).push(group);
    last = match.index + token.length;
  }
  anchored += i18nEscapeRegex(source.slice(last)) + "$";
  loose += i18nEscapeRegex(source.slice(last));
  literalLength += source.slice(last).length;

  const targetCounters = {};
  const targetGroups = Object.create(null);
  let output = "";
  let tlast = 0;
  for (const match of target.matchAll(I18N_PLACEHOLDER)) {
    output += target.slice(tlast, match.index);
    const token = match[0];
    const key = i18nTokenKey(token, targetCounters);
    const used = (targetGroups[key] = targetGroups[key] || 0);
    const groups = keyToGroups[key] || [];
    if (groups.length) {
      output += "${__I18N_G" + groups[Math.min(used, groups.length - 1)] + "__}";
      targetGroups[key] = used + 1;
    } else {
      output += token;
    }
    tlast = match.index + token.length;
  }
  output += target.slice(tlast);
  return {
    source, target: output,
    anchored: new RegExp(anchored),
    loose: literalLength >= 8 ? new RegExp(loose) : null,
  };
}

function i18nBuild(entries) {
  const exact = Object.create(null);
  const patterns = [];
  const phrases = [];
  for (const entry of entries || []) {
    const source = String(entry.source ?? "");
    const rawTarget = String(entry.target ?? "");
    let target = rawTarget === "" ? source : rawTarget;
    if (source.endsWith("：") && target.endsWith(":")) target += " ";
    if (!source || source === target) continue;
    const hasPlaceholder = new RegExp(I18N_PLACEHOLDER.source).test(source);
    exact[source] = target;
    if (hasPlaceholder) {
      patterns.push(i18nCompilePattern(source, target));
    } else {
      phrases.push([source, target]);
    }
  }
  patterns.sort((a, b) => b.source.length - a.source.length);
  phrases.sort((a, b) => b[0].length - a[0].length);
  return { exact, patterns, phrases };
}

function i18nApplyCaptures(text, match) {
  return text.replace(/\$\{__I18N_G(\d+)__\}/g, (_, index) => {
    const value = match[Number(index)] ?? "";
    return S.i18n.depth > 0 ? i18nTranslate(value, S.i18n.depth - 1) : value;
  });
}

function i18nTranslate(text, depth = 3) {
  if (!text || S.i18n.language !== "en-US" || !I18N_CJK.test(text)) return text;
  const exact = S.i18n.exact[text];
  if (exact !== undefined) return exact;

  for (const pattern of S.i18n.patterns) {
    const match = pattern.anchored.exec(text);
    if (match) {
      const previous = S.i18n.depth;
      S.i18n.depth = depth;
      try {
        return i18nApplyCaptures(pattern.target, match);
      } finally {
        S.i18n.depth = previous;
      }
    }
  }

  let output = text;
  for (const pattern of S.i18n.patterns) {
    if (!pattern.loose || !pattern.loose.test(output)) continue;
    const previous = S.i18n.depth;
    S.i18n.depth = depth;
    try {
      output = output.replace(pattern.loose, (match, ...groups) =>
        i18nApplyCaptures(pattern.target, [match, ...groups]));
    } finally {
      S.i18n.depth = previous;
    }
  }
  for (const [source, target] of S.i18n.phrases) {
    if (output.includes(source)) output = output.split(source).join(target);
  }
  if (output !== text && depth > 0 && I18N_CJK.test(output)) {
    return i18nTranslate(output, depth - 1);
  }
  return output;
}

const I18N_ATTRS = ["placeholder", "title", "aria-label", "alt"];
const I18N_SKIP_TAGS = new Set(["SCRIPT", "STYLE", "TEXTAREA", "CODE", "PRE"]);

function i18nTranslateTextNode(node) {
  const raw = node.nodeValue || "";
  const trimmed = raw.trim();
  if (!trimmed || !I18N_CJK.test(trimmed)) return;
  const translated = i18nTranslate(trimmed);
  if (translated === trimmed) return;
  const start = raw.indexOf(trimmed);
  node.nodeValue = raw.slice(0, start) + translated + raw.slice(start + trimmed.length);
}

function i18nApplyToDom() {
  if (S.i18n.language !== "en-US" || S.i18n.applying || !document.body) return;
  S.i18n.applying = true;
  try {
    if (document.title) document.title = i18nTranslate(document.title);
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        let parent = node.parentElement;
        while (parent) {
          if (I18N_SKIP_TAGS.has(parent.tagName)) return NodeFilter.FILTER_REJECT;
          parent = parent.parentElement;
        }
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    for (const node of nodes) i18nTranslateTextNode(node);
    for (const el of document.body.querySelectorAll("[placeholder],[title],[aria-label],[alt]")) {
      for (const attr of I18N_ATTRS) {
        const value = el.getAttribute(attr);
        if (!value || !I18N_CJK.test(value)) continue;
        const translated = i18nTranslate(value.trim());
        if (translated !== value.trim()) el.setAttribute(attr, translated);
      }
    }
    document.documentElement.lang = "en";
  } finally {
    S.i18n.applying = false;
  }
}

function i18nStartObserver() {
  if (S.i18n.observer || S.i18n.language !== "en-US" || !document.body) return;
  S.i18n.observer = new MutationObserver(() => i18nApplyToDom());
  S.i18n.observer.observe(document.body, {
    subtree: true, childList: true, characterData: true, attributes: true,
    attributeFilter: I18N_ATTRS,
  });
}

async function loadI18n() {
  try {
    const data = await api("/api/i18n");
    S.i18n.language = data.language || "en-US";
    const built = i18nBuild(data.entries || []);
    S.i18n.exact = built.exact;
    S.i18n.patterns = built.patterns;
    S.i18n.phrases = built.phrases;
    S.i18n.depth = 0;
    if (S.i18n.language === "en-US") {
      i18nApplyToDom();
      i18nStartObserver();
    } else {
      document.documentElement.lang = "zh-CN";
    }
  } catch (e) {
    // Chinese source text remains as the offline fallback.
  }
}

// ---------------------------------------------------------------------------
// utility / API
// ---------------------------------------------------------------------------
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
function intOr(v, fallback) { const n = parseInt(v, 10); return Number.isFinite(n) ? n : fallback; }
function hexToRgb(hex) {
  const s = (hex || "#000000").replace("#", "");
  const t = s.length === 3 ? s.split("").map(c => c + c).join("") : s.padEnd(6, "0").slice(0, 6);
  return [parseInt(t.slice(0, 2), 16), parseInt(t.slice(2, 4), 16), parseInt(t.slice(4, 6), 16)];
}
function rgbToHex(rgb) { return "#" + rgb.map(v => clamp(Math.round(v), 0, 255).toString(16).padStart(2, "0")).join("").toUpperCase(); }
function rgbCss(rgb) { return `rgb(${rgb[0]},${rgb[1]},${rgb[2]})`; }

async function api(path, method = "GET", body = null) {
  const opts = { method, headers: {} };
  if (body !== null) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  const res = await fetch(path, opts);
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch (e) { data = null; }
  if (!res.ok) {
    const msg = (data && (data.detail || data.message)) || text || res.statusText || "请求失败";
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return data;
}

function setBusy(on, text = "处理中…") {
  const el = $("#busy");
  if (on) { $("#busyText").textContent = text; el.classList.remove("hidden"); }
  else el.classList.add("hidden");
}
let toastTimer = null;
function toast(msg, isError = false, ms = 3600) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.toggle("error", !!isError);
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), ms);
}

// ---------------------------------------------------------------------------
// project accessors
// ---------------------------------------------------------------------------
function selectedClip() {
  if (!S.project) return null;
  return (S.project.clips || []).find(c => c.uid === S.selectedClipUid) || null;
}
function clipByUid(uid) { return (S.project?.clips || []).find(c => c.uid === uid) || null; }
function projectDirectionCount() {
  const p = S.project;
  if (!p) return 1;
  if (p.assetType === "vehicle" || p.assetType === "air") return intOr(p.directions, 32);
  if (p.assetType === "infantry") return 8;
  return 4;
}
function clipDirectionCount(clip) {
  if (clip && clip.directionCount) return intOr(clip.directionCount, projectDirectionCount());
  return projectDirectionCount();
}
// Canvas pan is stored as final-output-pixel offsets.  The preview shows the
// difference from the offset already baked into its server image as a CSS
// translation, so dragging never asks Blender to re-render animation frames.
function effectiveCanvasOffset() {
  const p = S.project;
  if (!p) return { x: 0, y: 0, z: 0 };
  const clip = selectedClip();
  if (clip && clip.offsetOverride) {
    return { x: intOr(clip.offsetX, 0), y: intOr(clip.offsetY, 0), z: Number(clip.offsetZ || 0) };
  }
  const c = p.canvas || {};
  return { x: intOr(c.offsetX, 0), y: intOr(c.offsetY, 0), z: Number(c.offsetZ || 0) };
}
function panTargetIsAction() {
  const clip = selectedClip();
  return !!(clip && clip.offsetOverride);
}
function updateOffsetReadout() {
  const el = $("#offsetReadout");
  if (!el) return;
  if (!S.project) {
    el.textContent = "在预览画面上拖动";
    return;
  }
  const off = effectiveCanvasOffset();
  el.textContent = `${panTargetIsAction() ? "动作" : "项目"} X ${off.x} · Y ${off.y} · Z ${off.z.toFixed(1)}`;
}
function applyPreviewPan() {
  const img = $("#previewImg");
  if (!img) return;
  if (!S.previewPanBaked) {
    img.style.transform = "";
    return;
  }
  const now = effectiveCanvasOffset();
  const dx = now.x - S.previewPanBaked.x;
  const dy = now.y - S.previewPanBaked.y;
  const sx = img.naturalWidth ? img.clientWidth / img.naturalWidth : 1;
  const sy = img.naturalHeight ? img.clientHeight / img.naturalHeight : 1;
  img.style.transform = (dx || dy) ? `translate(${dx * sx}px, ${dy * sy}px)` : "";
}
function effectiveDirectionCount() {
  if (!S.project) return 1;
  if (S.previewPart === "turret") return 32;
  if (S.project.assetType === "building") return 8;
  return clipDirectionCount(selectedClip());
}
function directionArrowLabel(assetType, index, count, rotation = 0) {
  const step = 360 / Math.max(1, count);
  const clockwise = assetType === "vehicle" || assetType === "building" || assetType === "air";
  const angle = normalizeAngle(Number(rotation || 0) + (clockwise ? -1 : 1) * index * step);
  const arrow = arrowForAngle(angle);
  if (!count || count === 1) return arrowForAngle(rotation);
  if (count === 8 || count === 4) return arrow;
  return `${arrow} ${String(index + 1).padStart(2, "0")}/${count}`;
}
function sequenceDirField(clip) {
  if (!S.project || S.project.assetType !== "infantry") return "";
  const meta = INFANTRY_SEQ_META[clip.actionType];
  if (!meta || (meta.kind !== "single" && meta.kind !== "single_dir")) return "";
  const current = (clip.sequenceDir && INFANTRY_SEQ_DIRS.some(item => item[0] === clip.sequenceDir))
    ? clip.sequenceDir : meta.dir;
  const options = INFANTRY_SEQ_DIRS.map(([value, arrow]) =>
    `<option value="${value}" ${value === current ? "selected" : ""}>${arrow}</option>`).join("");
  return `<label title="Sequence 取用哪一个渲染方向块；单向带方向时同时作为末尾朝向">Sequence 方向</label>` +
    `<select id="tlSeqDir" class="select">${options}</select>`;
}
function previewRotation() {
  if (!S.project) return 0;
  const clip = selectedClip();
  return Number(S.project.sceneRotation || 0) + Number(clip?.rotation || 0);
}
function applySceneRotation(value) {
  if (!S.project) return;
  const angle = rotationNumber(value);
  S.project.sceneRotation = angle;
  const select = $("#sceneDir");
  if (select) select.innerHTML = rotationArrowOptions(angle, true);
  const field = $("#sceneDirFree");
  if (field) field.value = angle;
  rebuildPreviewDirections();
  updatePreviewCaption();
  scheduleProjectSync();
}
function buildingKind() { return S.project?.building?.kind === "garrison" ? "garrison" : "normal"; }
function buildStatesForProject() { return BUILDING_STATES[buildingKind()]; }
function layerListForProject() {
  let layers = ["house"];
  if (S.project?.assetType === "building") {
    layers = buildingKind() === "garrison" ? ["house", "empty_damaged", "occupied_damaged"] : ["house", "light", "heavy"];
  }
  return S.project?.houseEnabled === false ? layers.filter(layer => layer !== "house") : layers;
}
function baseName() { return S.project?.output?.baseName || S.project?.name || "unit"; }

// ---------------------------------------------------------------------------
// tabs
// ---------------------------------------------------------------------------
function setActiveTab(tab) {
  S.activeTab = tab;
  $$("#mainTabs .tab-btn").forEach(b => b.classList.toggle("active", b.dataset.tab === tab));
  $$(".tab-page").forEach(p => p.classList.toggle("active", p.id === "tab-" + tab));
  if (tab !== "render") stopPlayback();
  if (tab === "paint") loadPaintTab().catch(e => toast(e.message, true, 7000));
  else if (tab === "palette") enterPaletteTab().catch(e => toast(e.message, true, 7000));
  else if (tab === "sequence") { flushPendingSave().then(() => refreshSequence()).catch(e => toast(e.message, true, 7000)); }
  else if (tab === "settings") loadSettingsTab().catch(e => toast(e.message, true, 7000));
  else if (tab === "render" && S.project) { loadParts().catch(() => {}); requestPreview(); }
}

// ---------------------------------------------------------------------------
// project loading / scanning
// ---------------------------------------------------------------------------
function renderAssetTypeButtons() {
  const group = $("#assetTypeGroup");
  const types = S.settings?.assetTypes || ["vehicle", "infantry", "building", "air"];
  group.innerHTML = types.map(t => `<button type="button" class="seg-btn ${t === S.scanAssetType ? "active" : ""}" data-type="${t}">${ASSET_LABELS[t] || t}</button>`).join("");
}
function defaultBaseSceneForType(type) {
  return S.settings?.baseSceneDefaults?.[type] || "";
}
function renderBaseSceneSelect(preferred) {
  const sel = $("#baseSceneSelect");
  if (!sel) return;
  const scenes = S.settings?.baseScenes || [];
  if (!scenes.length) return;
  const cur = preferred || S.project?.baseScene || sel.value || defaultBaseSceneForType(S.scanAssetType) || "";
  sel.innerHTML = `<option value="">请选择基准场景</option>` +
    scenes.map(s => `<option value="${esc(s.id)}">${esc(s.label || s.id)}</option>`).join("");
  sel.value = scenes.some(s => s.id === cur) ? cur : "";
}
function populateContainerSelect() {
  const sel = $("#containerSelect");
  sel.innerHTML = "";
  if (!S.project) { sel.disabled = true; return; }
  sel.disabled = false;
  const containers = S.project.containers || [];
  for (const c of containers) {
    const opt = new Option(`${c.id} · ${c.file}`, c.file);
    opt.dataset.id = c.id;
    sel.add(opt);
  }
  const target = Array.from(sel.options).find(o => o.value === S.project.primaryContainerFile);
  if (target) sel.value = target.value;
}
function setSourcePathValue(path) {
  const p = String(path || "").trim();
  $("#sourcePath").value = p;
  $("#sourcePath").title = p || "输入或选择源目录";
}
function updateSourceBar() {
  const p = S.project;
  setSourcePathValue(p ? p.sourceDir : $("#sourcePath").value);
  $("#gameBadge").textContent = p ? (GAME_LABELS[p.game] || p.game || "—") : "";
  renderAssetTypeButtons();
  renderBaseSceneSelect(p ? p.baseScene : $("#baseSceneSelect").value);
  populateContainerSelect();
}

async function scanProject(extra = {}) {
  if (S.scanning) return;
  const path = $("#sourcePath").value.trim();
  if (!path) { toast("请选择源目录", true); return; }
  const baseScene = $("#baseSceneSelect").value || defaultBaseSceneForType(S.scanAssetType);
  if (!baseScene) { toast("无法确定基准场景", true, 7000); return; }
  S.scanning = true;
  setBusy(true, "扫描目录 / MakeSKN 预处理 / 读取贴图…");
  try {
    const payload = { path, assetType: S.scanAssetType, baseScene };
    if (extra.containerFile) { payload.containerFile = extra.containerFile; payload.containerId = extra.containerId; }
    const res = await api("/api/projects/scan", "POST", payload);
    await setProject(res.project);
    localStorage.setItem("w3x.lastPath", res.project.sourceDir);
    toast(`已载入：${res.project.name}（${ASSET_LABELS[res.project.assetType] || res.project.assetType}）`);
  } catch (e) {
    toast("扫描失败：" + e.message, true, 9000);
    if (S.project) {
      S.scanAssetType = S.project.assetType;
      renderAssetTypeButtons();
      renderBaseSceneSelect(S.project.baseScene);
      populateContainerSelect();
    }
  } finally {
    S.scanning = false;
    setBusy(false);
  }
}

async function setProject(p) {
  const priorProjectId = S.project?.id || null;
  if (S.saveTimer) { clearTimeout(S.saveTimer); S.saveTimer = null; }
  stopPlayback();
  S.project = p;
  if (priorProjectId !== p.id) S.selectedClipUid = null;
  const liveKind = p.sourceKind || "w3x";
  S.live3d.enabled = !!(p.glbFile || liveKind === "w3x" || liveKind === "vxl");
  S.live3d.supported = S.live3d.enabled;
  S.scanAssetType = p.assetType;
  S.selectedTextureKey = null;
  S.texturesData = null;
  S.parts = [];
  S.partsProjectId = null;
  S.previewSeq++;
  if (S.previewTimer) { clearTimeout(S.previewTimer); S.previewTimer = null; }
  S.previewPending = false;
  S.previewPendingQuality = "draft";
  S.previewPendingNoCache = false;
  S.previewScheduledQuality = "draft";
  S.previewScheduledNoCache = false;
  S.previewSuppressDraft = false;
  S.previewQuality = "draft";
  S.previewLayers = { composite: null, body: null, shadow: null };
  S.previewView = "composite";
  S.previewCache = null;
  S.previewPanBaked = null;
  S.panDrag = null;
  applyPreviewPan();
  if (S.previewCacheTimer) { clearTimeout(S.previewCacheTimer); S.previewCacheTimer = null; }
  const viewSel = $("#previewView");
  if (viewSel) viewSel.value = "composite";
  S.jobId = null;
  if (S.jobTimer) { clearTimeout(S.jobTimer); S.jobTimer = null; }
  $("#jobBox").classList.add("hidden");
  if (p.assetType === "building") {
    S.selectedClipUid = null;
    S.buildingState = buildingKind() === "garrison" ? "empty_healthy" : "normal";
  } else {
    const clips = p.clips || [];
    let sel = clips.find(c => c.uid === S.selectedClipUid);
    if (!sel) sel = clips.find(c => c.enabled && c.matched) || null;
    S.selectedClipUid = sel ? sel.uid : null;
    S.sourceFrame = sel ? intOr(sel.sourceStart, 0) : 0;
    S.buildingState = "normal";
  }
  S.directionIndex = 0;
  S.previewPart = "body";
  S.includeShadow = p.output?.includeShadows !== false;
  S.houseOn = p.houseEnabled !== false;
  S.showGrid = false;
  S.paletteSelected = 16;
  $("#optShadow").checked = S.includeShadow;
  $("#optHouse").checked = S.houseOn;
  $("#optHouse").disabled = p.houseEnabled === false;
  $("#optGrid").checked = false;
  const hasTurret = (p.sourceKind === "vxl" && !!p.turretFile) ||
    (p.sourceKind === "m3" && !!p.m3HasTurret && p.m3AutoSplitTurret !== false);
  $("#previewPartLabel").classList.toggle("hidden", !hasTurret);
  $("#previewPart").classList.toggle("hidden", !hasTurret);
  $("#previewPart").value = S.previewPart;
  $("#previewFrame").className = "preview-frame fit";
  $("#emptyPreview").classList.add("hidden");
  updateSourceBar();
  syncRightPanel();
  renderClipPanel();
  renderTimeline();
  updateOffsetReadout();
  rebuildPreviewDirections();
  renderPartList();
  loadParts().catch(() => {});
  $("#previewCaption").textContent = "";
  // palette/sequence refresh happen after the first preview is requested.
  requestPreview();
  syncLive3D();
  refreshSequence().catch(() => {});
  renderPaletteTab().catch(() => {});
}

function previewPayload(quality = "draft", noCache = false) {
  const payload = {
    quality: quality === "final" ? "final" : "draft",
    includeShadow: S.includeShadow,
    houseOn: S.houseOn,
    directionIndex: S.directionIndex,
    part: S.previewPart,
  };
  if (S.project.assetType === "building") payload.state = S.buildingState;
  else {
    payload.clipUid = S.selectedClipUid;
    payload.sourceFrame = S.sourceFrame;
  }
  if (noCache) payload.noCache = true;
  return payload;
}
function live3dSupported() {
  const kind = S.project?.sourceKind || "w3x";
  return !!(S.project && (S.project.glbFile || kind === "w3x" || kind === "vxl") &&
    window.Live3D && window.Live3D.isReady);
}
function syncLive3D(requestIfOff = false) {
  const p = S.project;
  const btn = $("#btnLive3D");
  const canvas = $("#live3DCanvas");
  const frame = $("#previewFrame");
  const kind = p?.sourceKind || "w3x";
  const hasModel = !!(p && (p.glbFile || kind === "w3x" || kind === "vxl"));
  const ready = !!(window.Live3D && window.Live3D.isReady);
  const supported = hasModel && ready;
  const on = !!(supported && S.live3d.enabled);
  S.live3d.supported = supported;
  if (btn) {
    btn.disabled = !supported;
    btn.classList.toggle("active", on);
    btn.textContent = on ? "实时3D 开" : "实时3D";
    btn.title = supported
      ? (on ? "当前为实时 WebGL 3D 视图；拖动旋转，滚轮缩放" : "切换到实时 WebGL 3D 模型预览；不调用 Blender")
      : (hasModel ? "实时 3D 预览模块还在加载" : "实时 3D 支持 M3 / GLB / W3X / VXL");
  }
  if (canvas) canvas.classList.toggle("hidden", !on);
  if (frame) frame.classList.toggle("live", on);
  const img = $("#previewImg");
  if (img) img.style.visibility = on ? "hidden" : "";
  const grid = $("#gridCanvas");
  if (grid) grid.style.display = on ? "none" : "";
  if (on) {
    const spinner = $("#previewSpinner");
    if (spinner) spinner.classList.add("hidden");
    if (window.Live3D) {
      window.Live3D.load(p).catch(err => {
        S.live3d.enabled = false;
        toast("实时3D预览失败：" + err.message, true, 7000);
        syncLive3D(true);
      });
    }
  } else if (requestIfOff && p) {
    requestPreview();
  }
  if (p) updatePreviewCaption();
}
function refreshLive3DTextures() {
  if (S.live3d.enabled && live3dSupported() && window.Live3D?.refreshTextures) {
    window.Live3D.refreshTextures().catch(() => {});
  }
}

function requestPreview(quality = "draft", userInitiated = true, noCache = false) {
  if (!S.project) return;
  if (S.live3d.enabled && live3dSupported()) return;
  quality = quality === "final" ? "final" : "draft";
  if (quality === "draft") {
    if (userInitiated) S.previewSuppressDraft = false;
    if (S.previewSuppressDraft) return;
  }
  if (S.previewInFlight) {
    S.previewPending = true;
    S.previewPendingQuality = (quality === "final" || S.previewPendingQuality === "final") ? "final" : "draft";
    S.previewPendingNoCache = !!noCache || S.previewPendingNoCache;
    return;
  }
  if (S.previewTimer) {
    if (S.previewScheduledQuality === "final" && quality === "draft") return;
    clearTimeout(S.previewTimer);
    S.previewTimer = null;
  }
  S.previewScheduledQuality = quality;
  S.previewScheduledNoCache = !!noCache;
  const delay = quality === "final" ? 0 : 70;
  S.previewTimer = setTimeout(() => {
    S.previewTimer = null;
    startPreview(quality, S.previewScheduledNoCache);
  }, delay);
}

async function startPreview(quality = "draft", noCache = false) {
  if (!S.project) return;
  if (S.previewInFlight) {
    S.previewPending = true;
    S.previewPendingQuality = (quality === "final" || S.previewPendingQuality === "final") ? "final" : "draft";
    S.previewPendingNoCache = !!noCache || S.previewPendingNoCache;
    return;
  }
  S.previewInFlight = true;
  const seq = ++S.previewSeq;
  const spinner = $("#previewSpinner");
  spinner.classList.remove("hidden");
  const spinnerLabel = spinner.querySelector("span");
  if (spinnerLabel) spinnerLabel.textContent = quality === "final" ? "渲染当前帧…" : "快速预览…";
  const frameBtn = $("#btnRenderFrame");
  if (frameBtn) frameBtn.disabled = true;
  if (S.panSavePromise) {
    try { await S.panSavePromise; } catch (e) { /* save error already toasted */ }
    S.panSavePromise = null;
  }
  const requestedOffset = effectiveCanvasOffset();
  const payload = previewPayload(quality, noCache);
  try {
    const res = await api(`/api/projects/${S.project.id}/preview`, "POST", payload);
    if (seq !== S.previewSeq) return;
    if (S.previewPending) return;
    S.previewPanBaked = requestedOffset;
    S.previewLayers = {
      composite: res.image || null,
      body: res.body || res.image || null,
      shadow: res.shadow || null,
    };
    S.previewQuality = res.quality === "final" ? "final" : quality;
    S.previewCache = res.cache || null;
    applyPreviewView();
    applyPreviewPan();
    $("#emptyPreview").classList.add("hidden");
    drawGridOverlay();
    updatePreviewCaption();
    if (!noCache) scheduleCachePoll();
  } catch (e) {
    if (seq === S.previewSeq) toast("预览失败：" + e.message, true, 9000);
  } finally {
    if (seq === S.previewSeq) spinner.classList.add("hidden");
    S.previewInFlight = false;
    if (frameBtn) frameBtn.disabled = false;
    if (S.previewPending) {
      const q = S.previewPendingQuality;
      const nc = S.previewPendingNoCache;
      S.previewPending = false;
      S.previewPendingQuality = "draft";
      S.previewPendingNoCache = false;
      startPreview(q, nc);
    }
  }
}

function applyPreviewView() {
  if (!S.project) return;
  let view = S.previewView || "composite";
  if (view === "body" && !S.previewLayers.body) view = "composite";
  if (view === "shadow" && !S.previewLayers.shadow) view = "composite";
  S.previewView = view;
  const url = S.previewLayers[view] || S.previewLayers.composite || S.previewLayers.body;
  const sel = $("#previewView");
  if (sel) {
    sel.value = view;
    const shadowOpt = sel.querySelector('option[value="shadow"]');
    if (shadowOpt) shadowOpt.disabled = !S.previewLayers.shadow;
  }
  if (url) {
    S.previewDataUrl = url;
    $("#previewImg").src = url;
    const modalPreview = $("#modelRotPreview");
    if (modalPreview) modalPreview.src = url;
    $("#emptyPreview").classList.add("hidden");
  }
}

function setPreviewView(view) {
  S.previewView = view === "body" || view === "shadow" ? view : "composite";
  applyPreviewView();
  updatePreviewCaption();
}

function scheduleCachePoll() {
  if (S.previewCacheTimer) {
    clearTimeout(S.previewCacheTimer);
    S.previewCacheTimer = null;
  }
  const c = S.previewCache;
  if (!c || !c.active || c.done) return;
  S.previewCacheTimer = setTimeout(async () => {
    S.previewCacheTimer = null;
    if (!S.project || S.activeTab !== "render") return;
    try {
      const st = await api(`/api/projects/${S.project.id}/preview-cache`);
      S.previewCache = st;
      updatePreviewCaption();
      if (st.active && !st.done) scheduleCachePoll();
    } catch (e) {
      scheduleCachePoll();
    }
  }, 650);
}

async function renderCurrentFrame() {
  if (!S.project) return;
  await flushPendingSave();
  const btn = $("#btnRenderFrame");
  if (btn) btn.disabled = true;
  setBusy(true, "渲染单帧…");
  try {
    const res = await api(`/api/projects/${S.project.id}/preview`, "POST", previewPayload("final"));
    const bg = PREVIEW_BACKGROUNDS[S.previewBg] || PREVIEW_BACKGROUNDS.blue;
    openModal("单帧预览", `<div class="single-frame-preview" style="background:${bg}"><img src="${res.image}" alt="单帧预览"></div>`);
  } catch (e) {
    toast("渲染当前帧失败：" + e.message, true, 9000);
  } finally {
    setBusy(false);
    if (btn) btn.disabled = false;
  }
}

function updatePreviewCaption() {
  const p = S.project;
  if (!p) {
    const row = $("#m3HouseChannelRow");
    const note = $("#m3HouseNote");
    if (row) row.style.display = "none";
    if (note) note.style.display = "none";
    ["#hd2dRow", "#hd2dModeRow", "#hd2dPostStyleRow", "#hd2dWidthRow", "#hd2dColorRow", "#hd2dNote"].forEach(id => {
      const el = $(id); if (el) el.style.display = "none";
    });
    return;
  }
  const c = p.canvas || {};
  const ss = p.supersample || 2;
  const final = S.previewQuality === "final";
  const badge = $("#previewQualityBadge");
  if (badge) {
    const live = S.live3d.enabled && live3dSupported();
    badge.textContent = live ? "实时 3D 预览" : (final ? "成品帧预览" : "快速模型预览");
    badge.className = "chip" + (final || live ? "" : " gray");
  }
  const shadowText = S.includeShadow ? "含影子" : "无影子";
  const viewText = S.previewView === "body" ? " · 查看：本体"
    : S.previewView === "shadow" ? " · 查看：影子" : "";
  const cache = S.previewCache;
  const cacheText = cache && cache.active && !cache.done
    ? ` · 后台缓存 ${cache.progress}/${cache.total}` : "";
  const lead = final
    ? `成品帧预览 · 画布 ${c.width}×${c.height} · 超采样 ×${ss} + Catmull-Rom · ${shadowText}`
    : `快速模型预览（非成品：1/2 分辨率、1×、${shadowText}） · 点“渲染当前帧”看成品`;
  if (p.assetType === "building") {
    const state = buildStatesForProject().find(s => s.key === S.buildingState)?.label || S.buildingState;
    $("#previewCaption").textContent = `${lead} · 方向 ${directionArrowLabel("building", S.directionIndex, 8, previewRotation())} · 状态：${state}${viewText}${cacheText}`;
  } else {
    const clip = selectedClip();
    const a = clip ? (clip.actionType || "—") : "—";
    const total = effectiveDirectionCount();
    const sf = clip ? S.sourceFrame : 0;
    const extras = [];
    if (Number(p.sceneRotation || 0) !== 0) extras.push(`整体 ${arrowForAngle(p.sceneRotation)}`);
    if (clip && Number(clip.rotation || 0) !== 0) extras.push(`动作 ${arrowForAngle(clip.rotation)}`);
    $("#previewCaption").textContent = `${lead} · 方向 ${directionArrowLabel(p.assetType, S.directionIndex, total, previewRotation())} · ${a} 源帧 ${sf}${extras.length ? " · " + extras.join(" / ") : ""}${viewText}${cacheText}`;
  }
}

function rebuildPreviewDirections() {
  const sel = $("#previewDir");
  const n = effectiveDirectionCount();
  const rotation = previewRotation();
  S.directionIndex = clamp(S.directionIndex, 0, n - 1);
  sel.innerHTML = "";
  const arrowType = (S.previewPart === "turret" &&
    S.project?.sourceKind === "vxl" && S.project?.turretMode === "building")
    ? "infantry" : S.project?.assetType;
  for (let i = 0; i < n; i++) {
    sel.add(new Option(directionArrowLabel(arrowType, i, n, rotation), String(i)));
  }
  sel.value = String(S.directionIndex);
}

function applyPreviewBackground() {
  const key = PREVIEW_BACKGROUNDS[S.previewBg] ? S.previewBg : "blue";
  S.previewBg = key;
  const frame = $("#previewFrame");
  if (frame) {
    frame.style.backgroundImage = "none";
    frame.style.backgroundColor = PREVIEW_BACKGROUNDS[key];
  }
  const sel = $("#previewBg");
  if (sel) sel.value = key;
}

function drawGridOverlay() {
  const c = $("#gridCanvas");
  const p = S.project;
  if (!p || !S.previewDataUrl) {
    c.style.display = "none";
    return;
  }
  const drawGrid = S.showGrid;
  if (!drawGrid && !S.showCenter) {
    c.style.display = "none";
    return;
  }
  const W = intOr(p.canvas.width, 512), H = intOr(p.canvas.height, 512);
  c.width = W; c.height = H;
  c.style.display = "block";
  const ctx = c.getContext("2d");
  ctx.clearRect(0, 0, W, H);
  if (drawGrid) {
    const base = Math.max(1, Math.round(Math.max(W, H) / 512));
    const G = 30;
    const line = (slope, b) => {
      // draw across the full x range; canvas clipping handles visibility
      ctx.beginPath();
      ctx.moveTo(0, b);
      ctx.lineTo(W, slope * W + b);
      ctx.stroke();
    };
    const kmax = Math.ceil((W + H) / G) + 4;
    const drawFamilies = () => {
      for (let k = -kmax; k <= kmax; k++) {
        // OS-SHP-Builder RA2 grid line families (GridSize=30)
        line(0.5, H / 2 - W / 4 + 1 + G + k * G);
        line(-0.5, W / 4 + H / 2 - 1 - G - k * G);
      }
    };
    // Two-tone lines stay visible on all three preview backgrounds.
    ctx.lineWidth = base + 2;
    ctx.strokeStyle = "rgba(0, 0, 0, .32)";
    drawFamilies();
    ctx.lineWidth = base;
    ctx.strokeStyle = "rgba(220, 240, 255, .55)";
    drawFamilies();
  }
  if (S.showCenter) {
    const cx = W / 2, cy = H / 2;
    const arm = Math.max(14, Math.round(Math.min(W, H) * 0.055));
    const cross = (lineWidth, color) => {
      ctx.beginPath();
      ctx.moveTo(cx - arm, cy);
      ctx.lineTo(cx + arm, cy);
      ctx.moveTo(cx, cy - arm);
      ctx.lineTo(cx, cy + arm);
      ctx.strokeStyle = color;
      ctx.lineWidth = lineWidth;
      ctx.stroke();
    };
    ctx.save();
    ctx.lineCap = "butt";
    cross(Math.max(3, Math.round(Math.max(W, H) / 220)), "rgba(0,0,0,.78)");
    cross(Math.max(1, Math.round(Math.max(W, H) / 900)), "rgba(255,255,255,.96)");
    ctx.restore();
  }
}

// ---------------------------------------------------------------------------
// right panel
// ---------------------------------------------------------------------------
function syncRightPanel() {
  const p = S.project;
  const disable = !p;
  const setDisabled = (id, d) => { const el = $(id); if (el) el.disabled = !!d; };
  ["#canvasW", "#canvasH", "#lockRatio", "#modelScale", "#sceneDir",
   "#btnCenter",
   "#houseColor", "#houseColorHex", "#btnEditPalette", "#toggleNormal", "#toggleSpec",
   "#toggleEmissive", "#btnOpenChannels", "#directionsSelect", "#baseName", "#outputShadow", "#btnRenderAll",
   "#toggleHd2d", "#hd2dMode", "#hd2dPostStyle", "#hd2dOutlineWidth", "#hd2dColorThreshold",
   "#btnExportPreview", "#btnRenderFrame", "#previewView"].forEach(id => setDisabled(id, disable));
  if (!p) return;
  const renderAllBtn = $("#btnRenderAll");
  if (renderAllBtn) {
    const building = p.assetType === "building";
    renderAllBtn.disabled = false;
    renderAllBtn.classList.remove("hidden");
    renderAllBtn.textContent = building ? "输出当前建筑 SHP →" : "渲染全部帧 →";
    renderAllBtn.title = building
      ? "输出当前方向的 3 帧模型 + 3 帧影子，合成一个 SHP"
      : "";
  }
  const vxlTurret = p.sourceKind === "vxl" && !!p.turretFile;
  const m3Turret = p.sourceKind === "m3" && !!p.m3HasTurret;
  const m3Auto = p.m3AutoSplitTurret !== false;
  const hasTurret = vxlTurret || (m3Turret && m3Auto);
  const fixedPalette = !!(p.palette && p.palette.fixed);
  $("#turretModeRow").classList.toggle("hidden", !hasTurret);
  $("#turretModeNote").classList.toggle("hidden", !hasTurret);
  $("#turretModeSelect").value = p.turretMode === "building" ? "building" : "vehicle";
  $("#m3AutoSplitRow").classList.toggle("hidden", !m3Turret);
  $("#m3AutoSplitNote").classList.toggle("hidden", !m3Turret);
  $("#m3AutoSplitTurret").checked = m3Auto;
  setDisabled("#houseColor", fixedPalette);
  setDisabled("#houseColorHex", fixedPalette);
  const c = p.canvas || {};
  $("#canvasW").value = c.width ?? 512;
  $("#canvasH").value = c.height ?? 512;
  $("#lockRatio").checked = c.lockRatio !== false;
  const modelScale = clamp(Number(c.modelScale ?? 1), MODEL_SCALE_MIN, MODEL_SCALE_MAX);
  $("#modelScale").value = modelScaleToSlider(modelScale);
  $("#modelScaleVal").textContent = modelScale.toFixed(2) + "×";
  const sceneRotation = rotationNumber(p.sceneRotation ?? 0);
  $("#sceneDir").innerHTML = rotationArrowOptions(sceneRotation, true);
  $("#sceneDirFree").value = sceneRotation;
  updateOffsetReadout();
  syncPaintColorControls();
  const m3 = p.sourceKind === "m3";
  const addBlend = document.querySelector('#houseBlend option[value="add"]');
  const supportsAdd = p.sourceKind === "m3" || p.sourceKind === "vxl" || p.sourceKind === "vox";
  if (addBlend) {
    addBlend.hidden = !supportsAdd;
    addBlend.disabled = !supportsAdd;
  }
  if (!supportsAdd && $("#houseBlend")?.value === "add") $("#houseBlend").value = "multiply";
  const m3Row = $("#m3HouseChannelRow");
  const m3Note = $("#m3HouseNote");
  if (m3Row) m3Row.style.display = m3 ? "" : "none";
  if (m3Note) m3Note.style.display = m3 ? "" : "none";
  if (m3) $("#m3HouseChannel").value = p.m3HouseChannel || "A";
  const houseEnabledEl = $("#toggleHouseEnabled");
  if (houseEnabledEl) houseEnabledEl.checked = p.houseEnabled !== false;
  const hd2dSupported = p.sourceKind === "vxl" || p.sourceKind === "vox";
  ["#vxlSmoothRow", "#vxlSmoothNote", "#hd2dRow", "#hd2dModeRow", "#hd2dPostStyleRow", "#hd2dWidthRow", "#hd2dColorRow", "#hd2dNote"].forEach(id => {
    const el = $(id); if (el) el.style.display = hd2dSupported ? "" : "none";
  });
  if (hd2dSupported) {
    $("#toggleVxlSmooth").checked = p.vxlSmooth !== false;
    $("#toggleHd2d").checked = p.hd2d === true;
    const hd2dMode = p.hd2dMode === "mesh" ? "mesh" : "post";
    $("#hd2dMode").value = hd2dMode;
    $("#hd2dPostStyle").value = ["bil9_50_detail", "detail_enhance", "detail_contrast", "normal_surface"].includes(p.hd2dPostStyle)
      ? p.hd2dPostStyle : "bil9_50_detail";
    $("#hd2dOutlineWidth").value = String(p.hd2dOutlineWidth || 1);
    const threshold = p.hd2dColorThreshold ?? 128;
    $("#hd2dColorThreshold").value = String(threshold);
    $("#hd2dColorThresholdValue").textContent = String(threshold);
    const colorRow = $("#hd2dColorRow");
    if (colorRow) colorRow.style.display = hd2dMode === "mesh" ? "" : "none";
    const postStyleRow = $("#hd2dPostStyleRow");
    if (postStyleRow) postStyleRow.style.display = hd2dMode === "post" ? "" : "none";
  }
  $("#toggleNormal").checked = p.materials?.normalMap !== false;
  $("#toggleSpec").checked = p.materials?.specMap !== false;
  $("#toggleEmissive").checked = p.materials?.emissive !== false;
  const vehicleLike = p.assetType === "vehicle" || p.assetType === "air";
  const dirs = vehicleLike ? [8, 32, 64, 128] : p.assetType === "infantry" ? [8] : [4];
  const dsel = $("#directionsSelect");
  dsel.innerHTML = "";
  for (const d of dirs) dsel.add(new Option(String(d), String(d)));
  dsel.value = String(projectDirectionCount());
  dsel.disabled = !vehicleLike;
  $("#baseName").value = baseName();
  $("#outputShadow").checked = p.output?.includeShadows !== false;
  if (p.assetType === "building") {
    $("#outputShadow").checked = true;
    $("#outputShadow").disabled = true;
    $("#outputShadow").title = "建筑帧结构固定包含影子槽";
  } else {
    $("#outputShadow").title = "";
  }
  $("#renderResult").textContent = "";
  $("#jobBox").classList.add("hidden");
  syncPaintColorControls();
}

async function loadParts(force = false) {
  if (!S.project) {
    S.parts = [];
    S.partsProjectId = null;
    renderPartList();
    return;
  }
  const pid = S.project.id;
  if (!force && S.partsProjectId === pid) {
    renderPartList();
    return;
  }
  try {
    const res = await api(`/api/projects/${pid}/parts`);
    if (!S.project || S.project.id !== pid) return;
    S.parts = res.parts || [];
    S.partsProjectId = pid;
    renderPartList();
  } catch (e) {
    if (S.project && S.project.id === pid) {
      S.parts = [];
      renderPartList();
    }
  }
}

function renderPartList() {
  const box = $("#partList");
  if (!box) return;
  if (!S.project) {
    box.innerHTML = '<div class="small muted">打开工程后显示</div>';
    return;
  }
  const parts = S.parts || [];
  if (!parts.length) {
    box.innerHTML = '<div class="small muted">没有可列出的部件</div>';
    return;
  }
  const ignored = new Set(S.project.ignoredMeshes || []);
  box.innerHTML = parts.map(part => {
    const mid = part.mesh_id;
    const label = part.subobject_id || mid.split(".").pop();
    const tag = part.textured ? "" : "未贴图";
    return `<div class="part-row"><label title="${esc(mid)}"><input type="checkbox" data-part="${esc(mid)}" ${ignored.has(mid) ? "" : "checked"}><span class="part-name">${esc(label)}</span></label>${tag ? `<span class="part-tag">${esc(tag)}</span>` : ""}</div>`;
  }).join("");
  box.querySelectorAll("input[data-part]").forEach(cb => {
    cb.addEventListener("change", () => togglePart(cb.dataset.part, cb.checked));
  });
}

function togglePart(meshId, visible) {
  if (!S.project) return;
  const ignored = new Set(S.project.ignoredMeshes || []);
  if (visible) ignored.delete(meshId);
  else ignored.add(meshId);
  S.project.ignoredMeshes = [...ignored];
  renderPartList();
  scheduleProjectSync();
}

function scheduleProjectSync() {
  if (!S.project) return;
  S.previewSuppressDraft = false;
  if (S.saveTimer) clearTimeout(S.saveTimer);
  S.saveTimer = setTimeout(() => { S.saveTimer = null; saveNow(); }, 120);
}

function buildPatch() {
  const p = S.project;
  return {
        clips: p.clips, canvas: p.canvas, houseColor: p.houseColor, houseBlend: p.houseBlend || "multiply", materials: p.materials,
        m3HouseChannel: p.m3HouseChannel || "A",
        hd2d: p.hd2d === true, hd2dMode: p.hd2dMode === "mesh" ? "mesh" : "post",
        hd2dPostStyle: ["bil9_50_detail", "detail_enhance", "detail_contrast", "normal_surface"].includes(p.hd2dPostStyle)
          ? p.hd2dPostStyle : "bil9_50_detail",
        hd2dOutlineWidth: Number(p.hd2dOutlineWidth) || 1,
        hd2dColorThreshold: Number(p.hd2dColorThreshold ?? 128) || 0,
        vxlSmooth: p.vxlSmooth !== false,
        houseEnabled: p.houseEnabled !== false,
        turretMode: p.turretMode === "building" ? "building" : "vehicle",
        m3AutoSplitTurret: p.m3AutoSplitTurret !== false,
    directions: p.directions, building: p.building, palette: p.palette, output: p.output,
    supersample: p.supersample, sceneRotation: p.sceneRotation, modelRotationX: p.modelRotationX,
    modelRotationY: p.modelRotationY, modelRotationZ: p.modelRotationZ, rotationMode: p.rotationMode,
    baseScene: p.baseScene, fullShadow: p.fullShadow, ignoredMeshes: p.ignoredMeshes || [],
  };
}

let _saveChain = Promise.resolve();

function saveNow(syncPreview = true) {
  const run = async () => { await performSave(syncPreview); };
  const p = _saveChain.then(run, run);
  _saveChain = p.catch(() => {});
  return p;
}

async function performSave(syncPreview = true) {
  if (!S.project) return;
  const pid = S.project.id;
  try {
    const res = await api(`/api/projects/${pid}`, "PATCH", buildPatch());
    if (!S.project || S.project.id !== pid) return;
    if (res.project?.palette) S.project.palette = res.project.palette;
  } catch (e) {
    toast("保存失败：" + e.message, true, 8000);
    return;
  }
  await refreshSequence().catch(() => {});
  if (syncPreview && S.activeTab === "render") requestPreview("draft", false);
  if (S.activeTab === "palette") renderPaletteTab().catch(() => {});
}

function saveSilently() {
  if (!S.project) return;
  if (S.saveTimer) {
    clearTimeout(S.saveTimer);
    S.saveTimer = null;
  }
  S.panSavePromise = saveNow(false).catch(() => {});
}

async function commitPanChange() {
  if (!S.project) return;
  if (S.saveTimer) {
    clearTimeout(S.saveTimer);
    S.saveTimer = null;
  }
  const savePromise = saveNow(false);
  S.panSavePromise = savePromise;
  try { await savePromise; } finally {
    if (S.panSavePromise === savePromise) S.panSavePromise = null;
  }
  if (!S.project) return;
  requestPreview("draft", false, true);
}

async function flushPendingSave() {
  if (S.saveTimer) {
    clearTimeout(S.saveTimer);
    S.saveTimer = null;
    await saveNow();
  } else {
    await _saveChain;
  }
}

async function saveProjectNow() {
  if (!S.project) { toast("还没有打开工程", true); return; }
  if (S.saveTimer) { clearTimeout(S.saveTimer); S.saveTimer = null; }
  setBusy(true, "保存工程…");
  try {
    await saveNow();
    const res = await api(`/api/projects/${S.project.id}/save`, "POST", {});
    toast("工程已保存");
  } catch (e) { toast("保存失败：" + e.message, true, 8000); }
  finally { setBusy(false); }
}

// ---------------------------------------------------------------------------
// clip panel / building panel
// ---------------------------------------------------------------------------
function clipMatchesAutoIgnore(clip) {
  const patterns = S.settings?.mapping?.ignoreAnimations;
  if (!Array.isArray(patterns) || !patterns.length) return false;
  const hay = `${clip?.file || ""}\n${clip?.id || ""}`;
  for (const raw of patterns) {
    const pattern = String(raw || "").trim();
    if (!pattern) continue;
    try {
      if (new RegExp(pattern, "i").test(hay)) return true;
    } catch (e) {
      if (hay.toLowerCase().includes(pattern.toLowerCase())) return true;
    }
  }
  return false;
}

function renderClipPanel() {
  const body = $("#clipPanelBody");
  const hint = $("#clipHint");
  const count = $("#clipCount");
  if (!S.project) {
    count.textContent = ""; hint.textContent = "";
    body.innerHTML = `<div class="empty">扫描一个模型目录后，这里显示可用动作文件。</div>`;
    return;
  }
  if (S.project.assetType === "building") {
    count.textContent = "";
    hint.textContent = "选择建筑类型与预览状态";
    body.innerHTML = renderBuildingPanelHtml();
    return;
  }
  const clips = [...(S.project.clips || [])].sort((a, b) => {
    const ai = clipMatchesAutoIgnore(a);
    const bi = clipMatchesAutoIgnore(b);
    if (ai !== bi) return ai ? 1 : -1;
    if (!!a.matched !== !!b.matched) return a.matched ? -1 : 1;
    return (a.file || "").localeCompare(b.file || "");
  });
  count.textContent = `(${clips.length})`;
  hint.textContent = S.project?.sourceKind === "m3"
    ? "M3 动画已自动拆分；动作类型需手动选择。点击动作 → 在下方打开帧选择器"
    : "点击动作 → 在下方打开帧选择器";
  if (!clips.length) {
    body.innerHTML = `<div class="empty">${S.project?.sourceKind === "m3" ? "GLB 里没有找到动画。" : "目录里没有找到 W3DAnimation。"}</div>`;
    return;
  }
  const rows = clips.map(c => {
    const sel = c.uid === S.selectedClipUid;
    const a = c.actionType || "—";
    const ignored = clipMatchesAutoIgnore(c);
    const tags = [];
    if (c.directionCount) tags.push(`${c.directionCount}向`);
    if (Number(c.rotation || 0) !== 0) tags.push(`动作 ${arrowForAngle(c.rotation)}`);
    if (c.offsetOverride) tags.push("平移覆盖");
    if (ignored) tags.push("自动忽略");
    const tagText = tags.length ? " · " + tags.join(" · ") : "";
    const title = ignored
      ? "匹配自动忽略规则，排在列表底端；仍可手动勾选渲染"
      : (c.matched ? "与当前骨架匹配" : "骨架不匹配，无法安全启用");
    return `<div class="clip-row ${sel ? "selected" : ""} ${c.matched ? "" : "mismatch"} ${ignored ? "auto-ignored" : ""}" data-uid="${esc(c.uid)}" title="${title}">
      <input class="clip-check" type="checkbox" ${c.enabled ? "checked" : ""} ${c.matched ? "" : "disabled"}>
      <div class="clip-main"><div class="clip-id">${esc(c.id)}</div><div class="clip-meta">${c.frames} 帧 · ${Number(c.fps || 30).toFixed(0)} fps${c.matched ? "" : " · 骨架不匹配"}${tagText}</div></div>
      <div class="clip-action">${esc(a)}</div>
    </div>`;
  }).join("");
  body.innerHTML = rows + `<div class="clip-footer">勾选 = 参与渲染；点击动作 = 打开帧选择器。标有“自动忽略”的动画排在列表底端。</div>`;
}

function renderBuildingPanelHtml() {
  const kind = buildingKind();
  const states = BUILDING_STATES[kind];
  const frames = BUILDING_FRAMES[kind];
  return `<div class="building-box">
    <div class="panel-note">主建筑：4 向分别导出 4 个文件。建筑 INI 暂不生成。</div>
    <div class="small muted">建筑类型</div>
    <div class="seg-group">
      <button class="seg-btn ${kind === "normal" ? "active" : ""}" data-kind="normal">普通建筑（6 帧）</button>
      <button class="seg-btn ${kind === "garrison" ? "active" : ""}" data-kind="garrison">可进驻建筑（8 帧）</button>
    </div>
    <div class="small muted">预览状态</div>
    <div class="state-grid">
      ${states.map(s => `<button class="state-btn ${S.buildingState === s.key ? "active" : ""}" data-state="${s.key}">${s.label}</button>`).join("")}
    </div>
    <div class="small muted">每方向帧结构</div>
    <div class="frame-list">
      ${frames.map(f => `<div class="frame-list-row"><b>${f[0]}</b><span>${f[1]}</span></div>`).join("")}
    </div>
    <div class="hint-box">工作动画组与建筑 INI 在后续阶段接入。点击“输出当前建筑 SHP”会输出当前方向的 3 帧模型和 3 帧影子并合成一个 SHP；不再批量输出 4 个方向。</div>
  </div>`;
}

function selectClip(uid) {
  const clip = clipByUid(uid);
  if (!clip) return;
  stopPlayback();
  S.selectedClipUid = uid;
  S.sourceFrame = intOr(clip.sourceStart, 0);
  renderClipPanel();
  renderTimeline();
  rebuildPreviewDirections();
  requestPreview();
}

async function onClipCheck(uid, checked) {
  const clip = clipByUid(uid);
  if (!clip) return;
  clip.enabled = !!checked;
  scheduleProjectSync();
}

// ---------------------------------------------------------------------------
// building kind / state events
// ---------------------------------------------------------------------------
async function changeBuildingKind(kind) {
  if (!S.project || S.project.assetType !== "building") return;
  S.project.building.kind = kind;
  S.buildingState = kind === "garrison" ? "empty_healthy" : "normal";
  S.texturesData = null; // allowed layers changed
  renderClipPanel();
  renderTimeline();
  scheduleProjectSync();
}
function selectBuildingState(state) {
  S.buildingState = state;
  renderClipPanel();
  renderTimeline();
  requestPreview();
  refreshLive3DTextures();
}

// ---------------------------------------------------------------------------
// timeline
// ---------------------------------------------------------------------------
function actionOptions(current) {
  const set = new Set(ACTION_TYPES);
  if (current) set.add(current);
  for (const c of (S.project?.clips || [])) if (c.actionType) set.add(c.actionType);
  return `<option value="" ${!current ? "selected" : ""}>—</option>` +
    Array.from(set).map(a => `<option value="${esc(a)}" ${a === current ? "selected" : ""}>${esc(a)}</option>`).join("");
}

function renderTimeline() {
  stopPlayback();
  const el = $("#timelinePanel");
  if (!S.project) { el.innerHTML = ""; return; }
  if (S.project.assetType === "building") {
    const kind = buildingKind();
    const frames = BUILDING_FRAMES[kind];
    const state = buildStatesForProject().find(s => s.key === S.buildingState)?.label || S.buildingState;
    el.innerHTML = `<div class="tl-head"><span class="section-title">建筑主文件</span><span class="chip">${kind === "garrison" ? "可进驻 8 帧" : "普通 6 帧"}</span><span class="chip gray">预览状态：${esc(state)}</span></div>
      <div class="tl-notes">点击“输出当前建筑 SHP”：只输出当前方向，3 帧模型 + 3 帧影子，合成一个 SHP。工作动画组与建筑 INI 暂未接入本版本。</div>`;
    return;
  }
  const clip = selectedClip();
  if (!clip) { el.innerHTML = `<div class="empty">没有可用的动作。</div>`; return; }
  const start = intOr(clip.sourceStart, 0);
  const end = Math.max(start, intOr(clip.sourceEnd, start));
  S.sourceFrame = clamp(S.sourceFrame, start, end);
  const overrideDirs = S.settings?.directionOverrides || [1, 4, 8, 16, 32, 64, 128];
  const dirOptions = `<option value="" ${clip.directionCount ? "" : "selected"}>继承项目（${projectDirectionCount()} 向）</option>` +
    overrideDirs.map(d => `<option value="${d}" ${Number(clip.directionCount) === Number(d) ? "selected" : ""}>${d} 向</option>`).join("");
  el.innerHTML = `<div class="tl-head">
      <span class="section-title">帧选择器</span>
      <span class="chip" id="tlChip">${esc(clip.id)} → ${esc(clip.actionType || "—")}</span>
      <span class="spacer"></span>
      <label class="check"><input type="checkbox" id="tlEnable" ${clip.enabled ? "checked" : ""}> 渲染此动作</label>
    </div>
    <div class="tl-fields">
      <label>动作类型</label><select id="tlAction" class="select">${actionOptions(clip.actionType || "")}</select>
      <label>源起</label><input id="tlStart" type="number" class="num" min="0" max="${clip.frames - 1}" value="${start}">
      <label>源止</label><input id="tlEnd" type="number" class="num" min="0" max="${clip.frames - 1}" value="${end}">
      <label>输出总长度</label><input id="tlOut" type="number" class="num" min="1" max="10000" value="${intOr(clip.outputFrames, 1)}"><span>帧</span>
      <span class="chip gray" id="tlSpeed"></span>
    </div>
    <div class="tl-fields">
      <label title="只给当前动作叠加的起始朝向；旋转相机和灯光，不改变模型本体">动作朝向</label>
      <select id="tlRotation" class="select">${rotationArrowOptions(clip.rotation, true)}</select>
      <label>Z</label>
      <input id="tlRotationFree" type="number" class="num" min="0" max="359" step="0.1" value="${rotationNumber(clip.rotation)}" title="动作 Z 轴自由角度（度）" aria-label="动作 Z 轴自由角度">
      <label title="当前动作渲染多少个方向帧；继承项目 = 使用项目方向数（步兵通常 8，坦克/飞行器通常 32）。">方向数</label><select id="tlDirections" class="select">${dirOptions}</select>
<label class="check" title="勾选后当前动作使用独立的 XY 偏移和离地高度；不勾选则继承项目的画布平移/高度。"><input type="checkbox" id="tlOffsetOverride" ${clip.offsetOverride ? "checked" : ""}> 覆盖画布平移 / 高度</label>
      <span class="small muted">勾选后在预览画面拖动当前动作偏移</span>
      ${sequenceDirField(clip)}
    </div>
    <div class="tl-slider-row">
      <button class="btn primary small" id="tlPlay">▶</button>
      <input type="range" id="tlSlider" min="${start}" max="${end}" step="1" value="${S.sourceFrame}">
      <span class="value" id="tlCurrent">源帧 ${S.sourceFrame} / ${end}</span>
    </div>
    <div class="tl-fields"><label class="check"><input type="checkbox" id="tlLoop" ${S.loopPreview ? "checked" : ""}> 循环预览</label><span class="spacer"></span><span class="tl-notes">当前帧 ${S.sourceFrame} / ${end}</span></div>
    <div class="tl-notes">长度缩放：${clip.frames} 源帧范围中的 ${end - start + 1} 帧 → ${intOr(clip.outputFrames, 1)} 输出帧（均匀重采样）。只改播放长度，不改变源文件。</div>
<div class="tl-notes">动作朝向只叠加在当前动作上，整体朝向叠加在所有动作上；两者默认都是 ↑，相加后得到最终朝向，导出时方向 0 也按它旋转。方向数只决定渲染几个方向帧；覆盖画布平移勾选后，当前动作使用独立的地面 XY 偏移和离地高度。</div>
    <div class="tl-notes">导出块顺序：动作 → 方向 → 时间帧，普通帧在前，影子帧在后。Sequence 方向只在单向/单向带方向的 Sequence 行使用，用来选择引用哪个方向的帧块。</div>
    <div class="tl-notes">每个动作独立保存：起始帧、结束帧、输出总长度、动作类型、朝向、方向数与是否覆盖画布平移。</div>`;
  updateSpeedChip();
}

function updateSpeedChip() {
  const clip = selectedClip(); if (!clip) return;
  const start = intOr(clip.sourceStart, 0), end = Math.max(start, intOr(clip.sourceEnd, start));
  const out = intOr(clip.outputFrames, 1);
  const chip = $("#tlSpeed");
  if (chip) chip.textContent = `源 ${end - start + 1} 帧 → 输出 ${out} 帧`;
}

function updateTimelineCurrentLabel() {
  const clip = selectedClip(); if (!clip) return;
  const lab = $("#tlCurrent");
  if (lab) lab.textContent = `源帧 ${S.sourceFrame} / ${clip.sourceEnd}`;
  const note = $("#timelinePanel .tl-fields .tl-notes");
  if (note) note.textContent = `当前帧 ${S.sourceFrame} / ${clip.sourceEnd}`;
}

function stopPlayback() {
  S.playback = false;
  if (S.playTimer) { clearTimeout(S.playTimer); S.playTimer = null; }
  const btn = $("#tlPlay");
  if (btn) btn.textContent = "▶";
}
function togglePlayback() {
  if (!S.project || S.project.assetType === "building") return;
  const clip = selectedClip(); if (!clip) return;
  if (S.playback) { stopPlayback(); return; }
  S.playback = true;
  const btn = $("#tlPlay"); if (btn) btn.textContent = "⏸";
  playStep();
}
function playStep() {
  if (!S.playback) return;
  const clip = selectedClip();
  if (!clip) { stopPlayback(); return; }
  const start = intOr(clip.sourceStart, 0), end = Math.max(start, intOr(clip.sourceEnd, start));
  if (S.sourceFrame >= end) {
    if (!S.loopPreview) { stopPlayback(); return; }
    S.sourceFrame = start;
  } else {
    S.sourceFrame += 1;
  }
  const slider = $("#tlSlider");
  if (slider) slider.value = String(S.sourceFrame);
  updateTimelineCurrentLabel();
  requestPreview();
  S.playTimer = setTimeout(playStep, 180);
}

function onTimelineFieldChange(target) {
  const clip = selectedClip(); if (!clip) return;
  if (target.id === "tlAction") {
    clip.actionType = target.value;
    clip.manualActionType = true;
    $("#tlChip").textContent = `${clip.id} → ${clip.actionType || "—"}`;
    scheduleProjectSync();
    renderClipPanel();
    renderTimeline();
  } else if (target.id === "tlEnable") {
    clip.enabled = target.checked;
    scheduleProjectSync();
    renderClipPanel();
  } else if (target.id === "tlLoop") {
    S.loopPreview = target.checked;
  } else if (target.id === "tlStart" || target.id === "tlEnd" || target.id === "tlOut") {
    let st = intOr($("#tlStart").value, clip.sourceStart);
    let en = intOr($("#tlEnd").value, clip.sourceEnd);
    let out = intOr($("#tlOut").value, clip.outputFrames);
    st = clamp(st, 0, clip.frames - 1);
    en = clamp(en, st, clip.frames - 1);
    out = clamp(out, 1, 10000);
    clip.sourceStart = st; clip.sourceEnd = en; clip.outputFrames = out;
    S.sourceFrame = clamp(S.sourceFrame, st, en);
    scheduleProjectSync();
    renderTimeline();
  } else if (target.id === "tlDirections") {
    clip.directionCount = target.value === "" ? null : intOr(target.value, null);
    rebuildPreviewDirections();
    scheduleProjectSync();
    renderClipPanel();
  } else if (target.id === "tlRotation" || target.id === "tlRotationFree") {
    clip.rotation = rotationNumber(target.value);
    const rotationSelect = $("#tlRotation");
    if (rotationSelect) rotationSelect.innerHTML = rotationArrowOptions(clip.rotation, true);
    const rotationFree = $("#tlRotationFree");
    if (rotationFree) rotationFree.value = rotationNumber(clip.rotation);
    rebuildPreviewDirections();
    updatePreviewCaption();
    scheduleProjectSync();
    renderClipPanel();
  } else if (target.id === "tlOffsetOverride") {
    clip.offsetOverride = target.checked;
    if (clip.offsetOverride) {
      clip.offsetX = intOr(S.project.canvas.offsetX, 0);
      clip.offsetY = intOr(S.project.canvas.offsetY, 0);
      clip.offsetZ = Number(S.project.canvas.offsetZ || 0);
    }
    updateOffsetReadout();
    scheduleProjectSync();
    renderClipPanel();
  } else if (target.id === "tlSeqDir") {
    clip.sequenceDir = target.value || null;
    saveSilently();
  }
}

// ---------------------------------------------------------------------------
// sequence
// ---------------------------------------------------------------------------
async function refreshSequence() {
  if (!S.project) { $("#sequenceText").textContent = ""; return; }
  const res = await api(`/api/projects/${S.project.id}/sequence`);
  S.sequenceText = res.text || "";
  $("#sequenceText").textContent = S.sequenceText || "";
  if (S.project.assetType === "building") {
    $("#sequenceNote").textContent = "建筑 INI 本版本不生成（后续可加）。";
  } else {
    const enabled = (S.project.clips || []).filter(c => c.enabled);
    const counts = [...new Set(enabled.map(c => clipDirectionCount(c)))];
    const mixed = counts.length > 1 ? `（当前动作方向数不一致：${counts.join(" / ")}，序列请自行拆写）` : "";
    $("#sequenceNote").textContent = "参考生成，不自动写入游戏目录。步兵输出 [baseSequence] 序列段（起始帧,转向帧,槽位帧数[,方向]）；Idle/Die 等单方向动作渲染 8 向后，在帧选择器里选 Sequence 使用哪一方向。坦克/飞行器输出 [base] art 字段（Voxel/Cameo/WalkFrames…）。动作朝向和方向数可在帧选择器里改；未启用动作按 0 输出。" + mixed;
  }
}

// ---------------------------------------------------------------------------
// export preview / render all / job polling
// ---------------------------------------------------------------------------
function downloadDataUrl(url, filename) {
  const a = document.createElement("a");
  a.href = url; a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
}
function exportPreviewPng() {
  if (S.live3d.enabled && live3dSupported() && window.Live3D?.screenshot) {
    const url = window.Live3D.screenshot();
    if (url) { downloadDataUrl(url, baseName() + "_live3d.png"); return; }
  }
  if (!S.project || !S.previewDataUrl) { toast("还没有预览可导出", true); return; }
  downloadDataUrl(S.previewDataUrl, baseName() + "_preview.png");
}

async function startRenderAll() {
  if (!S.project) return;
  if (S.saveTimer) { clearTimeout(S.saveTimer); S.saveTimer = null; }
  setBusy(true, "保存工程并启动渲染…");
  try {
    await saveNow();
    const payload = S.project.assetType === "building" ? { directionIndex: S.directionIndex } : {};
    const res = await api(`/api/projects/${S.project.id}/render`, "POST", payload);
    S.jobId = res.jobId;
    $("#jobBox").classList.remove("hidden");
    $("#jobStatus").textContent = "排队中";
    $("#jobMessage").textContent = "";
    $("#renderResult").textContent = "";
    $("#jobBar").style.width = "0%";
    pollJob();
  } catch (e) { toast("启动渲染失败：" + e.message, true, 8000); }
  finally { setBusy(false); }
}

async function pollJob() {
  if (!S.jobId) return;
  try {
    const res = await api(`/api/jobs/${S.jobId}`);
    const j = res.job;
    $("#jobStatus").textContent = { queued: "排队中", running: "渲染中", done: "完成", failed: "失败", cancelled: "已取消" }[j.status] || j.status;
    $("#jobMessage").textContent = j.message || "";
    const total = Number(j.total || 0), progress = Number(j.progress || 0);
    $("#jobProgress").textContent = total > 0 ? `${progress} / ${total}` : "";
    $("#jobBar").style.width = total > 0 ? Math.min(100, Math.round(progress * 100 / total)) + "%" : "0%";
    if (j.status === "done" || j.status === "failed" || j.status === "cancelled") {
      if (j.result) {
        const shps = (j.result.shpFiles || []).map(p => esc(p)).join("<br>");
        $("#renderResult").innerHTML = `帧数：${j.result.frames}<br>输出目录：${esc(j.result.outputDir)}<br>清单：${esc(j.result.manifest)}${shps ? "<br>SHP：" + shps : ""}${j.result.ini ? "<br>INI：" + esc(j.result.ini) : ""}`;
        toast("渲染完成，输出目录：" + j.result.outputDir, false, 6000);
      }
      if (j.error) $("#renderResult").textContent = "错误：" + j.error;
      return;
    }
    S.jobTimer = setTimeout(pollJob, 700);
  } catch (e) {
    toast("查询任务失败：" + e.message, true, 6000);
  }
}

// ---------------------------------------------------------------------------
// paint tab
// ---------------------------------------------------------------------------
function paintTexture() { return (S.texturesData?.textures || []).find(t => t.key === S.selectedTextureKey) || null; }
function paintLayerIsHouse() {
  const layers = S.texturesData?.layers || layerListForProject();
  return (S.paint.state || "normal") === "normal" && layers.includes("house");
}
function syncPaintColorControls() {
  if (!S.project) return;
  const house = paintLayerIsHouse();
  const color = house ? (S.project.houseColor || "#7B2FD1") : (S.paint.color || "#1b1410");
  const colorEl = $("#houseColor");
  const hexEl = $("#houseColorHex");
  if (colorEl) colorEl.value = color;
  if (hexEl) hexEl.value = color.toUpperCase();
  const fixedPalette = !!(S.project.palette && S.project.palette.fixed);
  const paintLayers = S.texturesData?.layers || layerListForProject();
  if (colorEl) colorEl.disabled = !paintLayers.length || (house && fixedPalette);
  if (hexEl) hexEl.disabled = !paintLayers.length || (house && fixedPalette);
  const title = $("#layerColorTitle");
  if (title) title.textContent = house ? "所属色" : (S.paint.state === "light" ? "轻损颜色" : "重损颜色");
  const note = $("#layerColorNote");
  if (note) note.textContent = house
    ? "直接修改色块或输入 #RRGGBB；修改后自动重建色盘 16–31。"
    : "当前颜色用于手绘染黑、弹孔等；不会修改自动载入的 Diff 源图。";
  const edit = $("#btnEditPalette");
  if (edit) {
    edit.style.display = house ? "" : "none";
    edit.disabled = !house || !!(S.project.palette && S.project.palette.fixed);
  }
  const fixedMode = S.project.palette?.fixedMode || "auto";
  const fixedSelect = $("#paletteFixedMode");
  if (fixedSelect) fixedSelect.value = fixedMode;
  const fixedNote = $("#paletteFixedNote");
  if (fixedNote) {
    fixedNote.textContent = fixedMode === "off"
      ? "已关闭固定 Unit 色盘，可以自定义所属色并重新生成色盘。"
      : (fixedPalette
        ? "当前为固定 Unit 色盘：16–31 固定紫色所属色，所属色控件锁定。"
        : "自动判定当前不需要固定 Unit 色盘，可自定义所属色。");
  }
  const m3Row = $("#m3HouseChannelRow");
  const m3Note = $("#m3HouseNote");
  const m3 = house && S.project.sourceKind === "m3";
  if (m3Row) m3Row.style.display = m3 ? "" : "none";
  if (m3Note) m3Note.style.display = m3 ? "" : "none";
  const blend = $("#houseBlend");
  if (blend) blend.disabled = !house;
  const paintRow = $("#paintColorRow");
  if (paintRow) paintRow.style.display = "none";
  const paintColor = $("#paintColor");
  if (paintColor) paintColor.value = S.paint.color || "#1b1410";
}
function setPaintPickerColor(value) {
  if (!S.project) return;
  const v = String(value || "").trim().toUpperCase();
  if (!/^#[0-9A-F]{6}$/.test(v)) return;
  if (paintLayerIsHouse()) {
    S.project.houseColor = v;
    scheduleProjectSync();
    setTimeout(refreshLive3DTextures, 260);
  } else {
    S.paint.color = v;
  }
  if (S.activeTab === "paint") {
    drawPaintDisplay();
    updatePaintUI();
  } else {
    syncPaintColorControls();
  }
}
function paintBaseUrl(key) {
  const t = (S.texturesData?.textures || []).find(x => x.key === key);
  const v = t?.base_version || S.project?.updatedAt || "";
  return `/api/projects/${S.project.id}/textures/${encodeURIComponent(key)}/base?v=${encodeURIComponent(v)}`;
}
function paintLayerUrl(key, layer) { return `/api/projects/${S.project.id}/textures/${encodeURIComponent(key)}/layer/${encodeURIComponent(layer)}`; }
function paintStateUrl(key, state) { return `/api/projects/${S.project.id}/textures/${encodeURIComponent(key)}/state/${encodeURIComponent(state)}`; }
function loadImageUrl(url) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("无法读取图片"));
    img.src = url.startsWith("data:") ? url : url + (url.includes("?") ? "&" : "?") + "t=" + Date.now();
  });
}
function makeCanvas(w, h, black) {
  const c = document.createElement("canvas");
  c.width = Math.max(1, w); c.height = Math.max(1, h);
  const ctx = c.getContext("2d");
  if (black) { ctx.fillStyle = "#000"; ctx.fillRect(0, 0, c.width, c.height); }
  return c;
}
function canvasImageExists(t, layer) { return !!(t?.layers && t.layers[layer]); }

async function loadPaintTab(force = false) {
  if (!S.project) {
    $("#paintTextureList").innerHTML = `<div class="empty">还没有打开模型。</div>`;
    $("#paintTextureCount").textContent = "";
    $("#paintTextureTitle").textContent = "";
    $("#paintCaption").textContent = "";
    $("#channelList").innerHTML = "";
    return;
  }
  const pid = S.project.id;
  if (!S.texturesData || force) {
    S.texturesData = await api(`/api/projects/${pid}/textures`);
    if (!S.project || S.project.id !== pid) return;
  }
  const textures = S.texturesData.textures || [];
  const allowedLayers = S.texturesData.layers || layerListForProject();
  if (!["normal", "light", "heavy"].includes(S.paint.state)) S.paint.state = "normal";
  if (S.paint.state === "normal" && !allowedLayers.includes("house")) {
    S.paint.state = allowedLayers.includes("light") ? "light" : (allowedLayers.includes("heavy") ? "heavy" : "normal");
  }
  const stateReady = (t, state) => !!t.has_diffuse;
  if (!S.selectedTextureKey || !textures.some(t => t.key === S.selectedTextureKey && stateReady(t, S.paint.state))) {
    const t = textures.find(x => stateReady(x, S.paint.state)) || textures[0];
    S.selectedTextureKey = t ? t.key : null;
    S.paint.layer = "house";
  }
  if (!allowedLayers.includes(S.paint.layer)) S.paint.layer = allowedLayers[0] || "";
  renderPaintTextureList();
  renderPaintStateTabs();
  renderPaintChannelList();
  renderPaintLayerList();
  await loadPaintTextureState();
}

function renderPaintTextureList() {
  const textures = S.texturesData?.textures || [];
  const state = S.paint.state || "normal";
  const stateLabel = { normal: "所属色", light: "轻损", heavy: "重损" }[state] || state;
  $("#paintTextureCount").textContent = `(${textures.length})`;
  if (!textures.length) {
    $("#paintTextureList").innerHTML = S.project?.sourceKind === "m3"
      ? `<div class="empty">SC2 M3 直接使用模型贴图自带的通道作为所属色遮罩，<br>不需要在这里涂抹；到“渲染”页选择“SC2 所属色通道”。</div>`
      : S.project?.sourceKind === "vxl"
      ? `<div class="empty">VXL 没有贴图；颜色来自色盘，16–31 为所属色。</div>`
      : S.project?.sourceKind === "vox"
      ? `<div class="empty">VOX 没有贴图；RGB 颜色会按最近的单位色盘颜色近似映射。</div>`
      : `<div class="empty">没有可渲染贴图。<br>项目里没有 DiffuseTexture。</div>`;
    return;
  }
  $("#paintTextureList").innerHTML = textures.map(t => {
    const sel = t.key === S.selectedTextureKey;
    const info = state === "normal" ? t.damage_diffuse?.normal : t.damage_diffuse?.[state];
    const available = !!t.has_diffuse;
    const thumbUrl = state !== "normal" && info?.exists ? paintStateUrl(t.key, state) : paintBaseUrl(t.key);
    const size = t.size ? `${t.size[0]}×${t.size[1]}` : "无底图";
    const extra = state === "normal"
      ? [t.normal_name ? "Normal" : "", t.spec_name ? "Spec" : "", t.recolor_available ? "Recolor" : ""].filter(Boolean).join(" / ")
      : (info?.exists ? (info.name || "自动 Diff") : "无自动损伤 Diff，从正常图起手绘");
    return `<div class="texture-row ${sel ? "selected" : ""} ${available ? "" : "disabled"}" data-key="${esc(t.key)}">
      ${available ? `<img class="texture-thumb" src="${thumbUrl}" alt="">` : `<div class="texture-thumb"></div>`}
      <div class="texture-meta"><div class="texture-key">${esc(t.key)}</div><div class="texture-desc">${stateLabel}${size ? " · " + size : ""}${extra ? " · " + extra : ""}</div></div>
    </div>`;
  }).join("");
}

function renderPaintStateTabs() {
  const state = S.paint.state || "normal";
  const layers = S.texturesData?.layers || layerListForProject();
  $$("#paintStateTabs [data-paint-state]").forEach(btn => {
    const tabState = btn.dataset.paintState;
    const available = tabState === "normal" ? layers.includes("house") : layers.includes(tabState);
    btn.style.display = available ? "" : "none";
    btn.classList.toggle("active", btn.dataset.paintState === state);
  });
}

function renderPaintChannelList() {
  const el = $("#channelList");
  if (!el) return;
  const tex = paintTexture();
  if (!tex) {
    el.innerHTML = `<div class="empty">选择左侧贴图后显示通道。</div>`;
    return;
  }
  const channels = tex.channels || {};
  const order = tex.manual_channels || ["diffuse", "normal", "spec", "emissive", "recolor"];
  const entries = order.filter(k => channels[k]).map(k => [k, channels[k]]);
  if (!entries.length) {
    el.innerHTML = `<div class="empty">这个贴图没有可识别的通道。</div>`;
    return;
  }
  el.innerHTML = entries.map(([ch, info]) => {
    const name = info.name || "未设置";
    const title = `自动：${info.auto_name || "无"}\n当前：${info.path || "无"}`;
    return `<div class="channel-row">
      <div class="channel-meta" title="${esc(title)}">
        <div class="channel-label">${esc(info.label || ch)}</div>
        <div class="channel-file">${esc(name)} <span class="chip">${info.is_override ? "手动" : "自动"}</span></div>
      </div>
      <div class="channel-actions">
        <button type="button" class="btn small" data-channel-pick="${esc(ch)}">${info.is_override ? "更换" : "选择"}</button>
        ${info.is_override ? `<button type="button" class="btn small" data-channel-auto="${esc(ch)}">恢复自动</button>` : ""}
      </div>
    </div>`;
  }).join("");
}

function renderPaintLayerList() {
  if (!$("#layerList")) return;
  const allLayers = S.texturesData?.layers || layerListForProject();
  const state = S.paint.state || "normal";
  const layers = state === "normal"
    ? allLayers.filter(layer => layer === "house")
    : allLayers.filter(layer => layer === state);
  const labels = S.texturesData?.labels || LAYER_LABELS;
  const tex = paintTexture();
  $("#layerList").innerHTML = layers.map(layer => {
    const active = S.paint.layer === layer;
    const exists = !!tex?.layers?.[layer];
    const sw = layer === "house" ? S.project.houseColor : (layer === "light" || layer === "empty_damaged" ? "#a07864" : "#6e594c");
    const status = layer === "house"
      ? (exists ? "已有所属色遮罩" : "尚未绘制")
      : (exists ? "已有手绘损伤层" : "未手绘，渲染使用自动 Diff（无则用正常图）");
    return `<div class="layer-row ${active ? "active" : ""}" data-layer="${layer}">
      <div class="layer-swatch" style="background:${sw}"></div>
      <div><div class="layer-name">${esc(labels[layer] || LAYER_LABELS[layer] || layer)}</div><div class="layer-desc">${status}</div></div>
    </div>`;
  }).join("");
}

async function loadPaintTextureState() {
  const tex = paintTexture();
  const pid = S.project?.id;
  if (!tex || !tex.has_diffuse) {
    S.paint.baseCanvas = null;
    $("#paintTextureTitle").textContent = "";
    $("#paintCaption").textContent = tex ? "这张贴图没有可用的 DiffuseTexture。" : "请选择左侧贴图。";
    updatePaintUI();
    return;
  }
  const state = ["normal", "light", "heavy"].includes(S.paint.state) ? S.paint.state : "normal";
  S.paint.state = state;
  const allowed = S.texturesData?.layers || layerListForProject();
  if (!allowed.length) {
    S.paint.baseImg = null;
    S.paint.baseCanvas = null;
    S.paint.houseCanvas = null;
    S.paint.layerCanvas = null;
    S.paint.layer = "";
    $("#paintTextureTitle").textContent = tex.key || "";
    $("#paintCaption").textContent = "当前模型已关闭所属色绘制；仍可在材质通道中替换贴图。";
    updatePaintUI();
    return;
  }
  const layer = state === "normal" ? "house" : state;
  S.paint.layer = layer;
  if (!allowed.includes(S.paint.layer)) S.paint.layer = allowed[0] || "house";
  try {
    const stateInfo = state === "normal" ? null : tex.damage_diffuse?.[state];
    const baseUrl = state !== "normal" && stateInfo?.exists
      ? paintStateUrl(tex.key, state)
      : paintBaseUrl(tex.key);
    const baseImg = await loadImageUrl(baseUrl);
    const baseCanvas = makeCanvas(baseImg.naturalWidth, baseImg.naturalHeight, false);
    baseCanvas.getContext("2d").drawImage(baseImg, 0, 0);
    const w = baseCanvas.width, h = baseCanvas.height;
    let houseCanvas = null;
    let layerCanvas = null;
    if (state === "normal") {
      // House colour is a separate mask layer and is painted only in the
      // normal tab.  Damage tabs never display or write this mask.
      houseCanvas = makeCanvas(w, h, true);
      if (canvasImageExists(tex, "house")) {
        try {
          const img = await loadImageUrl(paintLayerUrl(tex.key, "house"));
          const ctx = houseCanvas.getContext("2d");
          ctx.clearRect(0, 0, w, h);
          ctx.drawImage(img, 0, 0, w, h);
        } catch (e) { /* keep blank */ }
      }
      layerCanvas = houseCanvas;
    } else {
      // Auto-loaded damage diffuse is only the read-only starting base.
      // Painting writes the independent light/heavy layer file.
      layerCanvas = makeCanvas(w, h, false);
      if (canvasImageExists(tex, layer)) {
        try {
          const img = await loadImageUrl(paintLayerUrl(tex.key, layer));
          layerCanvas.getContext("2d").drawImage(img, 0, 0, w, h);
        } catch (e) {
          layerCanvas.getContext("2d").drawImage(baseCanvas, 0, 0);
        }
      } else {
        layerCanvas.getContext("2d").drawImage(baseCanvas, 0, 0);
      }
    }
    if (!S.project || S.project.id !== pid) return;
    S.paint.baseImg = baseImg;
    S.paint.baseCanvas = baseCanvas;
    S.paint.houseCanvas = houseCanvas;
    S.paint.layerCanvas = layerCanvas;
    S.paint.undo = []; S.paint.redo = [];
    S.paint.pointerDown = false; S.paint.lastPoint = null;
    const display = $("#paintCanvas");
    display.width = w; display.height = h;
    S.paint.zoom = Math.min(680, Math.max(320, w * 2)) / w;
    applyPaintZoom();
    if (state === "normal") {
      $("#paintTextureTitle").textContent = tex.key;
      $("#paintCaption").textContent = `贴图 ${w}×${h} · 所属色遮罩 · Ctrl+滚轮缩放 · 切回渲染页查看最终效果`;
    } else {
      const label = state === "light" ? "轻损" : "重损";
      $("#paintTextureTitle").textContent = `${tex.key} · ${label}`;
      const auto = stateInfo?.exists ? "自动 Diff 底图（只读）" : "无自动 Diff，使用正常图起手绘";
      $("#paintCaption").textContent = `${w}×${h} · ${auto} · 手绘层：${label} · 切回渲染页查看最终效果`;
    }
    drawPaintDisplay();
    updatePaintUI();
  } catch (e) {
    toast("读取贴图失败：" + e.message, true, 7000);
    S.paint.baseCanvas = null;
    updatePaintUI();
  }
}

function activePaintCanvas() { return S.paint.layer === "house" ? S.paint.houseCanvas : S.paint.layerCanvas; }
function activePaintCtx() {
  const c = activePaintCanvas();
  return c ? c.getContext("2d") : null;
}

function paintLuminosity(r, g, b) { return r * 0.30 + g * 0.59 + b * 0.11; }

function paintHouseColorBlend(r, g, b, hr, hg, hb) {
  const baseLum = paintLuminosity(r, g, b);
  const shift = baseLum - paintLuminosity(hr, hg, hb);
  let rr = hr + shift, gg = hg + shift, bb = hb + shift;
  const lum = baseLum;
  const n = Math.min(rr, gg, bb);
  const x = Math.max(rr, gg, bb);
  if (n < 0) {
    const den = lum - n;
    if (Math.abs(den) > 1e-8) {
      const f = lum / den;
      rr = lum + (rr - lum) * f;
      gg = lum + (gg - lum) * f;
      bb = lum + (bb - lum) * f;
    }
  }
  if (x > 1) {
    const den = x - lum;
    if (Math.abs(den) > 1e-8) {
      const f = (1 - lum) / den;
      rr = lum + (rr - lum) * f;
      gg = lum + (gg - lum) * f;
      bb = lum + (bb - lum) * f;
    }
  }
  return [clamp(rr, 0, 1), clamp(gg, 0, 1), clamp(bb, 0, 1)];
}

function drawPaintDisplay() {
  const display = $("#paintCanvas");
  const ctx = display.getContext("2d");
  const w = display.width, h = display.height;
  ctx.clearRect(0, 0, w, h);
  if (!S.paint.baseCanvas) return;
  if ((S.paint.state || "normal") !== "normal") {
    const layer = S.paint.layerCanvas || S.paint.baseCanvas;
    ctx.drawImage(layer, 0, 0);
    return;
  }
  const src = S.paint.layer === "house" ? S.paint.baseCanvas : S.paint.layerCanvas;
  ctx.drawImage(src, 0, 0);
  if (!S.paint.houseCanvas) return;
  const img = ctx.getImageData(0, 0, w, h);
  const md = S.paint.houseCanvas.getContext("2d").getImageData(0, 0, w, h).data;
  const hc = hexToRgb(S.project?.houseColor || "#7B2FD1");
  const blendMode = S.project?.houseBlend || "multiply";
  const d = img.data;
  for (let i = 0, j = 0; i < d.length; i += 4, j += 4) {
    const a = md[j] / 255;
    if (a <= 0) continue;
    const br = d[i] / 255, bg = d[i + 1] / 255, bb = d[i + 2] / 255;
    let rr, gg, bb2;
    if (blendMode === "color") {
      [rr, gg, bb2] = paintHouseColorBlend(br, bg, bb, hc[0] / 255, hc[1] / 255, hc[2] / 255);
    } else {
      rr = br * hc[0] / 255;
      gg = bg * hc[1] / 255;
      bb2 = bb * hc[2] / 255;
    }
    d[i] = Math.round(clamp(d[i] * (1 - a) + rr * 255 * a, 0, 255));
    d[i + 1] = Math.round(clamp(d[i + 1] * (1 - a) + gg * 255 * a, 0, 255));
    d[i + 2] = Math.round(clamp(d[i + 2] * (1 - a) + bb2 * 255 * a, 0, 255));
  }
  ctx.putImageData(img, 0, 0);
}

function applyPaintZoom() {
  const c = $("#paintCanvas");
  if (!c || !S.paint.baseCanvas) return;
  const z = clamp(Number(S.paint.zoom) || 1, 0.1, 16);
  S.paint.zoom = z;
  c.style.maxWidth = "none";
  c.style.maxHeight = "none";
  c.style.width = Math.max(1, Math.round(c.width * z)) + "px";
  c.style.height = Math.max(1, Math.round(c.height * z)) + "px";
  const label = $("#paintZoomVal");
  if (label) label.textContent = Math.round(z * 100) + "%";
}

function setPaintZoom(z, keepCenter = true) {
  const c = $("#paintCanvas");
  const stage = $("#paintStage");
  if (!c || !stage || !S.paint.baseCanvas) return;
  const oldW = c.getBoundingClientRect().width || 1;
  const oldH = c.getBoundingClientRect().height || 1;
  let cx = 0.5, cy = 0.5;
  if (keepCenter) {
    cx = (stage.scrollLeft + stage.clientWidth / 2) / oldW;
    cy = (stage.scrollTop + stage.clientHeight / 2) / oldH;
  }
  S.paint.zoom = clamp(Number(z) || 1, 0.1, 16);
  applyPaintZoom();
  if (keepCenter) {
    const newW = c.getBoundingClientRect().width || 1;
    const newH = c.getBoundingClientRect().height || 1;
    stage.scrollLeft = Math.max(0, cx * newW - stage.clientWidth / 2);
    stage.scrollTop = Math.max(0, cy * newH - stage.clientHeight / 2);
  }
}

function fitPaintZoom() {
  const c = $("#paintCanvas");
  const stage = $("#paintStage");
  if (!c || !stage || !S.paint.baseCanvas) return;
  const availW = Math.max(80, stage.clientWidth - 32);
  const availH = Math.max(80, stage.clientHeight - 32);
  const z = Math.min(availW / c.width, availH / c.height);
  setPaintZoom(z, false);
  stage.scrollLeft = 0;
  stage.scrollTop = 0;
}

function updatePaintUI() {
  const layers = S.texturesData?.layers || layerListForProject();
  const labels = S.texturesData?.labels || LAYER_LABELS;
  const tex = paintTexture();
  const layer = S.paint.layer;
  const state = S.paint.state || "normal";
  const stateName = { normal: "所属色", light: "轻损", heavy: "重损" }[state] || state;
  $("#paintLayerNote").textContent = `${stateName} · 自动 Diff 只读，手绘层独立保存`;
  $("#paintInfoBox").innerHTML = tex
    ? `<b>${esc(tex.key)}</b><br>底色：${tex.size ? tex.size[0] + "×" + tex.size[1] : "无"}<br>Normal：${tex.normal_name ? esc(tex.normal_name) : "无"}<br>Spec：${tex.spec_name ? esc(tex.spec_name) : "无"}<br>RecolorTexture：${tex.recolor_available ? esc(tex.recolor_name) : "无"}<br>所属色基准：${esc(S.project?.houseColor || "")}`
    : "请选择一张贴图。";
  const recolor = $("#btnRecolor");
  const houseState = state === "normal" && (S.texturesData?.layers || layerListForProject()).includes("house");
  if (recolor) {
    recolor.disabled = !houseState || !(tex && tex.recolor_available);
    recolor.title = !houseState
    ? "所属色只在“所属色”标签单独绘制，和损伤贴图分开"
      : (tex && tex.recolor_available ? "用真实 RecolorTexture 的 alpha 预填所属色遮罩" : "当前贴图没有可用的真实 RecolorTexture");
  }
  const note = $("#recolorNote");
  if (note) note.textContent = !houseState
    ? "当前为损伤贴图标签；所属色遮罩请切回“所属色”标签单独绘制。"
    : (tex && tex.recolor_available
      ? `找到 ${tex.recolor_name}，可一键预填。`
      : "RA3 无真实 RecolorTexture；C&C3 / WTF 可用。请手绘。");
  const paintColorRow = $("#paintColorRow");
  if (paintColorRow) paintColorRow.style.display = "none";
  $("#paintColor").value = S.paint.color;
  const blendSelect = $("#houseBlend");
  if (blendSelect) {
    blendSelect.value = S.project?.houseBlend || "multiply";
    blendSelect.disabled = !houseState;
  }
  $("#toolBrush").classList.toggle("active", S.paint.tool === "brush");
  $("#toolEraser").classList.toggle("active", S.paint.tool === "eraser");
  $("#toolFill").classList.toggle("active", S.paint.tool === "fill");
  $("#toolUndo").disabled = S.paint.undo.length === 0;
  $("#toolRedo").disabled = S.paint.redo.length === 0;
  $("#brushSize").value = S.paint.brushSize;
  $("#brushSizeVal").textContent = S.paint.brushSize + " px";
  const kind = buildingKind();
  const hint = $("#paintHintBox");
  if (S.project?.assetType === "building") {
    hint.innerHTML = `<b>建筑绘制说明</b><br>· 三个标签：所属色 / 轻损 / 重损；自动 Diff 只读展示，手绘层独立保存。<br>· 所属色标签只画所属色遮罩；轻损/重损标签画损伤层，可染黑、画弹孔等。<br>· 有些游戏没有破损贴图：轻损/重损标签会从正常图起手绘；有自动 Diff 时只作为只读底图。<br>· ${kind === "garrison" ? "可进驻建筑：0 空健康 / 1 空受损 / 2 进驻健康 / 3 进驻受损；4–7 为对应影子。" : "普通建筑：0 正常 / 1 轻损 / 2 重损；3–5 为对应影子。"}<br>· 影子形状默认复用正常/受损几何，不单独绘制。`;
  } else {
    hint.innerHTML = `<b>绘制说明</b><br>· 画笔只写当前图层；切回渲染页会用同一份遮罩重新渲染。<br>· 所属色按“正片叠底”或“颜色”模式改色，下层纹理保持原样。<br>· 坦克/飞行器/步兵只有所属色遮罩；受损由建筑图层处理。<br>· RA3 没有可用的 RecolorTexture，请手绘所属色区域；C&amp;C3 / WTF 可一键预填。`;
  }
  $("#frameMapBox").innerHTML = S.project?.assetType === "building"
    ? BUILDING_FRAMES[kind].map(f => `<div class="frame-list-row"><b>${f[0]}</b><span>${f[1]}</span></div>`).join("") +
      `<div class="panel-note">“输出当前建筑 SHP”只输出当前方向：3 帧模型 + 3 帧影子，合成一个 SHP。</div>`
    : `<div class="panel-note">坦克/飞行器/步兵单文件：所有动作的普通帧在前，影子帧在最后。<br>动作 → 方向 → 时间帧。所属色索引固定 16–31。</div>`;
  // layer list active state and existence text can change after saves.
  renderPaintLayerList();
  syncPaintColorControls();
}

function currentPaintTexture() { return paintTexture(); }
async function selectTexture(key) {
  if (!(S.texturesData?.textures || []).some(t => t.key === key)) return;
  S.selectedTextureKey = key;
  S.paint.layer = (S.paint.state || "normal") === "normal" ? "house" : S.paint.state;
  renderPaintTextureList();
  renderPaintChannelList();
  renderPaintLayerList();
  await loadPaintTextureState();
}
async function updateTextureChannel(channel, path) {
  const tex = paintTexture();
  if (!tex || !S.project) return;
  await api(`/api/projects/${S.project.id}/textures/${encodeURIComponent(tex.key)}/channels/${encodeURIComponent(channel)}`,
    "PUT", { path: path || "" });
  S.texturesData = null;
  await loadPaintTab(true);
  toast(path ? "通道已更新" : "已恢复自动通道");
}
async function showTextureFileBrowser(channel) {
  const tex = paintTexture();
  if (!tex || !S.project) return;
  try {
    const res = await api(
      `/api/projects/${S.project.id}/textures/${encodeURIComponent(tex.key)}/channels/${encodeURIComponent(channel)}/pick`,
      "POST", {},
    );
    if (res.path) await updateTextureChannel(channel, res.path);
    return;
  } catch (e) {
    toast("打开系统文件选择框失败：" + e.message, true, 8000);
    return;
  }
  const info = (tex.channels || {})[channel] || {};
  let start = "";
  if (info.override_path) {
    const m = String(info.override_path).match(/^(.*)[\\/][^\\/]*$/);
    if (m) start = m[1];
  }
  if (!start) start = S.project.sourceDir || "";
  openModal(`选择${info.label || channel}贴图`, `<div id="texFileBrowser"><div class="empty">读取目录…</div></div>`);
  const container = $("#texFileBrowser");
  let currentRes = null;
  async function load(path) {
    container.innerHTML = `<div class="empty">读取目录…</div>`;
    let res;
    try {
      res = await api("/api/fs/list" + (path ? "?path=" + encodeURIComponent(path) : ""));
    } catch (e) {
      container.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
      return;
    }
    currentRes = res;
    const dirs = res.dirs || [];
    const files = res.files || [];
    const rows = [];
    if (res.parent) rows.push(`<div class="dir-row" data-path="${esc(res.parent)}"><span class="dir-icon">⬆</span><span>上级目录</span></div>`);
    rows.push(...dirs.map(d => `<div class="dir-row" data-path="${esc(d.path)}"><span class="dir-icon">📁</span><span>${esc(d.name)}</span></div>`));
    rows.push(...files.map(f => {
      const size = f.size ? `${Math.max(1, Math.round(f.size / 1024))} KB` : "";
      return `<div class="dir-row tex-file-row" data-file="${esc(f.path)}"><span class="dir-icon">🖼</span><span>${esc(f.name)}</span><span class="muted small">${esc(size)}</span></div>`;
    }));
    if (!dirs.length && !files.length) rows.push(`<div class="empty">这里没有子目录或可用图片。</div>`);
    const quick = [
      S.project.sourceDir ? `<button type="button" class="btn small tex-goto" data-path="${esc(S.project.sourceDir)}">源目录</button>` : "",
      S.project.workDir ? `<button type="button" class="btn small tex-goto" data-path="${esc(S.project.workDir)}">工作副本</button>` : "",
    ].join("");
    container.innerHTML = `
      <div class="form-row" style="margin-bottom:8px">
        <button type="button" class="btn small" id="btnTexUp">上级</button>
        <input id="texBrowserPath" class="path-input" value="${esc(res.path || "")}" spellcheck="false">
        <button type="button" class="btn small" id="btnTexGo">转到</button>
      </div>
      <div class="form-row" style="margin-bottom:8px">${quick}
        ${info.is_override ? `<button type="button" class="btn small" id="btnTexAuto">清除手动选择</button>` : ""}
      </div>
      <div class="panel-note">点击图片文件即设为该通道当前素材；自动识别仍可恢复。</div>
      <div class="tex-file-rows">${rows.join("")}</div>`;
    container.querySelectorAll("[data-path]").forEach(el => {
      el.addEventListener("click", () => load(el.dataset.path));
    });
    container.querySelectorAll(".tex-file-row").forEach(el => {
      el.addEventListener("click", async () => {
        closeModal();
        try {
          await updateTextureChannel(channel, el.dataset.file);
        } catch (e) {
          toast(e.message, true, 7000);
        }
      });
    });
    $("#btnTexUp").onclick = () => { if (res.parent) load(res.parent); };
    $("#btnTexGo").onclick = () => load($("#texBrowserPath").value.trim());
    $("#texBrowserPath").addEventListener("keydown", e => {
      if (e.key === "Enter") load(e.target.value.trim());
    });
    const auto = $("#btnTexAuto");
    if (auto) auto.onclick = async () => {
      closeModal();
      try { await updateTextureChannel(channel, ""); } catch (e) { toast(e.message, true, 7000); }
    };
  }
  await load(start);
}
async function selectPaintLayer(layer) {
  if (!(S.texturesData?.layers || []).includes(layer)) return;
  S.paint.layer = layer;
  renderPaintLayerList();
  await loadPaintTextureState();
}
function setPaintTool(tool) {
  S.paint.tool = tool;
  updatePaintUI();
}
function setPaintColor(hex) {
  S.paint.color = hex;
  const el = $("#paintColor");
  if (el) el.value = hex;
}
function brushRadius() { return Math.max(1, Number(S.paint.brushSize) / 2); }

function pushUndo() {
  const c = activePaintCanvas();
  if (!c) return;
  S.paint.undo.push(c.toDataURL("image/png"));
  if (S.paint.undo.length > 24) S.paint.undo.shift();
  S.paint.redo = [];
}
async function restorePaintSnapshot(dataUrl) {
  const img = await loadImageUrl(dataUrl);
  const c = activePaintCanvas();
  if (!c) return;
  const ctx = c.getContext("2d");
  ctx.clearRect(0, 0, c.width, c.height);
  ctx.drawImage(img, 0, 0, c.width, c.height);
}
async function undoPaint() {
  if (!S.paint.undo.length) return;
  const c = activePaintCanvas(); if (!c) return;
  S.paint.redo.push(c.toDataURL("image/png"));
  const snap = S.paint.undo.pop();
  await restorePaintSnapshot(snap);
  drawPaintDisplay();
  updatePaintUI();
  savePaintLayer();
}
async function redoPaint() {
  if (!S.paint.redo.length) return;
  const c = activePaintCanvas(); if (!c) return;
  S.paint.undo.push(c.toDataURL("image/png"));
  const snap = S.paint.redo.pop();
  await restorePaintSnapshot(snap);
  drawPaintDisplay();
  updatePaintUI();
  savePaintLayer();
}

function paintPointFromEvent(e) {
  const c = $("#paintCanvas");
  const r = c.getBoundingClientRect();
  return { x: (e.clientX - r.left) * c.width / r.width, y: (e.clientY - r.top) * c.height / r.height };
}
function restoreBaseCircle(ctx, x, y, radius) {
  if (!S.paint.baseCanvas) return;
  ctx.save();
  ctx.beginPath(); ctx.arc(x, y, radius, 0, Math.PI * 2); ctx.clip();
  ctx.drawImage(S.paint.baseCanvas, 0, 0);
  ctx.restore();
}
function paintHouseDot(ctx, x, y, eraser) {
  const r = brushRadius();
  ctx.fillStyle = eraser ? "#000" : "#fff";
  ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2); ctx.fill();
}
function paintHouseLine(ctx, x0, y0, x1, y1, eraser) {
  ctx.strokeStyle = eraser ? "#000" : "#fff";
  ctx.lineWidth = Math.max(1, S.paint.brushSize);
  ctx.lineCap = "round"; ctx.lineJoin = "round";
  ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1, y1); ctx.stroke();
}
function paintDamageDot(ctx, x, y, eraser) {
  const r = brushRadius();
  if (eraser) restoreBaseCircle(ctx, x, y, r);
  else {
    ctx.fillStyle = S.paint.color;
    ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2); ctx.fill();
  }
}
function paintDamageLine(ctx, x0, y0, x1, y1, eraser) {
  if (eraser) {
    const dist = Math.hypot(x1 - x0, y1 - y0);
    const steps = Math.max(1, Math.ceil(dist / Math.max(1, S.paint.brushSize / 4)));
    for (let i = 0; i <= steps; i++) {
      restoreBaseCircle(ctx, x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps, brushRadius());
    }
  } else {
    ctx.strokeStyle = S.paint.color;
    ctx.lineWidth = Math.max(1, S.paint.brushSize);
    ctx.lineCap = "round"; ctx.lineJoin = "round";
    ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1, y1); ctx.stroke();
  }
}
function paintDot(x, y, eraser) {
  const ctx = activePaintCtx(); if (!ctx) return;
  if (S.paint.layer === "house") paintHouseDot(ctx, x, y, eraser);
  else paintDamageDot(ctx, x, y, eraser);
  drawPaintDisplay();
}
function paintLine(x0, y0, x1, y1, eraser) {
  const ctx = activePaintCtx(); if (!ctx) return;
  if (S.paint.layer === "house") paintHouseLine(ctx, x0, y0, x1, y1, eraser);
  else paintDamageLine(ctx, x0, y0, x1, y1, eraser);
  drawPaintDisplay();
}

function floodFillAt(x, y) {
  const c = activePaintCanvas(); if (!c) return;
  x = Math.floor(clamp(x, 0, c.width - 1)); y = Math.floor(clamp(y, 0, c.height - 1));
  const ctx = c.getContext("2d");
  const img = ctx.getImageData(0, 0, c.width, c.height);
  const d = img.data, W = c.width, H = c.height;
  const idx0 = (y * W + x) * 4;
  const target = [d[idx0], d[idx0 + 1], d[idx0 + 2], d[idx0 + 3]];
  const isHouse = S.paint.layer === "house";
  const fillRGB = isHouse ? [255, 255, 255] : hexToRgb(S.paint.color);
  const fillA = 255;
  const tol = isHouse ? 16 : 22;
  const same = (i) => {
    if (isHouse) return Math.abs(d[i] - target[0]) <= tol;
    return Math.abs(d[i] - target[0]) <= tol && Math.abs(d[i + 1] - target[1]) <= tol &&
      Math.abs(d[i + 2] - target[2]) <= tol && Math.abs(d[i + 3] - target[3]) <= tol;
  };
  // If the starting pixel already is the fill colour, nothing to do.
  if (!isHouse && target[0] === fillRGB[0] && target[1] === fillRGB[1] && target[2] === fillRGB[2] && target[3] === 255) return;
  if (isHouse && target[0] >= 240) return;
  pushUndo();
  const stack = [[x, y]];
  const seen = new Uint8Array(W * H);
  while (stack.length) {
    const [px, py] = stack.pop();
    const p = py * W + px;
    if (seen[p]) continue;
    seen[p] = 1;
    const i = p * 4;
    if (!same(i)) continue;
    d[i] = fillRGB[0]; d[i + 1] = fillRGB[1]; d[i + 2] = fillRGB[2]; d[i + 3] = fillA;
    if (px > 0) stack.push([px - 1, py]);
    if (px < W - 1) stack.push([px + 1, py]);
    if (py > 0) stack.push([px, py - 1]);
    if (py < H - 1) stack.push([px, py + 1]);
  }
  ctx.putImageData(img, 0, 0);
  drawPaintDisplay();
  updatePaintUI();
  savePaintLayer();
}

function clearPaintLayer() {
  const c = activePaintCanvas(); if (!c) return;
  pushUndo();
  const ctx = c.getContext("2d");
  if (S.paint.layer === "house") {
    ctx.fillStyle = "#000"; ctx.fillRect(0, 0, c.width, c.height);
  } else if (S.paint.baseCanvas) {
    ctx.clearRect(0, 0, c.width, c.height);
    ctx.drawImage(S.paint.baseCanvas, 0, 0);
  }
  drawPaintDisplay();
  updatePaintUI();
  savePaintLayer();
  toast("当前图层已清除");
}

function savePaintLayer() {
  if (!S.project || !S.selectedTextureKey) return;
  const c = activePaintCanvas(); if (!c) return;
  const tex = paintTexture(); if (!tex) return;
  const layer = S.paint.layer;
  const pid = S.project.id, key = S.selectedTextureKey;
  const data = c.toDataURL("image/png");
  api(`/api/projects/${pid}/textures/${encodeURIComponent(key)}/layer/${encodeURIComponent(layer)}`, "PUT", { image: data })
    .then(() => {
      if (!S.project || S.project.id !== pid) return;
      if (tex.layers) tex.layers[layer] = true;
      S.previewDirty = true;
      const cap = $("#paintCaption");
      if (cap) cap.textContent = `已保存 ${key} / ${LAYER_LABELS[layer] || layer} · 切回渲染页可见最终效果`;
      updatePaintUI();
      refreshLive3DTextures();
    })
    .catch(e => toast("保存遮罩失败：" + e.message, true, 8000));
}

async function importMaskFile(file) {
  if (!file) return;
  const c = activePaintCanvas(); if (!c) return;
  try {
    const dataUrl = await new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => resolve(fr.result);
      fr.onerror = () => reject(new Error("读取文件失败"));
      fr.readAsDataURL(file);
    });
    const img = await loadImageUrl(dataUrl);
    pushUndo();
    if (S.paint.layer === "house") {
      const tmp = makeCanvas(c.width, c.height, false);
      const tctx = tmp.getContext("2d");
      tctx.drawImage(img, 0, 0, c.width, c.height);
      const src = tctx.getImageData(0, 0, c.width, c.height);
      const out = c.getContext("2d").createImageData(c.width, c.height);
      for (let i = 0; i < src.data.length; i += 4) {
        const v = (src.data[i] * 0.299 + src.data[i + 1] * 0.587 + src.data[i + 2] * 0.114);
        out.data[i] = out.data[i + 1] = out.data[i + 2] = v; out.data[i + 3] = 255;
      }
      c.getContext("2d").putImageData(out, 0, 0);
    } else {
      const ctx = c.getContext("2d");
      ctx.clearRect(0, 0, c.width, c.height);
      ctx.drawImage(img, 0, 0, c.width, c.height);
    }
    drawPaintDisplay();
    updatePaintUI();
    savePaintLayer();
    toast("遮罩已导入");
  } catch (e) { toast("导入失败：" + e.message, true, 7000); }
}

function exportMask() {
  const c = activePaintCanvas(); if (!c || !S.selectedTextureKey) { toast("没有可导出的图层", true); return; }
  downloadDataUrl(c.toDataURL("image/png"), `${S.selectedTextureKey}_${S.paint.layer}.png`);
}

async function recolorPrefill() {
  const tex = paintTexture(); if (!tex) return;
  if (!tex.recolor_available) { toast("这张贴图没有可用的真实 RecolorTexture", true); return; }
  setBusy(true, "读取 RecolorTexture 并填充所属色遮罩…");
  try {
    await api(`/api/projects/${S.project.id}/textures/${encodeURIComponent(tex.key)}/fill_recolor`, "POST", {});
    const next = await api(`/api/projects/${S.project.id}/textures`);
    S.texturesData = next;
    S.paint.layer = "house";
    renderPaintTextureList();
    renderPaintLayerList();
    await loadPaintTextureState();
    toast("已用 RecolorTexture 预填所属色遮罩");
  } catch (e) { toast("预填失败：" + e.message, true, 8000); }
  finally { setBusy(false); }
}

// ---------------------------------------------------------------------------
// palette tab
// ---------------------------------------------------------------------------
async function enterPaletteTab() {
  if (!S.project) return;
  await flushPendingSave();
  await renderPaletteTab();
}

async function renderPaletteTab() {
  const p = S.project;
  if (!p) { $("#paletteGrid").innerHTML = ""; return; }
  let colors = p.palette?.colors || [];
  if (!Array.isArray(colors) || colors.length !== 256) {
    colors = Array.from({ length: 256 }, (_, i) => i === 0 ? [0, 0, 0] : [128, 128, 128]);
  }
  S.paletteSelected = clamp(intOr(S.paletteSelected, 16), 0, 255);
  const fixedPalette = !!(p.palette && p.palette.fixed);
  ["#btnExtractPalette", "#btnRebuildHouse", "#btnImportPal", "#btnPalColorApply",
   "#palSelectedColor"].forEach(id => {
    const el = $(id); if (el) el.disabled = fixedPalette;
  });
  $("#paletteGrid").innerHTML = colors.map((rgb, i) => {
    const cls = i === 0 ? "i0" : i >= 16 && i <= 31 ? "house" : i >= 240 ? "emissive" : "normal";
    const style = i === 0 ? "" : `style="background:${rgbCss(rgb)}"`;
    return `<button class="pal-cell ${cls} ${i === S.paletteSelected ? "selected" : ""}" data-index="${i}" ${style} title="索引 ${i} · ${rgbCss(rgb)} · ${i === 0 ? "透明" : i >= 16 && i <= 31 ? "所属色" : i >= 240 ? "自发光" : "普通"}"></button>`;
  }).join("");
  updatePaletteSide();
  $("#paletteHouseNote").textContent = `所属色基准：${p.houseColor || p.palette?.houseBase || "—"}；16–31 为 16 级所属色（16 最亮 → 31 最暗）。`;
  $("#paletteExtractNote").textContent = fixedPalette
    ? "带炮塔单位使用固定导入色盘：普通色保持 unit 色盘，16–31 固定紫色所属色；不做取色，也不能取色或导入自定义色盘。"
    : (p.palette?.extracted
      ? "当前色盘来自渲染帧取色（可继续手动编辑）；下次完整导出会用最终帧重新合成普通色。"
      : "当前色盘还是初始状态；完整导出时会用最终渲染帧生成。");
  const renderNote = $("#paletteRenderNote");
  if (renderNote) {
    renderNote.textContent = fixedPalette
      ? "此色盘就是导出 SHP 的固定导入色盘；普通色保持 unit 色盘，所属色固定紫色，避免与 unit 普通色冲突。"
      : ((p.sourceKind === "vxl" || p.sourceKind === "vox")
        ? "此处色盘是 SHP 输出用自定义色盘；VXL 渲染使用设置里的 unit 色盘，不会把 unit 色盘直接写进 SHP。"
        : "");
  }
}

function paletteRangeName(i) {
  if (i === 0) return "0 透明";
  if (i >= 16 && i <= 31) return "16–31 所属色，保留给 house paint";
  if (i >= 240) return "240–255 自发光，保留";
  return "普通可用色（1–15、32–239）";
}
function updatePaletteSide() {
  const p = S.project; if (!p) return;
  const colors = p.palette?.colors || [];
  const i = S.paletteSelected;
  const rgb = colors[i] || [0, 0, 0];
  const hex = rgbToHex(rgb);
  $("#palSelectedIndex").textContent = String(i);
  $("#palSelectedColor").value = hex.toLowerCase();
  $("#palSelectedHex").textContent = hex;
  $("#palSelectedRange").textContent = paletteRangeName(i);
}
function selectPaletteIndex(i) {
  S.paletteSelected = clamp(i, 0, 255);
  $$("#paletteGrid .pal-cell").forEach(el => el.classList.toggle("selected", Number(el.dataset.index) === S.paletteSelected));
  updatePaletteSide();
}
function applyPaletteSelectedColor() {
  if (!S.project) return;
  if (S.project.palette?.fixed) { toast("固定导入色盘不能手动改色", true, 5000); return; }
  const colors = S.project.palette.colors;
  const i = S.paletteSelected;
  colors[i] = hexToRgb($("#palSelectedColor").value);
  const cell = $(`#paletteGrid .pal-cell[data-index="${i}"]`);
  if (cell) { if (i === 0) cell.style.background = ""; else cell.style.background = rgbCss(colors[i]); }
  updatePaletteSide();
  scheduleProjectSync();
}
async function extractPalette() {
  if (!S.project) return;
  if (S.project.palette?.fixed) { toast("带炮塔单位使用固定导入色盘，不能自定义取色", true, 7000); return; }
  setBusy(true, "从待机动作取色（共 8 个方向）…");
  try {
    const res = await api(`/api/projects/${S.project.id}/palette/extract`, "POST", {});
    S.project.palette = res.palette;
    await renderPaletteTab();
    toast(`已提取 ${res.colors.length} 个常用色`);
  } catch (e) { toast("取色失败：" + e.message, true, 9000); }
  finally { setBusy(false); }
}
async function rebuildHouseRamp() {
  if (!S.project) return;
  if (S.project.palette?.fixed) { toast("带炮塔单位所属色固定为紫色", true, 5000); return; }
  setBusy(true, "重建所属色 16–31…");
  try {
    const res = await api(`/api/projects/${S.project.id}/housecolor`, "POST", { houseColor: S.project.houseColor });
    S.project.palette = res.project.palette;
    await renderPaletteTab();
    toast("已用当前所属色重建 16–31");
  } catch (e) { toast("重建失败：" + e.message, true, 7000); }
  finally { setBusy(false); }
}

// ---------------------------------------------------------------------------
// settings / modal / init helpers
// ---------------------------------------------------------------------------
function mappingRowHtml(rule = {}) {
  return `<div class="mapping-row">
    <input class="text" data-field="pattern" placeholder="动画名或名称片段" value="${esc(rule.pattern || "")}" title="动画 ID 或文件名中的匹配串（不区分大小写）" autocomplete="off">
    <span class="mapping-arrow">→</span>
    <input class="text" data-field="action" list="mappingActionList" placeholder="动作名" value="${esc(rule.action || "")}" title="对应的动作类型名；可输入自定义动作名" autocomplete="off">
    <span class="mapping-row-actions">
      <button class="btn small" type="button" data-move="up" title="上移（越靠前优先级越高）">↑</button>
      <button class="btn small" type="button" data-move="down" title="下移">↓</button>
      <button class="btn small" type="button" data-remove title="删除这条规则">×</button>
    </span>
  </div>`;
}

function mappingSectionHtml(asset, label, rules) {
  const rows = (Array.isArray(rules) ? rules : []).map(rule => mappingRowHtml(rule)).join("");
  return `<div class="mapping-section" data-asset="${asset}">
    <div class="mapping-head"><b>${label}</b><span class="spacer"></span><button class="btn small" type="button" data-add>＋ 添加规则</button></div>
    <div class="mapping-columns"><span>动画名</span><span></span><span>动作名</span><span></span></div>
    <div class="mapping-rows">${rows || '<div class="mapping-empty">还没有规则</div>'}</div>
  </div>`;
}

function renderMappingEditor(mapping) {
  const rules = mapping?.rules || {};
  const actions = new Set(ACTION_TYPES);
  for (const asset of ["vehicle", "infantry", "building"]) {
    for (const rule of (rules[asset] || [])) {
      if (rule?.action) actions.add(rule.action);
    }
  }
  const list = $("#mappingActionList");
  if (list) list.innerHTML = [...actions].map(a => `<option value="${esc(a)}"></option>`).join("");
  $("#mappingEditor").innerHTML =
    mappingSectionHtml("vehicle", "坦克（含飞行器）", rules.vehicle) +
    mappingSectionHtml("infantry", "步兵", rules.infantry) +
    '<div class="panel-note">飞行器复用坦克动作映射；建筑当前不参与动作映射，已有建筑规则会原样保留。</div>';
  const ignoreEl = $("#ignoreAnimations");
  if (ignoreEl) {
    ignoreEl.value = (Array.isArray(mapping?.ignoreAnimations) ? mapping.ignoreAnimations : []).join("\n");
  }
}

function markMappingDirty() {
  S.mappingDirty = true;
  const status = $("#mappingStatus");
  if (status) status.textContent = "未保存";
}

function addMappingRow(asset) {
  const section = $(`#mappingEditor .mapping-section[data-asset="${asset}"]`);
  const rows = section?.querySelector(".mapping-rows");
  if (!rows) return;
  rows.querySelector(".mapping-empty")?.remove();
  rows.insertAdjacentHTML("beforeend", mappingRowHtml());
  rows.lastElementChild?.querySelector('[data-field="pattern"]')?.focus();
  markMappingDirty();
}

function collectMappingRules(asset) {
  const section = $(`#mappingEditor .mapping-section[data-asset="${asset}"]`);
  if (!section) return [];
  const rules = [];
  for (const row of section.querySelectorAll(".mapping-row")) {
    const pattern = row.querySelector('[data-field="pattern"]')?.value.trim() || "";
    const action = row.querySelector('[data-field="action"]')?.value.trim() || "";
    if (!pattern && !action) continue;
    if (!pattern || !action) {
      toast("动画名和动作名都要填写", true, 7000);
      return null;
    }
    rules.push({ pattern, action });
  }
  return rules;
}

function pathsFormHtml(prefix, settings) {
  const paths = settings?.paths || {};
  const resolved = paths.resolved || {};
  const parallelWorkers = Number(settings?.render?.parallel_workers || 2);
  const language = settings?.language || "en-US";
  const field = (id, label, value, placeholder, hint) => `
    <div class="form-row">
      <label for="${prefix}${id}">${label}</label>
      <input id="${prefix}${id}" class="text" type="text" spellcheck="false"
             style="flex:1;min-width:320px" value="${esc(value || "")}"
             placeholder="${esc(placeholder || "")}" title="${esc(hint || "")}">
    </div>`;
  return `${field("Blender", "Blender", paths.blender, "请填写 blender.exe 的完整路径", resolved.blender || "")}
    ${field("ImageShaper", "ImageShaper", paths.imageshaper_exe || "bin/ImageShaper/ImageShaper.exe", "bin/ImageShaper/ImageShaper.exe", "已随包内置；通常不用改")}
    ${field("MakeSKN", "MakeSKN", paths.makeskn_exe || "bin/MakeSKN.exe", "bin/MakeSKN.exe", "已随包内置；通常不用改")}
    ${field("M3ToGlb", "M3 转换器", paths.m3_to_glb_exe || "bin/m3-to-glb/m3-to-glb.exe", "bin/m3-to-glb/m3-to-glb.exe", "SC2 M3 → GLB；已随包内置")}
    ${field("M3TextureDir", "SC2 贴图目录", paths.m3_texture_dir || "", "", "可选；留空时从模型目录向上查找 Textures 文件夹")}
    ${field("VxlPalette", "VXL / VOX 色盘文件", paths.vxl_palette || "", "", "VXL 原始色盘；VOX 用它做 RGB 最近色映射。例如 unittem.pal / unitsno.pal")}
    ${field("DataRoot", "数据目录", paths.data_root || "data", "data", "项目、缓存放这里；相对路径按程序目录解析")}
    ${field("OutputRoot", "输出目录", paths.output_root || "output", "output", "SHP、INI、PNG、色盘和 manifest 导出到这里；相对路径按程序目录解析")}
    <div class="form-row">
      <label for="${prefix}ParallelWorkers">并行渲染进程</label>
      <select id="${prefix}ParallelWorkers" class="text" style="flex:1;min-width:160px">
        ${[1,2,3,4,6,8].map(n => `<option value="${n}" ${n === parallelWorkers ? "selected" : ""}>${n}</option>`).join("")}
      </select>
    </div>
    <div class="panel-note">多个 Blender 进程同时用 GPU 渲染不同帧；1 = 关闭并行。默认 2。单帧预览不会因这个设置变快，导出帧序列会并行。</div>
    <div class="form-row">
      <label for="${prefix}Language">${language === "zh-CN" ? "Language" : "切换语言"}</label>
      <select id="${prefix}Language" class="text" style="flex:1;min-width:160px">
        <option value="en-US" ${language === "en-US" ? "selected" : ""}>English</option>
        <option value="zh-CN" ${language === "zh-CN" ? "selected" : ""}>中文</option>
      </select>
    </div>
    <div class="panel-note">ImageShaper、MakeSKN 和 M3 转换器已随包内置；相对路径按程序目录解析。Blender 必须指向已有的 blender.exe。</div>`;
}

function collectPathsForm(prefix) {
  const val = id => ($(`#${prefix}${id}`)?.value || "").trim();
  return {
    blender: val("Blender"),
    makeskn_exe: val("MakeSKN"),
    imageshaper_exe: val("ImageShaper"),
    m3_to_glb_exe: val("M3ToGlb"),
    m3_texture_dir: val("M3TextureDir"),
    vxl_palette: val("VxlPalette"),
    data_root: val("DataRoot") || "data",
    output_root: val("OutputRoot") || "output",
    parallel_workers: Number(val("ParallelWorkers") || 2),
    language: val("Language") || "en-US",
  };
}

async function savePathSettings(prefix, { firstRun = false } = {}) {
  const status = $(firstRun ? "#setupStatus" : "#cfgPathsStatus");
  const payload = collectPathsForm(prefix);
  if (!payload.blender) {
    if (status) status.textContent = "请填写 Blender 可执行文件路径";
    toast("请填写 Blender 可执行文件路径", true, 7000);
    return false;
  }
  if (status) status.textContent = "正在检查路径…";
  try {
    const res = await api("/api/settings/paths", "PUT", payload);
    S.settings = res.settings || S.settings;
    if (res.languageChanged) {
      if (status) status.textContent = "已保存；正在切换界面语言…";
      setTimeout(() => location.reload(), 500);
      return true;
    }
    if (firstRun) {
      S.setupRequired = false;
      const closeBtn = $("#modalClose");
      if (closeBtn) closeBtn.style.display = "";
      closeModal();
      toast("设置已保存");
      return true;
    }
    if (res.dataRootChanged) {
      if (status) status.textContent = "已保存；数据目录已切换，正在重新载入…";
      toast("数据目录已切换，正在重新载入", false, 3000);
      setTimeout(() => location.reload(), 700);
      return true;
    }
    if (status) status.textContent = "已保存；Blender 路径变更时 Worker 会自动重载";
    toast("路径设置已保存");
    return true;
  } catch (e) {
    if (status) status.textContent = "保存失败";
    toast("保存路径失败：" + e.message, true, 9000);
    return false;
  }
}

function openFirstRunSetup() {
  if (!S.settings || S.setupRequired) return;
  S.setupRequired = true;
  openModal("首次启动设置", `
    <div class="setup-box">
      <div class="panel-note">先把运行环境配置好：选择 Blender 可执行文件，确认内置 ImageShaper / MakeSKN / M3 转换器路径、数据目录和输出目录。保存后即可开始扫描模型；以后可在“设置”页修改。</div>
      ${pathsFormHtml("setup", S.settings)}
      <div class="form-row">
        <button class="btn primary" id="setupSave">保存并开始使用</button>
        <span class="muted small" id="setupStatus"></span>
      </div>
    </div>`);
  const closeBtn = $("#modalClose");
  if (closeBtn) closeBtn.style.display = "none";
  const save = $("#setupSave");
  if (save) save.onclick = () => savePathSettings("setup", { firstRun: true });
  $("#setupBlender")?.focus();
}

async function loadSettingsTab(force = false) {
  try {
    const st = await api("/api/settings");
    S.settings = st;
    renderBaseSceneSelect(S.project?.baseScene ?? $("#baseSceneSelect").value);
    if (force || !S.mappingDirty) {
      renderMappingEditor(st.mapping);
      S.mappingDirty = false;
    }
    const paths = st.paths || {};
    const resolved = paths.resolved || {};
    $("#pathsBox").innerHTML = `${pathsFormHtml("cfg", st)}
      <div class="form-row">
        <button class="btn primary" id="cfgSavePaths">保存路径设置</button>
        <span class="muted small" id="cfgPathsStatus"></span>
      </div>
      <hr>
      <div class="panel-note">数据目录当前实际位置：${esc(resolved.data_root || paths.data_root || "data")}<br>输出目录当前实际位置：${esc(resolved.output_root || paths.output_root || "output")}<br>默认超采样：×${st.render?.supersample ?? 2} · Catmull-Rom</div>`;
    const savePaths = $("#cfgSavePaths");
    if (savePaths) savePaths.onclick = () => savePathSettings("cfg");
  } catch (e) { toast("读取设置失败：" + e.message, true, 7000); }
}
async function saveMapping() {
  const vehicle = collectMappingRules("vehicle");
  if (!vehicle) return;
  const infantry = collectMappingRules("infantry");
  if (!infantry) return;
  const ignoreAnimations = ($("#ignoreAnimations")?.value || "")
    .split(/\r?\n/)
    .map(s => s.trim())
    .filter(Boolean);
  const old = S.settings?.mapping || {};
  const oldRules = old.rules || {};
  const data = {
    ...old,
    version: old.version ?? 1,
    ignoreAnimations,
    rules: {
      ...oldRules,
      vehicle,
      infantry,
      building: Array.isArray(oldRules.building) ? oldRules.building : [],
    },
  };
  try {
    const res = await api("/api/settings/mapping", "PUT", data);
    S.settings.mapping = res.mapping;
    S.mappingDirty = false;
    renderMappingEditor(res.mapping);
    renderClipPanel();
    $("#mappingStatus").textContent = "已保存；忽略规则立即重排，动作映射重新扫描后生效";
    toast("已保存；忽略规则立即重排，动作映射重新扫描后生效");
  } catch (e) { toast("保存映射失败：" + e.message, true, 8000); }
}

function niceWorldStep(value) {
  if (!(value > 0)) return 1;
  const exp = Math.floor(Math.log10(value));
  const base = Math.pow(10, exp);
  const f = value / base;
  return (f < 2 ? 1 : f < 5 ? 2 : 5) * base;
}

function topViewTargetLabel() {
  const tv = S.topView;
  if (!tv) return "";
  if (tv.clipUid) {
    const clip = clipByUid(tv.clipUid);
    return `当前动作：${clip ? (clip.actionType || clip.id) : "—"}（覆盖画布平移）`;
  }
  return "当前：项目画布平移";
}

function topViewTargetOffsets(tv) {
  if (tv?.clipUid) {
    const clip = clipByUid(tv.clipUid);
    return { x: intOr(clip?.offsetX, 0), y: intOr(clip?.offsetY, 0) };
  }
  return { x: intOr(S.project?.canvas?.offsetX, 0), y: intOr(S.project?.canvas?.offsetY, 0) };
}

function setTopViewTargetOffsets(tv, x, y) {
  const nx = clamp(Math.round(x), -4096, 4096);
  const ny = clamp(Math.round(y), -4096, 4096);
  if (tv.clipUid) {
    const clip = clipByUid(tv.clipUid);
    if (clip) { clip.offsetX = nx; clip.offsetY = ny; }
  } else if (S.project?.canvas) {
    S.project.canvas.offsetX = nx;
    S.project.canvas.offsetY = ny;
  }
  return { x: nx, y: ny };
}

function updateTopViewReadout() {
  const tv = S.topView;
  if (!tv) return;
  const target = $("#topViewTarget");
  if (target) target.textContent = topViewTargetLabel();
  const off = topViewTargetOffsets(tv);
  const readout = $("#topViewOffsets");
  if (readout) readout.textContent = `偏移 X ${off.x} · Y ${off.y}`;
  updateOffsetReadout();
}

function drawTopViewOverlay() {
  const tv = S.topView;
  const c = $("#topViewOverlay");
  if (!tv || !c || !tv.width || !tv.height) return;
  c.width = tv.width;
  c.height = tv.height;
  const ctx = c.getContext("2d");
  ctx.clearRect(0, 0, tv.width, tv.height);
  if (!(tv.span > 0)) return;
  const cx = tv.width / 2;
  const cy = tv.height / 2;
  const step = niceWorldStep(tv.span / 12);
  const stepPx = step / tv.span * tv.width;
  const base = Math.max(1, Math.round(Math.max(tv.width, tv.height) / 512));
  const drawLines = (color, width) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.beginPath();
    for (let x = cx - Math.ceil(cx / stepPx) * stepPx; x <= tv.width; x += stepPx) {
      ctx.moveTo(x, 0); ctx.lineTo(x, tv.height);
    }
    for (let y = cy - Math.ceil(cy / stepPx) * stepPx; y <= tv.height; y += stepPx) {
      ctx.moveTo(0, y); ctx.lineTo(tv.width, y);
    }
    ctx.stroke();
  };
  drawLines("rgba(0, 0, 0, .32)", base + 2);
  drawLines("rgba(225, 240, 255, .52)", base);

  // Origin cross.
  const arm = Math.max(12, Math.round(Math.min(tv.width, tv.height) * 0.04));
  const cross = (width, color) => {
    ctx.beginPath();
    ctx.moveTo(cx - arm, cy); ctx.lineTo(cx + arm, cy);
    ctx.moveTo(cx, cy - arm); ctx.lineTo(cx, cy + arm);
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.stroke();
  };
  cross(base + 3, "rgba(0, 0, 0, .65)");
  cross(base + 1, "rgba(255, 255, 255, .95)");
  ctx.save();
  const fs = Math.max(12, Math.round(tv.width / 42));
  ctx.font = `${fs}px "Segoe UI", sans-serif`;
  ctx.textAlign = "left";
  ctx.textBaseline = "bottom";
  ctx.lineWidth = Math.max(2, base + 1);
  ctx.strokeStyle = "rgba(0, 0, 0, .65)";
  ctx.fillStyle = "rgba(255, 255, 255, .92)";
  ctx.strokeText("原点", cx + arm * 0.35, cy - arm * 0.35);
  ctx.fillText("原点", cx + arm * 0.35, cy - arm * 0.35);
  ctx.restore();
}

async function loadTopViewImage() {
  const tv = S.topView;
  if (!tv || !S.project) return;
  tv.loadSeq = (tv.loadSeq || 0) + 1;
  const loadSeq = tv.loadSeq;
  const loading = $("#topViewLoading");
  const img = $("#topViewImg");
  const stage = $("#topViewStage");
  if (loading) {
    loading.classList.remove("hidden");
    loading.textContent = "渲染俯视图…";
  }
  if (img) img.style.visibility = "hidden";
  if (stage) stage.style.background = PREVIEW_BACKGROUNDS[S.previewBg] || PREVIEW_BACKGROUNDS.blue;
  try {
    const res = await api(`/api/projects/${S.project.id}/top-view`, "POST", topViewPayload());
    if (S.topView !== tv || tv.loadSeq !== loadSeq) return;
    tv.width = res.width;
    tv.height = res.height;
    tv.span = Number(res.top?.span || 0);
    tv.matrix = res.top?.offset_per_pixel || null;
    tv.loading = false;
    if (stage) stage.style.setProperty("--tv-aspect", `${res.width} / ${res.height}`);
    if (!img) return;
    img.onload = () => {
      if (S.topView !== tv || tv.loadSeq !== loadSeq) return;
      img.style.transform = "translate(0px, 0px)";
      img.style.visibility = "visible";
      tv.imageShift = { x: 0, y: 0 };
      loading?.classList.add("hidden");
      drawTopViewOverlay();
      updateTopViewReadout();
    };
    img.onerror = () => {
      if (loading) {
        loading.classList.remove("hidden");
        loading.textContent = "俯视图图片加载失败";
      }
    };
    img.src = res.image;
  } catch (e) {
    if (S.topView !== tv || tv.loadSeq !== loadSeq) return;
    if (loading) {
      loading.classList.remove("hidden");
      loading.textContent = "俯视图渲染失败：" + e.message;
    }
    toast("俯视图渲染失败：" + e.message, true, 9000);
  }
}

function topViewPayload() {
  const clip = selectedClip();
  return {
    clipUid: clip ? clip.uid : null,
    directionIndex: S.directionIndex,
    sourceFrame: S.sourceFrame,
    houseOn: S.houseOn,
    state: S.buildingState,
  };
}

function bindTopViewEvents() {
  const stage = $("#topViewStage");
  if (!stage) return;
  $("#topViewDone")?.addEventListener("click", closeModal);
  $("#topViewReset")?.addEventListener("click", resetTopView);

  stage.addEventListener("pointerdown", e => {
    const tv = S.topView;
    if (!tv || tv.loading || e.button !== 0 || !e.target.closest("#topViewStage")) return;
    const img = $("#topViewImg");
    if (!img || !img.naturalWidth) return;
    e.preventDefault();
    const off = topViewTargetOffsets(tv);
    tv.drag = {
      pointerId: e.pointerId,
      startX: e.clientX, startY: e.clientY,
      baseX: off.x, baseY: off.y,
      baseShiftX: tv.imageShift?.x || 0,
      baseShiftY: tv.imageShift?.y || 0,
      moved: false,
    };
    stage.classList.add("dragging");
    try { stage.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
  });
  stage.addEventListener("pointermove", e => {
    const tv = S.topView;
    const drag = tv?.drag;
    if (!tv || !drag || drag.pointerId !== e.pointerId) return;
    const dxClient = e.clientX - drag.startX;
    const dyClient = e.clientY - drag.startY;
    if (!dxClient && !dyClient) return;
    drag.moved = true;
    const m = tv.matrix;
    if (Array.isArray(m) && m.length === 2) {
      const scale = tv.width / Math.max(1, stage.clientWidth);
      const dxTop = dxClient * scale;
      const dyTop = dyClient * scale;
      const nox = drag.baseX + m[0][0] * dxTop + m[0][1] * dyTop;
      const noy = drag.baseY + m[1][0] * dxTop + m[1][1] * dyTop;
      setTopViewTargetOffsets(tv, nox, noy);
    }
    tv.imageShift = {
      x: drag.baseShiftX + dxClient,
      y: drag.baseShiftY + dyClient,
    };
    const img = $("#topViewImg");
    if (img) img.style.transform = `translate(${tv.imageShift.x}px, ${tv.imageShift.y}px)`;
    updateTopViewReadout();
    e.preventDefault();
  });
  const finish = e => {
    const tv = S.topView;
    const drag = tv?.drag;
    if (!tv || !drag || (e.pointerId !== undefined && drag.pointerId !== e.pointerId)) return;
    tv.drag = null;
    stage.classList.remove("dragging");
    try { stage.releasePointerCapture(drag.pointerId); } catch (err) { /* ignore */ }
    if (drag.moved) saveSilently();
  };
  stage.addEventListener("pointerup", finish);
  stage.addEventListener("pointercancel", finish);
}

function modelRotationVector() {
  const p = S.project || {};
  return [
    rotationNumber(p.modelRotationX ?? 0),
    rotationNumber(p.modelRotationY ?? 0),
    rotationNumber(p.modelRotationZ ?? 0),
  ];
}

function drawModelRotationCube() {
  const canvas = $("#modelRotCube");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const w = canvas.width, h = canvas.height, cx = w / 2, cy = h / 2;
  ctx.clearRect(0, 0, w, h);
  const [rx, ry, rz] = modelRotationVector().map(v => v * Math.PI / 180);
  const rotate = (x, y, z) => {
    const cx1 = Math.cos(rx), sx1 = Math.sin(rx);
    const cy1 = Math.cos(ry), sy1 = Math.sin(ry);
    const cz1 = Math.cos(rz), sz1 = Math.sin(rz);
    let y1 = y * cx1 - z * sx1;
    let z1 = y * sx1 + z * cx1;
    let x2 = x * cy1 + z1 * sy1;
    let z2 = -x * sy1 + z1 * cy1;
    return [x2 * cz1 - y1 * sz1, x2 * sz1 + y1 * cz1, z2];
  };
  const project = (p, scale = 76) => [cx + p[0] * scale, cy - p[1] * scale];
  const cube = [];
  for (const x of [-1, 1]) for (const y of [-1, 1]) for (const z of [-1, 1]) cube.push(rotate(x, y, z));
  const edges = [[0,1],[0,2],[0,4],[1,3],[1,5],[2,3],[2,6],[3,7],[4,5],[4,6],[5,7],[6,7]];
  ctx.lineWidth = 2;
  ctx.strokeStyle = "#9fb0c4";
  ctx.beginPath();
  for (const [a, b] of edges) {
    const p1 = project(cube[a]), p2 = project(cube[b]);
    ctx.moveTo(p1[0], p1[1]); ctx.lineTo(p2[0], p2[1]);
  }
  ctx.stroke();
  const axes = [
    [rotate(1.65, 0, 0), "#e05a5a", "X"],
    [rotate(0, 1.65, 0), "#45a85a", "Y"],
    [rotate(0, 0, 1.65), "#4f7ee0", "Z"],
  ];
  for (const [p, color, label] of axes) {
    const q = project(p);
    ctx.strokeStyle = color; ctx.lineWidth = 2.5;
    ctx.beginPath(); ctx.moveTo(cx, cy); ctx.lineTo(q[0], q[1]); ctx.stroke();
    ctx.fillStyle = color; ctx.font = "bold 14px sans-serif";
    ctx.fillText(label, q[0] + 5, q[1] - 5);
  }
  ctx.fillStyle = "#334155"; ctx.font = "12px sans-serif";
  ctx.fillText("拖动：X/Y；Shift+拖动：Z；滚轮：Z", 12, h - 12);
}

function updateModelRotationFields() {
  const [x, y, z] = modelRotationVector();
  const values = { X: x, Y: y, Z: z };
  for (const axis of ["X", "Y", "Z"]) {
    const el = $("#modelRot" + axis);
    if (el) el.value = values[axis];
  }
  drawModelRotationCube();
}

function setModelRotation(x, y, z, refresh = true) {
  if (!S.project) return;
  S.project.modelRotationX = rotationNumber(x);
  S.project.modelRotationY = rotationNumber(y);
  S.project.modelRotationZ = rotationNumber(z);
  updateModelRotationFields();
  if (refresh) {
    if (S.saveTimer) {
      clearTimeout(S.saveTimer);
      S.saveTimer = null;
    }
    saveNow(false).then(() => requestPreview("draft", true, true)).catch(() => {});
  } else {
    scheduleProjectSync();
  }
}

function bindModelRotationEvents() {
  const stage = $("#modelRotStage");
  if (!stage) return;
  let drag = null;
  stage.addEventListener("mousedown", e => {
    if (!S.project) return;
    const [x, y, z] = modelRotationVector();
    drag = { x: e.clientX, y: e.clientY, rx: x, ry: y, rz: z };
    e.preventDefault();
  });
  window.addEventListener("mousemove", e => {
    if (!drag || !S.project) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (e.shiftKey) {
      setModelRotation(drag.rx, drag.ry, drag.rz + dx * 0.5, false);
    } else {
      setModelRotation(drag.rx + dy * 0.5, drag.ry + dx * 0.5, drag.rz, false);
    }
  });
  window.addEventListener("mouseup", () => {
    if (drag) {
      drag = null;
      if (S.saveTimer) {
        clearTimeout(S.saveTimer);
        S.saveTimer = null;
      }
      saveNow(false).then(() => requestPreview("draft", true, true)).catch(() => {});
    }
  });
  stage.addEventListener("wheel", e => {
    if (!S.project) return;
    e.preventDefault();
    const [x, y, z] = modelRotationVector();
    setModelRotation(x, y, z + Math.sign(e.deltaY) * 5);
  }, { passive: false });
  for (const axis of ["X", "Y", "Z"]) {
    const el = $("#modelRot" + axis);
    if (el) el.addEventListener("change", () => {
      const [x, y, z] = modelRotationVector();
      const v = Number(el.value) || 0;
      if (axis === "X") setModelRotation(v, y, z);
      else if (axis === "Y") setModelRotation(x, v, z);
      else setModelRotation(x, y, v);
    });
  }
  const reset = $("#modelRotReset");
  if (reset) reset.onclick = () => setModelRotation(0, 0, 0);
  const done = $("#modelRotDone");
  if (done) done.onclick = closeModal;
}

async function showModelRotation() {
  if (!S.project) { toast("还没有打开工程", true); return; }
  openModal("调整模型旋转", `<div class="model-rot-wrap">
    <div class="model-rot-stage" id="modelRotStage">
      <img id="modelRotPreview" alt="模型预览" draggable="false">
      <canvas id="modelRotCube" width="220" height="220"></canvas>
    </div>
    <div class="model-rot-panel">
      <div class="model-rot-axis"><label>X</label><input id="modelRotX" type="number" class="num" min="0" max="359" step="0.1" title="模型 X 轴旋转"></div>
      <div class="model-rot-axis"><label>Y</label><input id="modelRotY" type="number" class="num" min="0" max="359" step="0.1" title="模型 Y 轴旋转"></div>
      <div class="model-rot-axis"><label>Z</label><input id="modelRotZ" type="number" class="num" min="0" max="359" step="0.1" title="模型 Z 轴旋转"></div>
      <div class="model-rot-buttons">
        <button class="btn small" id="modelRotReset">归零</button>
        <button class="btn primary small" id="modelRotDone">完成</button>
      </div>
      <div class="panel-note">这里旋转模型本体，不旋转相机和灯光。拖动方块可用 X/Y 旋转，Shift+拖动或滚轮控制 Z；也可直接输入三个轴的角度。</div>
    </div>
  </div>`);
  updateModelRotationFields();
  bindModelRotationEvents();
  const modalPreview = $("#modelRotPreview");
  if (modalPreview && S.previewDataUrl) modalPreview.src = S.previewDataUrl;
  else requestPreview("draft", true, true);
}

async function openTopView() {
  if (!S.project) { toast("还没有打开工程", true); return; }
  if (S.saveTimer) {
    clearTimeout(S.saveTimer);
    S.saveTimer = null;
  }
  const savePromise = saveNow(false);
  S.panSavePromise = savePromise;
  try { await savePromise; } finally {
    if (S.panSavePromise === savePromise) S.panSavePromise = null;
  }
  if (!S.project) return;
  const clip = selectedClip();
  const targetClip = clip && clip.offsetOverride ? clip : null;
  const seq = ++S.topViewSeq;
  S.topView = {
    seq, clipUid: targetClip?.uid || null,
    loading: true, width: 0, height: 0, span: 0, matrix: null,
    imageShift: { x: 0, y: 0 }, drag: null,
  };
  openModal("调整模型位置", `<div class="topview-wrap">
    <div class="topview-stage" id="topViewStage">
      <img id="topViewImg" alt="模型俯视图" draggable="false">
      <canvas id="topViewOverlay"></canvas>
      <div class="topview-loading" id="topViewLoading">渲染俯视图…</div>
    </div>
    <div class="topview-bar">
      <span class="chip gray" id="topViewTarget"></span>
      <span class="spacer"></span>
      <button class="btn small" id="topViewReset">归零</button>
      <button class="btn primary small" id="topViewDone">完成</button>
    </div>
    <div class="topview-readout"><span id="topViewOffsets"></span><span>中心十字是原点；拖动模型只改变地面 X/Y。</span></div>
    <div class="panel-note">俯视图和正常预览的左右、上下方向一致。拖动时模型图像直接跟随，松手自动保存；关闭后正常预览按新位移刷新。</div>
  </div>`);
  bindTopViewEvents();
  updateTopViewReadout();
  await loadTopViewImage();
}

async function resetTopView() {
  const tv = S.topView;
  if (!tv || !S.project) return;
  tv.drag = null;
  setTopViewTargetOffsets(tv, 0, 0);
  const img = $("#topViewImg");
  if (img) img.style.transform = "translate(0px, 0px)";
  tv.imageShift = { x: 0, y: 0 };
  updateTopViewReadout();
  if (S.saveTimer) {
    clearTimeout(S.saveTimer);
    S.saveTimer = null;
  }
  const savePromise = saveNow(false);
  S.panSavePromise = savePromise;
  try { await savePromise; } finally {
    if (S.panSavePromise === savePromise) S.panSavePromise = null;
  }
  if (S.topView === tv) await loadTopViewImage();
}

function sideViewTargetLabel() {
  const tv = S.sideView;
  if (!tv) return "";
  if (tv.clipUid) {
    const clip = clipByUid(tv.clipUid);
    return `当前动作：${clip ? (clip.actionType || clip.id) : "—"}（覆盖高度）`;
  }
  return "当前：项目离地高度";
}

function sideViewTargetElevation(tv) {
  if (tv?.clipUid) {
    const clip = clipByUid(tv.clipUid);
    return Number(clip?.offsetZ || 0);
  }
  return Number(S.project?.canvas?.offsetZ || 0);
}

function setSideViewTargetElevation(tv, z) {
  const nz = clamp(Number(z) || 0, -4096, 4096);
  const rounded = Math.round(nz * 100) / 100;
  if (tv.clipUid) {
    const clip = clipByUid(tv.clipUid);
    if (clip) clip.offsetZ = rounded;
  } else if (S.project?.canvas) {
    S.project.canvas.offsetZ = rounded;
  }
  return rounded;
}

function updateSideViewReadout() {
  const tv = S.sideView;
  if (!tv) return;
  const target = $("#sideViewTarget");
  if (target) target.textContent = sideViewTargetLabel();
  const z = sideViewTargetElevation(tv);
  const readout = $("#sideViewOffsets");
  if (readout) readout.textContent = `离地高度 Z ${z.toFixed(2)}`;
  updateOffsetReadout();
}

function drawSideViewOverlay() {
  const tv = S.sideView;
  const c = $("#sideViewOverlay");
  if (!tv || !c || !tv.width || !tv.height) return;
  c.width = tv.width;
  c.height = tv.height;
  const ctx = c.getContext("2d");
  ctx.clearRect(0, 0, tv.width, tv.height);
  const gy = Number.isFinite(tv.groundY) ? tv.groundY : tv.height / 2;
  const base = Math.max(1, Math.round(Math.max(tv.width, tv.height) / 512));
  ctx.save();
  ctx.setLineDash([10 * base, 7 * base]);
  ctx.lineWidth = base * 3;
  ctx.strokeStyle = "rgba(0, 0, 0, .78)";
  ctx.beginPath();
  ctx.moveTo(0, gy); ctx.lineTo(tv.width, gy);
  ctx.stroke();
  ctx.lineWidth = base;
  ctx.strokeStyle = "rgba(255, 245, 170, .95)";
  ctx.beginPath();
  ctx.moveTo(0, gy); ctx.lineTo(tv.width, gy);
  ctx.stroke();
  ctx.setLineDash([]);
  const fs = Math.max(12, Math.round(tv.width / 42));
  ctx.font = `${fs}px "Segoe UI", sans-serif`;
  ctx.textAlign = "left";
  ctx.textBaseline = "bottom";
  ctx.lineWidth = Math.max(2, base + 1);
  ctx.strokeStyle = "rgba(0, 0, 0, .75)";
  ctx.fillStyle = "rgba(255, 245, 170, .98)";
  const label = "地面 Z=0";
  ctx.strokeText(label, 10, gy - 8);
  ctx.fillText(label, 10, gy - 8);
  ctx.restore();
}

async function loadSideViewImage() {
  const tv = S.sideView;
  if (!tv || !S.project) return;
  tv.loadSeq = (tv.loadSeq || 0) + 1;
  const loadSeq = tv.loadSeq;
  const loading = $("#sideViewLoading");
  const img = $("#sideViewImg");
  const stage = $("#sideViewStage");
  if (loading) {
    loading.classList.remove("hidden");
    loading.textContent = "渲染侧视图…";
  }
  if (img) img.style.visibility = "hidden";
  if (stage) stage.style.background = PREVIEW_BACKGROUNDS[S.previewBg] || PREVIEW_BACKGROUNDS.blue;
  try {
    const res = await api(`/api/projects/${S.project.id}/side-view`, "POST", topViewPayload());
    if (S.sideView !== tv || tv.loadSeq !== loadSeq) return;
    tv.width = res.width;
    tv.height = res.height;
    tv.worldPerPixel = Number(res.side?.world_per_pixel || 0);
    tv.groundY = Number(res.side?.ground_y || res.height / 2);
    tv.loading = false;
    if (stage) stage.style.setProperty("--tv-aspect", `${res.width} / ${res.height}`);
    if (!img) return;
    img.onload = () => {
      if (S.sideView !== tv || tv.loadSeq !== loadSeq) return;
      img.style.transform = "translate(0px, 0px)";
      img.style.visibility = "visible";
      tv.imageShift = { x: 0, y: 0 };
      loading?.classList.add("hidden");
      drawSideViewOverlay();
      updateSideViewReadout();
    };
    img.onerror = () => {
      if (loading) {
        loading.classList.remove("hidden");
        loading.textContent = "侧视图图片加载失败";
      }
    };
    img.src = res.image;
  } catch (e) {
    if (S.sideView !== tv || tv.loadSeq !== loadSeq) return;
    if (loading) {
      loading.classList.remove("hidden");
      loading.textContent = "侧视图渲染失败：" + e.message;
    }
    toast("侧视图渲染失败：" + e.message, true, 9000);
  }
}

function bindSideViewEvents() {
  const stage = $("#sideViewStage");
  if (!stage) return;
  $("#sideViewDone")?.addEventListener("click", closeModal);
  $("#sideViewReset")?.addEventListener("click", resetSideView);

  stage.addEventListener("pointerdown", e => {
    const tv = S.sideView;
    if (!tv || tv.loading || e.button !== 0 || !e.target.closest("#sideViewStage")) return;
    const img = $("#sideViewImg");
    if (!img || !img.naturalWidth) return;
    e.preventDefault();
    tv.drag = {
      pointerId: e.pointerId,
      startX: e.clientX, startY: e.clientY,
      baseZ: sideViewTargetElevation(tv),
      baseShiftY: tv.imageShift?.y || 0,
      moved: false,
    };
    stage.classList.add("dragging");
    try { stage.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
  });
  stage.addEventListener("pointermove", e => {
    const tv = S.sideView;
    const drag = tv?.drag;
    if (!tv || !drag || drag.pointerId !== e.pointerId) return;
    const dyClient = e.clientY - drag.startY;
    if (!dyClient) return;
    drag.moved = true;
    const scale = tv.width / Math.max(1, stage.clientWidth);
    const dyPx = dyClient * scale;
    setSideViewTargetElevation(tv, drag.baseZ - dyPx * (tv.worldPerPixel || 0));
    tv.imageShift = { x: 0, y: drag.baseShiftY + dyClient };
    const img = $("#sideViewImg");
    if (img) img.style.transform = `translate(0px, ${tv.imageShift.y}px)`;
    updateSideViewReadout();
    e.preventDefault();
  });
  const finish = e => {
    const tv = S.sideView;
    const drag = tv?.drag;
    if (!tv || !drag || (e.pointerId !== undefined && drag.pointerId !== e.pointerId)) return;
    tv.drag = null;
    stage.classList.remove("dragging");
    try { stage.releasePointerCapture(drag.pointerId); } catch (err) { /* ignore */ }
    if (drag.moved) saveSilently();
  };
  stage.addEventListener("pointerup", finish);
  stage.addEventListener("pointercancel", finish);
}

async function openSideView() {
  if (!S.project) { toast("还没有打开工程", true); return; }
  if (S.saveTimer) {
    clearTimeout(S.saveTimer);
    S.saveTimer = null;
  }
  const savePromise = saveNow(false);
  S.panSavePromise = savePromise;
  try { await savePromise; } finally {
    if (S.panSavePromise === savePromise) S.panSavePromise = null;
  }
  if (!S.project) return;
  const clip = selectedClip();
  const targetClip = clip && clip.offsetOverride ? clip : null;
  const seq = ++S.sideViewSeq;
  S.sideView = {
    seq, clipUid: targetClip?.uid || null,
    loading: true, width: 0, height: 0, worldPerPixel: 0, groundY: 0,
    imageShift: { x: 0, y: 0 }, drag: null,
  };
  openModal("调整模型高度（侧视）", `<div class="topview-wrap">
    <div class="topview-stage" id="sideViewStage">
      <img id="sideViewImg" alt="模型侧视图" draggable="false">
      <canvas id="sideViewOverlay"></canvas>
      <div class="topview-loading" id="sideViewLoading">渲染侧视图…</div>
    </div>
    <div class="topview-bar">
      <span class="chip gray" id="sideViewTarget"></span>
      <span class="spacer"></span>
      <button class="btn small" id="sideViewReset">归零</button>
      <button class="btn primary small" id="sideViewDone">完成</button>
    </div>
    <div class="topview-readout"><span id="sideViewOffsets"></span><span>拖动模型只改变离地高度 Z；虚线是地面 Z=0。</span></div>
    <div class="panel-note">侧视图从 +X 方向看，虚线明确标出地面。拖动时模型图像直接跟随，松手自动保存；关闭后正常预览按新高度刷新。</div>
  </div>`);
  bindSideViewEvents();
  updateSideViewReadout();
  await loadSideViewImage();
}

async function resetSideView() {
  const tv = S.sideView;
  if (!tv || !S.project) return;
  tv.drag = null;
  setSideViewTargetElevation(tv, 0);
  const img = $("#sideViewImg");
  if (img) img.style.transform = "translate(0px, 0px)";
  tv.imageShift = { x: 0, y: 0 };
  updateSideViewReadout();
  if (S.saveTimer) {
    clearTimeout(S.saveTimer);
    S.saveTimer = null;
  }
  const savePromise = saveNow(false);
  S.panSavePromise = savePromise;
  try { await savePromise; } finally {
    if (S.panSavePromise === savePromise) S.panSavePromise = null;
  }
  if (S.sideView === tv) await loadSideViewImage();
}

function openModal(title, html) {
  $("#modalTitle").textContent = title;
  $("#modalBody").innerHTML = html;
  const closeBtn = $("#modalClose");
  if (closeBtn) closeBtn.style.display = "";
  $("#modal").classList.remove("hidden");
}
function closeModal() {
  if (S.setupRequired) return;
  const tv = S.topView;
  const sv = S.sideView;
  if (tv) {
    if (tv.drag) {
      tv.drag = null;
      saveSilently();
    }
    S.topView = null;
  }
  if (sv) {
    if (sv.drag) {
      sv.drag = null;
      saveSilently();
    }
    S.sideView = null;
  }
  $("#modal").classList.add("hidden");
  if (tv || sv) {
    _saveChain.catch(() => {}).then(() => {
      if (S.project && !S.topView && !S.sideView) requestPreview("draft", false, true);
    });
  }
}

async function showDirBrowser(startPath) {
  openModal("选择模型目录", `<div id="dirBrowser"><div class="empty">读取目录…</div></div>`);
  const container = $("#dirBrowser");
  async function loadDir(path) {
    container.innerHTML = `<div class="empty">读取目录…</div>`;
    let res;
    try { res = await api("/api/fs/list" + (path ? "?path=" + encodeURIComponent(path) : "")); }
    catch (e) { container.innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
    let html = "";
    if (res.parent) html += `<div class="dir-row" data-path="${esc(res.parent)}"><span class="dir-icon">⬆</span><span>上级目录</span></div>`;
    if (!res.dirs?.length) html += `<div class="empty">这里没有子目录。</div>`;
    html += (res.dirs || []).map(d => `<div class="dir-row" data-path="${esc(d.path)}"><span class="dir-icon">📁</span><span>${esc(d.name)}</span></div>`).join("");
    html += `<div class="form-row" style="margin-top:12px"><button class="btn primary" id="btnChooseDir">选择当前目录</button><span class="muted small">当前：${esc(res.path)}</span></div>`;
    container.innerHTML = html;
    container.dataset.current = res.path;
    $$(".dir-row", container).forEach(el => el.onclick = () => loadDir(el.dataset.path));
    const choose = $("#btnChooseDir", container);
    if (choose) choose.onclick = () => {
      const p = container.dataset.current;
      if (!p) return;
      setSourcePathValue(p);
      closeModal();
      scanProject();
    };
  }
  await loadDir((startPath || $("#sourcePath").value || "").trim());
}

async function showProjects() {
  await flushPendingSave();
  openModal("打开工程", `<div class="empty">读取工程列表…</div>`);
  let res;
  try { res = await api("/api/projects"); }
  catch (e) { $("#modalBody").innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
  const projects = res.projects || [];
  if (!projects.length) { $("#modalBody").innerHTML = `<div class="empty">还没有已保存的工程。<br>先扫描一个模型目录，工程会自动保存。</div>`; return; }
  $("#modalBody").innerHTML = projects.map(p => `<div class="project-row" data-id="${esc(p.id)}">
      <div><span class="strong">${esc(p.name || p.id)}</span> <span class="chip gray">${ASSET_LABELS[p.assetType] || p.assetType || ""}</span></div>
      <div class="pid">${esc(p.id)} · ${esc(p.sourceDir || "")}</div>
    </div>`).join("");
  $$("#modalBody .project-row").forEach(el => el.onclick = async () => {
    const id = el.dataset.id;
    try {
      const r = await api(`/api/projects/${encodeURIComponent(id)}`);
      closeModal();
      setActiveTab("render");
      await setProject(r.project);
      toast("已打开工程：" + r.project.name);
    } catch (e) { toast("打开失败：" + e.message, true, 7000); }
  });
}

async function copySequence() {
  const text = S.sequenceText || $("#sequenceText").textContent || "";
  if (!text) { toast("没有可复制的序列文本", true); return; }
  try { await navigator.clipboard.writeText(text); toast("已复制"); }
  catch (e) {
    const ta = document.createElement("textarea"); ta.value = text; document.body.appendChild(ta); ta.select();
    try { document.execCommand("copy"); toast("已复制"); } catch (err) { toast("复制失败", true); }
    ta.remove();
  }
}

// ---------------------------------------------------------------------------
// events
// ---------------------------------------------------------------------------
function bindEvents() {
  window.addEventListener("live3d-ready", () => syncLive3D());
  $$("#mainTabs .tab-btn").forEach(b => b.addEventListener("click", () => setActiveTab(b.dataset.tab)));
  $("#btnSaveProject").onclick = saveProjectNow;
  $("#btnOpenProject").onclick = showProjects;
  $("#btnAdjustPosition").onclick = openTopView;
  $("#btnAdjustHeight").onclick = openSideView;
  $("#btnAdjustRotation").onclick = showModelRotation;
  $("#btnRescan").onclick = () => scanProject();
  $("#sourcePathPicker").onclick = () => showDirBrowser($("#sourcePath").value);
  $("#sourcePath").addEventListener("keydown", e => {
    if (e.key === "Enter") {
      e.preventDefault();
      scanProject();
    }
  });
  $("#containerSelect").addEventListener("change", async e => {
    const opt = e.target.selectedOptions[0];
    if (!S.project || !opt) return;
    S.scanContainerFile = opt.value;
    S.scanContainerId = opt.dataset.id;
    await scanProject({ containerFile: opt.value, containerId: opt.dataset.id });
  });
  $("#assetTypeGroup").addEventListener("click", async e => {
    const btn = e.target.closest(".seg-btn"); if (!btn) return;
    const type = btn.dataset.type;
    const changed = !S.project || type !== S.project.assetType;
    S.scanAssetType = type;
    renderAssetTypeButtons();
    if (changed) {
      const defScene = defaultBaseSceneForType(type);
      if (defScene) $("#baseSceneSelect").value = defScene;
      if ($("#sourcePath").value.trim()) await scanProject();
    }
  });
  $("#baseSceneSelect").addEventListener("change", e => {
    if (!S.project) return;
    const sid = e.target.value;
    S.project.baseScene = sid;
    scheduleProjectSync();
  });

  // preview toolbar
  $("#optShadow").addEventListener("change", e => {
    S.includeShadow = e.target.checked;
    requestPreview(S.previewQuality === "final" ? "final" : "draft");
  });
  $("#btnRenderFrame").addEventListener("click", renderCurrentFrame);
  $("#btnLive3D").addEventListener("click", () => {
    if (!live3dSupported()) {
      toast("实时 3D 支持 M3 / GLB / W3X", true, 6000);
      return;
    }
    S.live3d.enabled = !S.live3d.enabled;
    syncLive3D(true);
  });
  $("#previewView").addEventListener("change", e => setPreviewView(e.target.value));
  $("#optHouse").addEventListener("change", e => { S.houseOn = e.target.checked; requestPreview(); });
  $("#toggleHouseEnabled").addEventListener("change", async e => {
    if (!S.project) return;
    S.project.houseEnabled = e.target.checked;
    S.houseOn = e.target.checked;
    const optHouse = $("#optHouse");
    if (optHouse) {
      optHouse.checked = S.houseOn;
      optHouse.disabled = !S.project.houseEnabled;
    }
    S.texturesData = null;
    syncRightPanel();
    if (S.activeTab === "paint") await loadPaintTab(true).catch(err => toast(err.message, true, 7000));
    await saveNow();
    requestPreview();
  });
  $("#optGrid").addEventListener("change", e => { S.showGrid = e.target.checked; drawGridOverlay(); });
  $("#previewBg").addEventListener("change", e => { S.previewBg = e.target.value; applyPreviewBackground(); });
  $("#optCenter").addEventListener("change", e => { S.showCenter = e.target.checked; drawGridOverlay(); });
  $("#previewDir").addEventListener("change", e => { S.directionIndex = intOr(e.target.value, 0); requestPreview(); });
  $("#previewPart").addEventListener("change", e => {
    S.previewPart = e.target.value === "turret" ? "turret" : "body";
    S.directionIndex = 0;
    S.previewCache = null;
    rebuildPreviewDirections();
    requestPreview("final", true, true);
  });
  $("#turretModeSelect").addEventListener("change", e => {
    if (!S.project) return;
    S.project.turretMode = e.target.value === "building" ? "building" : "vehicle";
    S.directionIndex = 0;
    if (S.previewPart === "turret") rebuildPreviewDirections();
    saveNow();
  });
  $("#m3AutoSplitTurret").addEventListener("change", async e => {
    if (!S.project) return;
    try {
      const res = await api(`/api/projects/${S.project.id}`, "PATCH", {
        m3AutoSplitTurret: e.target.checked,
      });
      await setProject(res.project);
      toast(e.target.checked ? "已启用 M3 炮塔自动拆分" : "已关闭 M3 炮塔自动拆分，按整体渲染");
    } catch (err) {
      toast("保存自动拆分设置失败：" + err.message, true, 7000);
      e.target.checked = !e.target.checked;
    }
  });
  $("#btnFit").addEventListener("click", () => {
    if (S.live3d.enabled && live3dSupported() && window.Live3D?.fit) {
      window.Live3D.fit();
    }
    const f = $("#previewFrame"); f.classList.remove("actual"); f.classList.add("fit");
    requestAnimationFrame(() => { applyPreviewPan(); drawGridOverlay(); });
  });
  $("#btnActual").addEventListener("click", () => {
    const f = $("#previewFrame"); f.classList.remove("fit"); f.classList.add("actual");
    requestAnimationFrame(() => { applyPreviewPan(); drawGridOverlay(); });
  });
  $("#previewImg").addEventListener("load", () => { applyPreviewPan(); drawGridOverlay(); });
  window.addEventListener("resize", () => { applyPreviewPan(); drawGridOverlay(); });
  bindPreviewPan();

  // right panel
  $("#canvasW").addEventListener("change", () => {
    const p = S.project; if (!p) return;
    const oldW = intOr(p.canvas.width, 512), oldH = intOr(p.canvas.height, 512);
    const w = clamp(intOr($("#canvasW").value, oldW), 16, 2048);
    p.canvas.width = w;
    if (p.canvas.lockRatio !== false) {
      p.canvas.height = clamp(Math.round(w * oldH / Math.max(1, oldW)), 16, 2048);
      $("#canvasH").value = p.canvas.height;
    }
    scheduleProjectSync();
  });
  $("#canvasH").addEventListener("change", () => {
    const p = S.project; if (!p) return;
    const oldW = intOr(p.canvas.width, 512), oldH = intOr(p.canvas.height, 512);
    const h = clamp(intOr($("#canvasH").value, oldH), 16, 2048);
    p.canvas.height = h;
    if (p.canvas.lockRatio !== false) {
      p.canvas.width = clamp(Math.round(h * oldW / Math.max(1, oldH)), 16, 2048);
      $("#canvasW").value = p.canvas.width;
    }
    scheduleProjectSync();
  });
  $("#lockRatio").addEventListener("change", e => { if (S.project) { S.project.canvas.lockRatio = e.target.checked; scheduleProjectSync(); } });
  $("#modelScale").addEventListener("input", e => {
    if (!S.project) return;
    const scale = Number(sliderToModelScale(e.target.value).toFixed(2));
    S.project.canvas.modelScale = scale;
    $("#modelScaleVal").textContent = scale.toFixed(2) + "×";
    scheduleProjectSync();
  });
  $("#sceneDir").addEventListener("change", e => {
    applySceneRotation(e.target.value);
  });
  $("#sceneDirFree").addEventListener("change", e => {
    applySceneRotation(e.target.value);
  });
  $("#btnCenter").addEventListener("click", () => {
    if (!S.project) return;
    const clip = selectedClip();
    if (clip && clip.offsetOverride) {
      clip.offsetX = 0; clip.offsetY = 0;
    } else {
      S.project.canvas.offsetX = 0; S.project.canvas.offsetY = 0;
    }
    applyPreviewPan();
    updateOffsetReadout();
    commitPanChange();
  });
  $("#houseColor").addEventListener("input", e => {
    setPaintPickerColor(e.target.value);
  });
  $("#paletteFixedMode").addEventListener("change", async e => {
    if (!S.project) return;
    try {
      const res = await api(`/api/projects/${S.project.id}/palette-fixed`, "POST", { mode: e.target.value });
      if (res.project) S.project = res.project;
      S.texturesData = null;
      syncRightPanel();
      updatePaintUI();
      renderPaletteTab().catch(() => {});
      refreshLive3DTextures();
      requestPreview();
    } catch (err) {
      toast("设置固定 Unit 色盘失败：" + err.message, true, 7000);
      syncRightPanel();
    }
  });
  $("#houseColorHex").addEventListener("change", e => {
    if (!S.project) return;
    let v = e.target.value.trim();
    if (/^[0-9a-fA-F]{3}$/.test(v)) v = "#" + v.split("").map(c => c + c).join("");
    if (!/^#[0-9a-fA-F]{6}$/.test(v)) {
      toast("颜色要用 #RRGGBB 格式", true);
      e.target.value = (paintLayerIsHouse() ? S.project.houseColor : S.paint.color).toUpperCase();
      return;
    }
    setPaintPickerColor(v);
  });
  $("#m3HouseChannel").addEventListener("change", e => {
    if (!S.project) return;
    S.project.m3HouseChannel = e.target.value;
    scheduleProjectSync();
  });
  $("#toggleVxlSmooth").addEventListener("change", e => {
    if (!S.project) return;
    S.project.vxlSmooth = e.target.checked;
    scheduleProjectSync();
  });
  $("#toggleHd2d").addEventListener("change", e => {
    if (!S.project) return;
    S.project.hd2d = e.target.checked;
    scheduleProjectSync();
  });
  $("#hd2dMode").addEventListener("change", e => {
    if (!S.project) return;
    S.project.hd2dMode = e.target.value === "mesh" ? "mesh" : "post";
    const colorRow = $("#hd2dColorRow");
    if (colorRow) colorRow.style.display = S.project.hd2dMode === "mesh" ? "" : "none";
    const postStyleRow = $("#hd2dPostStyleRow");
    if (postStyleRow) postStyleRow.style.display = S.project.hd2dMode === "post" ? "" : "none";
    scheduleProjectSync();
  });
  $("#hd2dPostStyle").addEventListener("change", e => {
    if (!S.project) return;
    S.project.hd2dPostStyle = ["bil9_50_detail", "detail_enhance", "detail_contrast", "normal_surface"].includes(e.target.value)
      ? e.target.value : "bil9_50_detail";
    scheduleProjectSync();
  });
  $("#hd2dOutlineWidth").addEventListener("change", e => {
    if (!S.project) return;
    S.project.hd2dOutlineWidth = Number(e.target.value) === 2 ? 2 : 1;
    scheduleProjectSync();
  });
  $("#hd2dColorThreshold").addEventListener("input", e => {
    if (!S.project) return;
    S.project.hd2dColorThreshold = Number(e.target.value) || 0;
    $("#hd2dColorThresholdValue").textContent = String(S.project.hd2dColorThreshold);
    scheduleProjectSync();
  });
  $("#btnEditPalette").addEventListener("click", () => setActiveTab("palette"));
  $("#toggleNormal").addEventListener("change", e => { if (S.project) { S.project.materials.normalMap = e.target.checked; scheduleProjectSync(); } });
  $("#toggleSpec").addEventListener("change", e => { if (S.project) { S.project.materials.specMap = e.target.checked; scheduleProjectSync(); } });
  $("#toggleEmissive").addEventListener("change", e => { if (S.project) { S.project.materials.emissive = e.target.checked; scheduleProjectSync(); } });
  $("#btnOpenChannels").addEventListener("click", () => {
    if (!S.project) return;
    setActiveTab("paint");
    setTimeout(() => {
      const el = $("#channelList");
      if (el) el.scrollIntoView({ block: "center", behavior: "smooth" });
    }, 350);
  });
  $("#directionsSelect").addEventListener("change", e => {
    const p = S.project; if (!p) return;
    p.directions = intOr(e.target.value, projectDirectionCount());
    S.directionIndex = 0;
    rebuildPreviewDirections();
    scheduleProjectSync();
  });
  $("#baseName").addEventListener("change", e => {
    if (!S.project) return;
    S.project.output.baseName = e.target.value.trim() || S.project.name;
    e.target.value = S.project.output.baseName;
    scheduleProjectSync();
  });
  $("#outputShadow").addEventListener("change", e => {
    if (!S.project) return;
    S.project.output.includeShadows = e.target.checked;
    scheduleProjectSync();
  });
  $("#btnRenderAll").addEventListener("click", startRenderAll);
  $("#btnExportPreview").addEventListener("click", exportPreviewPng);

  // clip panel (delegated; its inner HTML is rebuilt often)
  $("#clipPanelBody").addEventListener("click", e => {
    const kindBtn = e.target.closest("[data-kind]");
    if (kindBtn) { changeBuildingKind(kindBtn.dataset.kind); return; }
    const stateBtn = e.target.closest("[data-state]");
    if (stateBtn) { selectBuildingState(stateBtn.dataset.state); return; }
    if (e.target.closest("input")) return;
    const row = e.target.closest(".clip-row");
    if (row) selectClip(row.dataset.uid);
  });
  $("#clipPanelBody").addEventListener("change", e => {
    const cb = e.target.closest(".clip-check");
    if (!cb) return;
    const row = cb.closest(".clip-row");
    if (row) onClipCheck(row.dataset.uid, cb.checked);
  });

  // timeline (delegated; rebuilt when the selected clip or its range changes)
  $("#timelinePanel").addEventListener("input", e => {
    if (e.target.id === "tlSlider" && S.project && S.project.assetType !== "building") {
      S.sourceFrame = intOr(e.target.value, S.sourceFrame);
      updateTimelineCurrentLabel();
      requestPreview();
    }
  });
  $("#timelinePanel").addEventListener("change", e => {
    if (["tlAction", "tlEnable", "tlLoop", "tlStart", "tlEnd", "tlOut",
         "tlDirections", "tlRotation", "tlRotationFree", "tlOffsetOverride", "tlSeqDir"].includes(e.target.id)) onTimelineFieldChange(e.target);
  });
  $("#timelinePanel").addEventListener("click", e => {
    if (e.target.id === "tlPlay") togglePlayback();
  });

  // paint
  $("#paintStateTabs").addEventListener("click", e => {
    const btn = e.target.closest("[data-paint-state]");
    if (!btn) return;
    const state = btn.dataset.paintState;
    if (!["normal", "light", "heavy"].includes(state)) return;
    S.paint.state = state;
    S.paint.layer = state === "normal" ? "house" : state;
    renderPaintStateTabs();
    renderPaintTextureList();
    renderPaintChannelList();
    renderPaintLayerList();
    loadPaintTextureState().catch(err => toast(err.message, true, 7000));
  });
  $("#paintTextureList").addEventListener("click", e => {
    const row = e.target.closest(".texture-row");
    if (row) selectTexture(row.dataset.key).catch(err => toast(err.message, true, 7000));
  });
  $("#channelList").addEventListener("click", async e => {
    const pick = e.target.closest("[data-channel-pick]");
    if (pick) {
      await showTextureFileBrowser(pick.dataset.channelPick);
      return;
    }
    const auto = e.target.closest("[data-channel-auto]");
    if (auto) {
      try {
        await updateTextureChannel(auto.dataset.channelAuto, "");
      } catch (err) {
        toast(err.message, true, 7000);
      }
    }
  });
  $("#toolBrush").onclick = () => setPaintTool("brush");
  $("#toolEraser").onclick = () => setPaintTool("eraser");
  $("#toolFill").onclick = () => setPaintTool("fill");
  $("#toolUndo").onclick = () => undoPaint().catch(e => toast(e.message, true, 6000));
  $("#toolRedo").onclick = () => redoPaint().catch(e => toast(e.message, true, 6000));
  $("#brushSize").addEventListener("input", e => {
    S.paint.brushSize = intOr(e.target.value, 24);
    $("#brushSizeVal").textContent = S.paint.brushSize + " px";
  });
  $("#paintColor").addEventListener("input", e => setPaintColor(e.target.value));
  $("#houseBlend").addEventListener("change", e => {
    if (!S.project) return;
    S.project.houseBlend = ["color", "add"].includes(e.target.value) ? e.target.value : "multiply";
    drawPaintDisplay();
    scheduleProjectSync();
  });
  $("#btnPaintZoomIn").onclick = () => setPaintZoom((S.paint.zoom || 1) * 1.25);
  $("#btnPaintZoomOut").onclick = () => setPaintZoom((S.paint.zoom || 1) / 1.25);
  $("#btnPaintZoomFit").onclick = fitPaintZoom;
  $("#btnPaintZoomActual").onclick = () => setPaintZoom(1);
  $("#paintStage").addEventListener("wheel", e => {
    if (!e.ctrlKey || !S.paint.baseCanvas) return;
    e.preventDefault();
    setPaintZoom((S.paint.zoom || 1) * (e.deltaY < 0 ? 1.15 : 1 / 1.15));
  }, { passive: false });
  $("#btnRecolor").onclick = recolorPrefill;
  $("#btnImportMask").onclick = () => $("#maskFileInput").click();
  $("#btnExportMask").onclick = exportMask;
  $("#maskFileInput").addEventListener("change", e => {
    const f = e.target.files && e.target.files[0];
    if (f) importMaskFile(f).catch(err => toast(err.message, true, 6000));
    e.target.value = "";
  });
  $("#btnClearLayer").onclick = clearPaintLayer;
  bindPaintPointerEvents();

  // palette
  $("#paletteGrid").addEventListener("click", e => {
    const cell = e.target.closest(".pal-cell");
    if (cell) selectPaletteIndex(intOr(cell.dataset.index, 0));
  });
  $("#btnPalColorApply").onclick = applyPaletteSelectedColor;
  $("#btnExtractPalette").onclick = extractPalette;
  $("#btnRebuildHouse").onclick = rebuildHouseRamp;
  $("#btnExportPal").onclick = () => {
    if (!S.project) return;
    const a = document.createElement("a");
    a.href = `/api/projects/${S.project.id}/palette/export`;
    a.download = baseName() + ".pal";
    document.body.appendChild(a); a.click(); a.remove();
  };
  $("#btnImportPal").onclick = () => $("#palFileInput").click();
  $("#palFileInput").addEventListener("change", async e => {
    const f = e.target.files && e.target.files[0];
    if (!f || !S.project) { e.target.value = ""; return; }
    if (S.project.palette?.fixed) { toast("带炮塔单位使用固定导入色盘，不能导入自定义色盘", true, 7000); e.target.value = ""; return; }
    try {
      const dataUrl = await new Promise((resolve, reject) => {
        const fr = new FileReader(); fr.onload = () => resolve(fr.result); fr.onerror = () => reject(new Error("读取失败")); fr.readAsDataURL(f);
      });
      const res = await api(`/api/projects/${S.project.id}/palette/import`, "POST", { pal: dataUrl });
      S.project.palette = res.palette;
      await renderPaletteTab();
      toast("已导入 .pal");
    } catch (err) { toast("导入色盘失败：" + err.message, true, 7000); }
    e.target.value = "";
  });

  // sequence
  $("#btnCopySeq").onclick = copySequence;
  $("#btnRefreshSeq").onclick = async () => { await flushPendingSave(); await refreshSequence(); };

  // settings
  $("#mappingEditor").addEventListener("input", e => {
    if (e.target.matches("input[data-field]")) markMappingDirty();
  });
  $("#ignoreAnimations").addEventListener("input", markMappingDirty);
  $("#mappingEditor").addEventListener("click", e => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const section = btn.closest(".mapping-section");
    if (!section) return;
    const asset = section.dataset.asset;
    if (btn.hasAttribute("data-add")) {
      addMappingRow(asset);
      return;
    }
    const row = btn.closest(".mapping-row");
    const rows = section.querySelector(".mapping-rows");
    if (!row || !rows) return;
    if (btn.hasAttribute("data-remove")) {
      row.remove();
      if (!rows.querySelector(".mapping-row")) rows.innerHTML = '<div class="mapping-empty">还没有规则</div>';
      markMappingDirty();
      return;
    }
    if (btn.dataset.move === "up" && row.previousElementSibling) {
      rows.insertBefore(row, row.previousElementSibling);
      markMappingDirty();
    } else if (btn.dataset.move === "down" && row.nextElementSibling) {
      rows.insertBefore(row.nextElementSibling, row);
      markMappingDirty();
    }
  });
  $("#btnSaveMapping").onclick = saveMapping;
  $("#btnReloadMapping").onclick = () => loadSettingsTab(true);

  // modal
  $("#modalClose").onclick = closeModal;
  $("#modal").addEventListener("click", e => { if (e.target.id === "modal") closeModal(); });

  // Ctrl+S saves the project rather than the browser page.
  document.addEventListener("keydown", e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); saveProjectNow(); }
  });
}

function bindPreviewPan() {
  const frame = $("#previewFrame");
  if (!frame) return;
  frame.addEventListener("pointerdown", e => {
    if (S.live3d.enabled && live3dSupported()) return;
    if (e.button !== 0 || !S.project || !S.previewDataUrl) return;
    const img = $("#previewImg");
    if (!img || !img.naturalWidth) return;
    e.preventDefault();
    const off = effectiveCanvasOffset();
    const clip = selectedClip();
    const targetClip = clip && clip.offsetOverride ? clip : null;
    S.panDrag = {
      pointerId: e.pointerId,
      startX: e.clientX, startY: e.clientY,
      baseX: off.x, baseY: off.y,
      clipUid: targetClip ? targetClip.uid : null,
      moved: false,
    };
    frame.classList.add("dragging");
    try { frame.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
  });
  frame.addEventListener("pointermove", e => {
    const drag = S.panDrag;
    if (!drag || drag.pointerId !== e.pointerId) return;
    const dx = e.clientX - drag.startX;
    const dy = e.clientY - drag.startY;
    if (!dx && !dy) return;
    drag.moved = true;
    const img = $("#previewImg");
    const sx = img && img.naturalWidth ? img.naturalWidth / Math.max(1, img.clientWidth) : 1;
    const sy = img && img.naturalHeight ? img.naturalHeight / Math.max(1, img.clientHeight) : 1;
    const nx = clamp(Math.round(drag.baseX + dx * sx), -4096, 4096);
    const ny = clamp(Math.round(drag.baseY + dy * sy), -4096, 4096);
    if (drag.clipUid) {
      const clip = clipByUid(drag.clipUid);
      if (clip) { clip.offsetX = nx; clip.offsetY = ny; }
    } else if (S.project && S.project.canvas) {
      S.project.canvas.offsetX = nx;
      S.project.canvas.offsetY = ny;
    }
    applyPreviewPan();
    updateOffsetReadout();
    e.preventDefault();
  });
  const finish = e => {
    const drag = S.panDrag;
    if (!drag || (e.pointerId !== undefined && drag.pointerId !== e.pointerId)) return;
    S.panDrag = null;
    frame.classList.remove("dragging");
    try { frame.releasePointerCapture(drag.pointerId); } catch (err) { /* ignore */ }
    if (drag.moved) commitPanChange();
  };
  frame.addEventListener("pointerup", finish);
  frame.addEventListener("pointercancel", finish);
}

function bindPaintPointerEvents() {
  const canvas = $("#paintCanvas");
  canvas.addEventListener("pointerdown", e => {
    if (e.button !== 0) return;
    if (!S.project || !activePaintCanvas()) return;
    const p = paintPointFromEvent(e);
    if (S.paint.tool === "fill") {
      e.preventDefault();
      floodFillAt(p.x, p.y);
      return;
    }
    e.preventDefault();
    S.paint.pointerDown = true;
    S.paint.lastPoint = p;
    try { canvas.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
    pushUndo();
    paintDot(p.x, p.y, S.paint.tool === "eraser");
  });
  canvas.addEventListener("pointermove", e => {
    if (!S.paint.pointerDown || !S.paint.lastPoint) return;
    e.preventDefault();
    const p = paintPointFromEvent(e);
    paintLine(S.paint.lastPoint.x, S.paint.lastPoint.y, p.x, p.y, S.paint.tool === "eraser");
    S.paint.lastPoint = p;
  });
  const finish = e => {
    if (!S.paint.pointerDown) return;
    S.paint.pointerDown = false;
    S.paint.lastPoint = null;
    try { canvas.releasePointerCapture(e.pointerId); } catch (err) { /* ignore */ }
    updatePaintUI();
    savePaintLayer();
  };
  canvas.addEventListener("pointerup", finish);
  canvas.addEventListener("pointercancel", finish);
  canvas.addEventListener("pointerleave", e => {
    // Keep the stroke alive while the pointer is captured.
    if (!S.paint.pointerDown) return;
  });
}

// ---------------------------------------------------------------------------
// init
// ---------------------------------------------------------------------------
async function init() {
  await loadI18n();
  bindEvents();
  applyPreviewBackground();
  $("#optCenter").checked = !!S.showCenter;
  try {
    S.settings = await api("/api/settings");
    S.scanAssetType = S.settings?.defaults?.assetType || "vehicle";
    renderAssetTypeButtons();
    await loadSettingsTab(true);
  } catch (e) {
    toast("读取设置失败：" + e.message, true, 7000);
  }
  const last = localStorage.getItem("w3x.lastPath");
  if (last) setSourcePathValue(last);
  syncRightPanel();
  renderClipPanel();
  renderTimeline();
  refreshSequence().catch(() => {});
  renderPaletteTab().catch(() => {});
  setActiveTab("render");
  if (S.settings && !S.settings.setupComplete) openFirstRunSetup();
}

init();
