"use strict";

const $ = (id) => document.getElementById(id);
const all = (selector) => [...document.querySelectorAll(selector)];
const canvas = $("canvas");
const context = canvas.getContext("2d", { willReadFrequently: true });
const guides = $("guides").getContext("2d");
const video = $("preview");
const seek = $("seek");

const SIDE = 240;
const FPS = 40;
const FLASH_BYTES = 16 * 2 ** 20;
const LAST_PROJECT = "little-screen-pets.last-project";
const SLOTS = {
  background: ["背景", "景"], body: ["身体", "身"], ahoge: ["呆毛", "发"],
  far_leg: ["远侧腿", "远"], near_leg: ["近侧腿", "近"], wing: ["翅膀", "翼"],
};
const PRESET_SLOTS = { ikaros: Object.keys(SLOTS), eyja: ["background", "body"] };
const TRANSFORM = { dx: 0, dy: 0, scale: 1, rotation: 0, visible: true };
const TRANSFORM_FIELDS = [
  ["dx", "水平偏移 / px", 0, -480, 480, 1],
  ["dy", "垂直偏移 / px", 0, -480, 480, 1],
  ["scale", "缩放 / ×", 1, .05, 5, .01],
  ["rotation", "旋转 / °", 0, -360, 360, 1],
];
const OPTIONS = {
  ikaros: [
    ["walk_speed", "步速 / ×", 1, .6, 1.4, .01],
    ["stride", "步幅 / ×", 1, .75, 1.15, .01],
    ["wing", "扇翼幅度 / ×", 1, 0, 1.3, .01],
    ["wing_timing", "扇翼速度 / ×", 1, .7, 1.4, .01],
    ["left_x", "左站位 / px", 89, 0, 239, 1],
    ["right_x", "右站位 / px", 137, 0, 239, 1],
    ["left_dwell", "左端停留 / 帧", 61, 0, 960, 1],
    ["right_dwell", "右端停留 / 帧", 49, 0, 960, 1],
    ["turn_before", "转前停留 / 帧", 16, 0, 960, 1],
    ["turn_after", "转后停留 / 帧", 8, 0, 960, 1],
  ],
  eyja: [
    ["background_color", "背景颜色", "#161a22"],
    ["scale", "角色大小 / ×", 1, .05, 5, .01],
    ["ground_y", "地面高度 / px", null, 0, 239, 1, "自动"],
    ["travel", "往返距离 / px", null, 0, 239, 1, "自动"],
    ["source_fps", "源帧率 / FPS", null, .01, 240, .01, "默认 40"],
    ["play_speed", "动作速度 / ×", 1, .05, 5, .01],
    ["turn_before", "转前停留 / 帧", 6, 0, 1023, 1],
    ["turn_after", "转后停留 / 帧", 0, 0, 1023, 1],
  ],
};
const COMPACT = { left_dwell: 8, right_dwell: 8, turn_before: 6, turn_after: 3 };
const FRAME_COUNTS = new Set(["left_dwell", "right_dwell", "turn_before", "turn_after"]);
const PHASES = {
  rest: "待机", idle: "待机", opening: "开场", start: "起步", walk: "行走",
  arrival: "到站", dwell: "端点停留", pre_turn: "转前停留", turn: "换向",
  post_turn: "转后停留", wing: "扇翼", gesture: "专属动作",
};
const ACTIONS = { rest: "待机", walk: "行走与换向", gesture: "专属动作" };
const overlay = { ground: true, stations: true, feet: true, pivots: true, onion: false };
const drafts = {};
const transformInputs = new Map();
let optionInputs = new Map();
let presets = {};
let projects = [];
let active;
let videoMode = false;
let requestNumber = 0;
let frameController;
let renderTimer;
let slidingFramePending = false;
let opening;
let playback;
let drag;
let videoURL = "";
let videoInfo;
let frameNote = "";
let mediaError = "";

function presetLabel(preset) {
  return presets[preset].label;
}

function newDraft(preset, project = { name: presetLabel(preset) + "工程", preset, options: {}, assets: {}, transforms: {} }) {
  return {
    project, slot: "body", mode: "live", zoom: 240, clip: 0, frame: 0, clips: [],
    revision: 0, editCount: 0, dirty: !project.id, scene: null, pose: null, result: null,
    names: {}, imports: new Map(), assetStatus: "", saveStatus: "", saving: false,
  };
}

function note(id, value) {
  const element = $(id);
  element.textContent = value;
  element.hidden = !value;
}

function buttonState(button, selected) {
  button.setAttribute("aria-pressed", String(selected));
}

function remember(project) {
  try {
    if (project.id) localStorage.setItem(LAST_PROJECT, project.id);
    else localStorage.removeItem(LAST_PROJECT);
  } catch {
    // The current project remains editable with storage disabled.
  }
}

function lastProject() {
  try { return localStorage.getItem(LAST_PROJECT); }
  catch { return null; }
}

function localURL(path) {
  if (typeof path !== "string" || !path) return "";
  try {
    const url = new URL(path, location.href);
    return url.origin === location.origin && /^https?:$/.test(url.protocol) ? url.href : "";
  } catch {
    return "";
  }
}

async function json(url, body, signal) {
  const response = await fetch(url, body === undefined ? { signal, cache: "no-store" } : {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body), signal,
  });
  const value = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = Array.isArray(value.detail) ? value.detail.map((issue) => issue.msg).join("；") : value.detail;
    throw Object.assign(new Error(detail || "本地服务返回 HTTP " + response.status), { status: response.status });
  }
  return value;
}

function message(error) {
  return error instanceof TypeError ? "无法连接本地服务，请确认工坊正在运行。" : error.message;
}

function dirty(draft, contentChanged = true) {
  draft.editCount++;
  draft.dirty = true;
  draft.saveStatus = "";
  draft.copyStatus = "";
  if (contentChanged) {
    draft.revision++;
    draft.scene = null;
  }
}

function edit(draft = active, delay = 75, sliding = false) {
  dirty(draft);
  if (draft !== active) return;
  stopPlayback();
  renderToolbar();
  renderOutput();
  renderFacing();
  if (sliding) scheduleSlidingFrame();
  else scheduleFrame(delay);
}

function renderToolbar() {
  if (videoMode) {
    videoStudio.syncToolbar(Boolean(opening));
    return;
  }
  $("project-name").readOnly = false;
  $("reset-project").disabled = false;
  const project = active.project;
  if (document.activeElement !== $("project-name")) $("project-name").value = project.name;
  $("preset").value = project.preset;
  const picker = $("projects");
  picker.value = project.id || "";
  $("save-project").disabled = active.saving || active.imports.size > 0 || Boolean(opening);
  $("generate").disabled = Boolean(active.exporting || active.imports.size || opening);
  $("generate").textContent = active.exporting ? "正在导出…" : "导出 40 FPS 外闪包";
  $("project-status").textContent = active.saveStatus || (active.dirty ? "当前工作副本有未保存的内容" : "工程已保存");
}

async function listProjects() {
  const result = await json("/api/projects");
  projects = result.projects.filter((project) => project.preset === "video" || presets[project.preset]?.label);
  $("projects").replaceChildren(new Option("选择工程…", ""), ...projects.map(
    (project) => new Option(project.name + " · " + (project.preset === "video" ? videoLabel() : presetLabel(project.preset)), project.id),
  ));
  renderToolbar();
}

function showWorkbench(videoSelected) {
  if (!videoSelected && videoMode) videoStudio.pause();
  videoMode = videoSelected;
  $("pet-workbench").hidden = $("generate").hidden = videoSelected;
  $("video-workbench").hidden = $("video-generate").hidden = !videoSelected;
}

function activateVideo(persist = true) {
  stopPlayback();
  if (drag) endDrag(drag.pointer);
  cancelFrame();
  showWorkbench(true);
  if (persist) remember(videoStudio.project());
  renderToolbar();
  videoStudio.show();
}

function activate(draft, persist = true) {
  showWorkbench(false);
  if (active) stopPlayback();
  if (drag) endDrag(drag.pointer);
  cancelFrame();
  active = draft;
  drafts[draft.project.preset] = draft;
  frameNote = "";
  mediaError = "";
  if (persist) remember(draft.project);
  paintLive();
  renderToolbar();
  renderParts();
  buildOptions();
  renderInspector();
  renderMode();
  renderOutput();
  if (draft.mode === "live") scheduleFrame(0);
}

async function openProject(id) {
  opening?.abort();
  const controller = new AbortController();
  opening = controller;
  if (videoMode) videoStudio.setStatus("正在打开工程…");
  else {
    active.saveStatus = "正在打开工程…";
    renderToolbar();
  }
  try {
    const project = await json("/api/projects/" + encodeURIComponent(id), undefined, controller.signal);
    if (controller.signal.aborted) return;
    if (project.preset === "video") {
      videoStudio.replace(project);
      activateVideo();
    } else {
      if (!presets[project.preset]?.label) throw new Error("本地缺少该工程使用的角色模板。");
      activate(newDraft(project.preset, project));
    }
  } catch (error) {
    if (!controller.signal.aborted) {
      if (videoMode) videoStudio.setStatus(message(error));
      else active.saveStatus = message(error);
      if (error.status === 404) remember(videoMode ? videoStudio.project() : active.project);
    }
  } finally {
    if (opening === controller) {
      opening = null;
      renderToolbar();
    }
  }
}

async function saveProject() {
  if (!inspectorValid()) return;
  const draft = active;
  const name = $("project-name").value.trim();
  if (!name) {
    draft.saveStatus = "请填写工程名称。";
    renderToolbar();
    $("project-name").focus();
    return;
  }

  const before = draft.editCount;
  draft.saving = true;
  draft.saveStatus = "正在保存…";
  renderToolbar();
  try {
    const saved = await json("/api/projects", { ...draft.project, name });
    if (before === draft.editCount) {
      draft.project = saved;
      draft.dirty = false;
      draft.saveStatus = "已保存「" + saved.name + "」";
    } else {
      draft.project.id = saved.id;
      draft.saveStatus = "已保存此前的修改，当前改动待保存。";
    }
    if (draft === active && !videoMode) remember(draft.project);
    try { await listProjects(); }
    catch { draft.saveStatus += " 工程列表暂时无法刷新。"; }
  } catch (error) {
    draft.saveStatus = message(error);
  } finally {
    draft.saving = false;
    renderToolbar();
  }
}

function selectPart(slot, focus = false) {
  if (active.slot !== slot) {
    active.slot = slot;
    renderPartSelection();
    renderInspector();
    paintGuides();
  }
  if (focus) canvas.focus({ preventScroll: true });
}

function transformFor(draft, slot = draft.slot) {
  return { ...TRANSFORM, ...draft.project.transforms[slot] };
}

function renderPartSelection() {
  for (const button of $("parts").children) buttonState(button, button.dataset.slot === active.slot);
  const slot = active.slot;
  const png = active.project.preset === "ikaros" || slot === "background";
  const wingExample = active.project.preset === "ikaros" && slot === "wing" && presets.ikaros?.replacement_png;
  $("asset-tools").hidden = !png;
  $("pick-png").disabled = active.imports.has(slot);
  $("reset-png").disabled = !active.project.assets[slot] && !active.imports.has(slot);
  $("apply-example-wing").hidden = !wingExample;
  $("apply-example-wing").disabled = active.imports.has(slot);
}

function link(id, path) {
  const element = $(id);
  const url = localURL(path);
  element.hidden = !url;
  if (url) element.href = url;
  else element.removeAttribute("href");
}

function renderParts() {
  const { preset, assets, sequences } = active.project;
  const fragment = document.createDocumentFragment();
  for (const slot of PRESET_SLOTS[preset]) {
    const [label, glyph] = SLOTS[slot];
    const button = document.createElement("button");
    button.type = "button";
    button.className = "part-button";
    button.dataset.slot = slot;
    button.innerHTML = '<span class="part-thumb" aria-hidden="true"></span><span class="part-copy"><strong></strong><small></small></span>';
    const thumb = button.querySelector(".part-thumb");
    thumb.textContent = glyph;
    const thumbnail = assets[slot] || (preset === "ikaros" && presets.has_ikaros_rig ? "/api/parts/" + slot + ".png" : "");
    if (thumbnail) {
      const img = new Image();
      img.alt = "";
      img.onload = () => thumb.replaceChildren(img);
      img.src = thumbnail;
    }
    button.querySelector("strong").textContent = label;
    const custom = assets[slot] || (preset === "eyja" && slot === "body" && sequences);
    button.querySelector("small").textContent = transformFor(active, slot).visible
      ? active.names[slot] || (custom ? "自定义素材" : "模板素材") : "已隐藏";
    button.addEventListener("click", () => selectPart(slot));
    fragment.append(button);
  }
  $("parts").replaceChildren(fragment);
  $("sequence-tools").hidden = preset !== "eyja";
  $("pick-zip").disabled = active.imports.has("zip");
  $("reset-zip").disabled = !sequences && !active.imports.has("zip");
  $("sequence-name").textContent = active.names.zip || (sequences ? "已保存的序列 ZIP" : presetLabel(preset));
  link("example-zip", presets.eyja?.source_zip);
  note("asset-status", active.assetStatus);
  renderPartSelection();
}

function inputField(container, definition, onChange) {
  const [key, name, defaultValue, min, max, step, placeholder] = definition;
  const continuous = min !== undefined && !FRAME_COUNTS.has(key);
  const field = document.createElement("div");
  field.className = "field";
  const label = document.createElement("label");
  const input = document.createElement("input");
  input.id = `${container.id}-${key}`;
  input.name = key;
  input.type = min === undefined ? "color" : "number";
  label.htmlFor = input.id;
  label.textContent = name;
  if (min !== undefined) {
    input.min = min;
    input.max = max;
    input.step = continuous ? "any" : step;
    input.placeholder = placeholder || "";
  }
  field.append(label, input);

  let slider;
  if (continuous) {
    slider = document.createElement("input");
    slider.type = "range";
    slider.min = min;
    slider.max = max;
    slider.step = step;
    slider.dataset.paramSlider = key;
    slider.setAttribute("aria-label", name + "滑块");
    slider.addEventListener("input", () => {
      input.value = slider.value;
      onChange(key, slider.valueAsNumber, true);
    });
    field.append(slider);
  }
  const fieldValue = { input, slider };
  const readInput = (event) => {
    if (!input.validity.valid) {
      if (event.type === "change") input.reportValidity();
      return;
    }
    const empty = input.value === "";
    if (empty && event.type === "input") return;
    const value = empty ? undefined : min === undefined ? input.value : input.valueAsNumber;
    if (empty && defaultValue != null) input.value = defaultValue;
    syncSlider(key, fieldValue, value ?? defaultValue);
    onChange(key, value);
  };
  if (continuous) input.addEventListener("input", readInput);
  input.addEventListener("change", readInput);
  container.append(field);
  return fieldValue;
}

function syncSlider(key, { slider }, value, pose = active.pose) {
  if (!slider) return;
  if (value == null) {
    if (key === "ground_y") value = pose?.ground_y;
    else if (key === "travel" && pose?.stations) value = pose.stations[1] - pose.stations[0];
    else if (key === "source_fps") value = FPS;
  }
  slider.value = value ?? "";
}

function renderInspector() {
  const transform = transformFor(active);
  $("part-heading").textContent = SLOTS[active.slot][0] + "变换";
  $("part-visible").checked = transform.visible;
  $("reset-transform").disabled = !active.project.transforms[active.slot];
  for (const [key, field] of transformInputs) {
    field.input.value = transform[key];
    syncSlider(key, field, transform[key]);
  }
  for (const [key, , defaultValue] of OPTIONS[active.project.preset]) {
    const field = optionInputs.get(key);
    const value = active.project.options[key] ?? defaultValue;
    field.input.value = value ?? "";
    syncSlider(key, field, value);
  }
}

function buildOptions() {
  const container = $("options");
  container.replaceChildren();
  optionInputs = new Map(OPTIONS[active.project.preset].map((definition) => [
    definition[0], inputField(container, definition, (key, value, sliding) => {
      const options = active.project.options;
      if ((options[key] ?? definition[2]) === (value ?? definition[2])) return;
      if (value === undefined) delete options[key];
      else options[key] = value;
      edit(active, 75, sliding);
    }),
  ]));
  $("compact").hidden = active.project.preset !== "ikaros";
}

function inspectorValid() {
  return [...transformInputs.values(), ...optionInputs.values()].every(({ input }) => input.reportValidity());
}

function setTransform(changes, syncInputs = true, sliding = false) {
  const current = transformFor(active);
  if (Object.entries(changes).every(([key, value]) => current[key] === value)) return;
  active.project.transforms[active.slot] = { ...current, ...changes };
  if (syncInputs) renderInspector();
  else $("reset-transform").disabled = false;
  edit(active, 75, sliding);
}

function readData(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("无法读取选中的文件。"));
    reader.readAsDataURL(blob);
  });
}

async function importAsset(draft, slot, load) {
  const token = Symbol(slot);
  const zip = slot === "zip";
  draft.imports.set(slot, token);
  draft.assetStatus = "";
  renderParts();
  renderToolbar();
  try {
    const { blob, name } = await load();
    const limit = zip ? 64 : 8;
    const extension = zip ? "ZIP" : "PNG";
    if (blob.size > limit * 2 ** 20) throw new Error(extension + " 文件上限为 " + limit + " MiB。");
    const signature = new Uint8Array(await blob.slice(0, 8).arrayBuffer());
    if (zip ? !(signature[0] === 80 && signature[1] === 75 && ([3, 5].includes(signature[2])))
      : ![137, 80, 78, 71, 13, 10, 26, 10].every((value, index) => value === signature[index])) {
      throw new Error("请选择有效的 " + extension + " 文件。");
    }
    const data = await readData(blob);
    if (draft.imports.get(slot) !== token) return;
    if (zip) draft.project.sequences = data;
    else draft.project.assets[slot] = data;
    draft.names[slot] = name;
    if (draft === active) {
      if (zip) active.frame = 0;
      setMode("live");
    }
    edit(draft, 0);
  } catch (error) {
    if (draft.imports.get(slot) === token) draft.assetStatus = message(error);
  } finally {
    if (draft.imports.get(slot) === token) draft.imports.delete(slot);
    if (draft === active) {
      renderParts();
      renderToolbar();
    }
  }
}


function cancelFrame() {
  requestNumber++;
  frameController?.abort();
  frameController = null;
  clearTimeout(renderTimer);
  renderTimer = null;
  slidingFramePending = false;
}

function scheduleFrame(delay = 40) {
  if (videoMode) return;
  cancelFrame();
  if (active.mode === "live") {
    renderTimer = setTimeout(() => {
      renderTimer = null;
      void renderFrame();
    }, delay);
  }
}

function scheduleSlidingFrame() {
  if (videoMode || active.mode !== "live") return;
  slidingFramePending = true;
  if (frameController || renderTimer != null) return;
  renderTimer = setTimeout(() => {
    renderTimer = null;
    void renderFrame(true);
  }, 75);
}

function decodeImage(source) {
  if (!source) return Promise.resolve(null);
  const image = new Image();
  image.src = source;
  return image.decode().then(() => image);
}

async function renderFrame(whileSliding = false) {
  if (active.mode !== "live") return false;
  slidingFramePending = false;
  const draft = active;
  const revision = draft.revision;
  const serial = ++requestNumber;
  const controller = new AbortController();
  frameController = controller;
  const signal = controller.signal;
  const currentRevision = () => draft.revision === revision;
  const valid = () => requestNumber === serial && active === draft && !signal.aborted && (whileSliding || currentRevision());
  const payload = { clip: draft.clip, frame: draft.frame, onion: overlay.onion && !playback };
  const cachedScene = draft.scene?.revision === revision ? draft.scene.id : null;
  if (!draft.image) note("media-note", "正在渲染实时画面…");
  try {
    let result;
    if (cachedScene) {
      try { result = await json("/api/render-frame", { ...payload, scene_id: cachedScene }, signal); }
      catch (error) {
        if (error.status !== 404 || !valid()) throw error;
      }
    }
    const project = { ...draft.project, name: draft.project.name.trim() || presetLabel(draft.project.preset) };
    result ??= await json("/api/render-frame", { ...payload, project }, signal);
    if (!valid()) return false;
    const [image, previous, next] = await Promise.all([
      decodeImage(result.image), decodeImage(result.previous), decodeImage(result.next),
    ]);
    if (!valid()) return false;
    draft.pose = result;
    if (currentRevision()) {
      draft.scene = { id: result.scene_id, revision };
      draft.clip = result.clip;
      draft.frame = result.frame;
      draft.clips = result.clips;
      for (const [key, , defaultValue] of OPTIONS[draft.project.preset]) {
        if (defaultValue === null && draft.project.options[key] == null) {
          syncSlider(key, optionInputs.get(key), null, result);
        }
      }
    }
    draft.image = image;
    draft.previous = previous;
    draft.next = next;
    frameNote = "";
    note("media-note", "");
    paintLive();
    renderFacing();
    updateTimeline();
    return true;
  } catch (error) {
    if (valid() && currentRevision()) {
      frameNote = message(error);
      note("media-note", draft.image ? "" : "实时画面暂不可用");
      note("preview-status", frameNote);
    }
    return false;
  } finally {
    if (frameController === controller) {
      frameController = null;
      if (slidingFramePending) scheduleSlidingFrame();
    }
  }
}

const ghostContext = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
ghostContext.canvas.width = ghostContext.canvas.height = SIDE;

function mixGhosts(previous, next) {
  const base = context.getImageData(0, 0, SIDE, SIDE);
  const output = new Uint8ClampedArray(base.data);
  for (const [image, tint] of [[previous, [107, 229, 211]], [next, [255, 155, 187]]]) {
    if (!image) continue;
    ghostContext.drawImage(image, 0, 0, SIDE, SIDE);
    const adjacent = ghostContext.getImageData(0, 0, SIDE, SIDE).data;
    for (let i = 0; i < output.length; i += 4) {
      const difference = Math.max(
        Math.abs(base.data[i] - adjacent[i]),
        Math.abs(base.data[i + 1] - adjacent[i + 1]),
        Math.abs(base.data[i + 2] - adjacent[i + 2]),
      );
      const weight = Math.min(.48, difference / 190);
      for (let channel = 0; channel < 3; channel++) {
        output[i + channel] += weight * ((adjacent[i + channel] + tint[channel]) * .5 - output[i + channel]);
      }
    }
  }
  context.putImageData(new ImageData(output, SIDE, SIDE), 0, 0);
}

function paintLive() {
  context.clearRect(0, 0, SIDE, SIDE);
  if (active.image) {
    context.drawImage(active.image, 0, 0, SIDE, SIDE);
    if (overlay.onion && !playback && (active.previous || active.next)) mixGhosts(active.previous, active.next);
  }
  paintGuides();
  note("preview-status", frameNote);
}

function point(value) {
  const coordinate = Array.isArray(value) ? value : [value?.x, value?.y];
  return coordinate.length >= 2 && coordinate.slice(0, 2).every(Number.isFinite) ? coordinate : null;
}

function label(text, x, y, color) {
  guides.font = "10px sans-serif";
  guides.strokeStyle = "#16131c";
  guides.lineWidth = 3;
  guides.strokeText(text, x, y);
  guides.fillStyle = color;
  guides.fillText(text, x, y);
}

function guideLine(x1, y1, x2, y2, color, dotted = false) {
  guides.beginPath();
  guides.moveTo(x1, y1);
  guides.lineTo(x2, y2);
  guides.setLineDash(dotted ? [3, 3] : []);
  guides.strokeStyle = "#17121b";
  guides.lineWidth = 2.5;
  guides.stroke();
  guides.strokeStyle = color;
  guides.lineWidth = 1;
  guides.stroke();
  guides.setLineDash([]);
}

function handlePoints() {
  if (!active.pose) return [];
  return Object.entries(active.pose.pivots || {}).flatMap(([slot, value]) => {
    const position = drag?.slot === slot ? drag.position : point(value);
    if (!position || !PRESET_SLOTS[active.project.preset].includes(slot)) return [];
    return [{ slot, x: Math.max(6, Math.min(234, position[0])), y: Math.max(6, Math.min(234, position[1])) }];
  }).sort((a, b) => Number(a.slot === active.slot) - Number(b.slot === active.slot));
}

function supportIndex(support) {
  if (support === 0 || support === "far_leg" || support === "far") return 0;
  if (support === 1 || support === "near_leg" || support === "near") return 1;
  return -1;
}

function paintGuides() {
  guides.clearRect(0, 0, SIDE, SIDE);
  const meta = active.pose;
  canvas.classList.toggle("editable", Boolean(meta && overlay.pivots));
  if (!meta) return;
  const teal = "#aaf4db";
  const amber = "#f2d18e";
  const pink = "#ffc1d4";
  if (overlay.ground && Number.isFinite(meta.ground_y)) {
    const y = Math.min(239, Math.max(0, Math.round(meta.ground_y))) + .5;
    guideLine(0, y, SIDE, y, teal);
    label("地面", 5, y < 225 ? y + 12 : y - 4, teal);
  }
  if (overlay.stations) {
    const stations = Array.isArray(meta.stations) ? meta.stations : [meta.stations?.left, meta.stations?.right];
    stations.forEach((station, index) => {
      if (!Number.isFinite(station)) return;
      const x = Math.round(station) + .5;
      guideLine(x, 0, x, SIDE, amber, true);
      label(index === 0 ? "左" : "右", Math.min(229, x + 3), 12, amber);
    });
  }
  if (overlay.feet) {
    const contacts = Array.isArray(meta.feet) ? meta.feet : [meta.feet?.far_leg, meta.feet?.near_leg];
    contacts.forEach((value, index) => {
      const foot = point(value);
      if (!foot) return;
      const planted = index === supportIndex(meta.support);
      guides.beginPath();
      guides.arc(...foot, planted ? 4 : 3, 0, Math.PI * 2);
      guides.strokeStyle = "#17121b";
      guides.lineWidth = 3;
      guides.stroke();
      if (planted) {
        guides.fillStyle = teal;
        guides.fill();
      } else {
        guides.lineWidth = 1;
        guides.strokeStyle = pink;
        guides.stroke();
      }
    });
  }
  if (overlay.pivots) {
    for (const { slot, x, y } of handlePoints()) {
      const selected = slot === active.slot;
      const size = selected ? 5 : 3;
      guides.fillStyle = "#211723";
      guides.fillRect(x - size - 1, y - size - 1, (size + 1) * 2, (size + 1) * 2);
      guides.strokeStyle = selected ? pink : "#e8dce7";
      guides.lineWidth = 1;
      guides.strokeRect(x - size, y - size, size * 2, size * 2);
      if (selected) {
        guides.strokeRect(x - 1, y - 1, 2, 2);
        label(SLOTS[slot][0], x > 180 ? x - 31 : x + 8, Math.max(10, y - 6), pink);
      }
    }
  }
}

function cursorPoint(event) {
  const rect = canvas.getBoundingClientRect();
  return [(event.clientX - rect.left) * SIDE / rect.width, (event.clientY - rect.top) * SIDE / rect.height];
}

function beginDrag(event) {
  if (drag || !event.isPrimary || event.button !== 0 || !overlay.pivots) return;
  const [x, y] = cursorPoint(event);
  const hit = handlePoints().reverse().map((handle) => ({ ...handle, distance: Math.hypot(handle.x - x, handle.y - y) }))
    .sort((a, b) => a.distance - b.distance)[0];
  if (!hit || hit.distance > 11) return;
  event.preventDefault();
  stopPlayback();
  selectPart(hit.slot, true);
  const { dx, dy } = transformFor(active);
  const facing = hit.slot === "background" ? 1 : active.pose.facing;
  drag = { pointer: event.pointerId, slot: hit.slot, origin: [x, y], start: [hit.x, hit.y],
    position: [hit.x, hit.y], dx, dy, facing, changed: false };
  canvas.setPointerCapture(event.pointerId);
  canvas.classList.add("dragging");
}

function dragPart(event) {
  if (drag?.pointer !== event.pointerId) return;
  const [x, y] = cursorPoint(event);
  const { dx: startX, dy: startY, facing } = drag;
  // The ahoge's offset is applied after its pivot follows the body transform.
  const localX = (x - drag.origin[0]) * facing;
  const localY = y - drag.origin[1];
  const dx = Math.max(-480, Math.min(480, startX + Math.round(localX)));
  const dy = Math.max(-480, Math.min(480, startY + Math.round(localY)));
  const current = transformFor(active);
  if (dx === current.dx && dy === current.dy) return;
  drag.position = [drag.start[0] + (dx - startX) * facing, drag.start[1] + dy - startY];
  drag.changed = true;
  setTransform({ dx, dy });
  paintGuides();
}

function endDrag(pointer) {
  if (drag?.pointer !== pointer) return;
  const changed = drag.changed;
  drag = null;
  canvas.classList.remove("dragging");
  if (canvas.hasPointerCapture(pointer)) canvas.releasePointerCapture(pointer);
  if (changed) scheduleFrame(0);
  else paintGuides();
}

function oppositeClip(pose) {
  const id = pose.clip < 8 ? pose.clip + 8 : pose.clip - 8;
  return active.clips.find((clip) => clip.id === id);
}

function renderFacing() {
  const pose = active.pose;
  const mirror = pose && active.scene?.revision === active.revision && oppositeClip(pose);
  for (const button of all("[data-facing]")) {
    const facing = button.dataset.facing === "left" ? -1 : 1;
    buttonState(button, pose?.facing === facing);
    button.disabled = !pose || (pose.facing !== facing && !mirror);
  }
}

function chooseFacing(facing) {
  const pose = active.pose;
  if (!pose || facing === pose.facing || active.scene?.revision !== active.revision) return;
  const mirror = oppositeClip(pose);
  if (!mirror) return;
  let frame = pose.frame;
  if (pose.clip % 8 === 1) {
    const initialFacing = pose.clip < 8 ? 1 : -1;
    if (pose.facing !== initialFacing || pose.phase === "pre_turn") {
      // Both directions share the turn holds, so align these frames from the clip end.
      frame = mirror.frames - (pose.frames - frame);
    } else {
      const { preset, options } = active.project;
      const defaultHold = OPTIONS[preset].find(([key]) => key === "turn_after")[2];
      const hold = options.turn_after ?? defaultHold;
      const turnedFrames = preset === "ikaros" ? Math.max(1, hold) : 1 + hold;
      frame = Math.min(frame, mirror.frames - turnedFrames - 1);
    }
  }
  chooseFrame(frame, mirror.id);
}


function sampleExport() {
  const item = presets[active.project.preset];
  if (!item?.example_preview) return null;
  return {
    preview: item.example_preview, package: item.example_package, report: item.example_report,
    frames: item.example_frames, bytes: item.example_bytes, fps: FPS, events: item.events,
    crc32: item.crc32, max_wire_us: item.max_wire_us, max_wire_bytes: item.max_wire_bytes,
    flash_address: item.flash_address, firmware: item.firmware, motion: item.motion, sample: true,
  };
}

function selectedVideo() {
  const item = presets[active.project.preset];
  if (active.mode === "reference") {
    return { preview: item?.reference_preview, frames: item?.reference_frames, fps: FPS };
  }
  return active.result || sampleExport();
}

function setMode(mode) {
  if (active.mode === mode) return;
  if (mode === "reference" && !localURL(presets[active.project.preset]?.reference_preview)) return;
  stopPlayback();
  cancelFrame();
  active.mode = mode;
  renderMode();
  renderOutput();
  if (mode === "live") scheduleFrame(0);
}

function renderMode() {
  const live = active.mode === "live";
  for (const button of all("[data-mode]")) {
    if (button.dataset.mode === "reference") button.hidden = !localURL(presets[active.project.preset]?.reference_preview);
    buttonState(button, button.dataset.mode === active.mode);
  }
  canvas.hidden = $("guides").hidden = !live;
  $("live-tools").hidden = $("stage-footer").hidden = !live;
  video.hidden = live;
  renderZoom();

  if (live) {
    video.pause();
    note("media-note", active.image ? "" : "正在渲染实时画面…");
    paintLive();
    renderFacing();
  } else {
    videoInfo = selectedVideo();
    const url = localURL(videoInfo?.preview);
    if (videoURL !== url) {
      video.pause();
      videoURL = url;
      mediaError = "";
      if (url) video.src = url;
      else video.removeAttribute("src");
      video.load();
    }
    note("media-note", mediaError || (!url ? (
      active.mode === "reference" ? "当前模板暂无原素材参考。" : "暂无解码预览，导出工程后可播放。"
    ) : video.readyState < 2 ? "正在载入视频…" : ""));
    note("preview-status", active.mode === "exported" && videoInfo?.sample
      ? "正在查看模板示例的外闪解码预览。" :
      active.mode === "exported" && active.result?.revision !== active.revision && active.result
        ? "当前预览来自上一次导出，包含当时的参数和素材。" : "");
  }
  updateTimeline();
}

function renderZoom() {
  for (const button of all("[data-zoom]")) buttonState(button, Number(button.dataset.zoom) === active.zoom);
  $("viewfinder").style.setProperty("--viewport", active.zoom + "px");
  $("stage-format").textContent = active.zoom + " × " + active.zoom + " PX";
}

function videoClock() {
  const fps = videoInfo?.fps || FPS;
  const duration = Number.isFinite(video.duration) ? video.duration : 0;
  return {
    fps, frames: videoInfo?.frames || Math.round(duration * fps),
    frame: Math.floor((video.currentTime || 0) * fps + .0001),
  };
}

function timelineState() {
  if (active.mode !== "live") return videoClock();
  return {
    frame: active.frame, frames: active.clips.find((clip) => clip.id === active.clip)?.frames || 0,
    fps: active.pose?.fps || FPS,
  };
}

function element(tag, value) {
  const node = document.createElement(tag);
  node.textContent = value;
  return node;
}

function metrics(id, values) {
  const fragment = document.createDocumentFragment();
  for (const [title, value] of values) {
    const item = document.createElement("div");
    item.append(element("dt", title), element("dd", value));
    fragment.append(item);
  }
  $(id).replaceChildren(fragment);
}

function phaseText(phase) {
  return typeof phase === "string" ? PHASES[phase] || phase : "—";
}

function updateDiagnostics() {
  if (active.mode === "live") {
    const pose = active.pose;
    const support = supportIndex(pose?.support);
    metrics("diagnostics", [
      ["位置 X", Number.isFinite(pose?.x) ? pose.x.toFixed(1) + " px" : "—"],
      ["支撑脚", support < 0 ? "—" : support === 0 ? "远侧腿" : "近侧腿"],
      ["最大滑移", Number.isFinite(pose?.max_slip_px) ? pose.max_slip_px.toFixed(2) + " px" : "—"],
      ["阶段", phaseText(pose?.phase)],
    ]);
    return;
  }

  const event = (videoInfo?.events || []).find(({ start, frames }) => videoClock().frame >= start && videoClock().frame < start + frames);
  const motion = event && videoInfo.motion?.[event.clip];
  const localFrame = event && videoClock().frame - event.start;
  const phase = motion?.phases?.find(({ start, frames }) => localFrame >= start && localFrame < start + frames);
  const values = [];
  if (event) values.push(["动作", ACTIONS[event.action] || event.action]);
  if (phase) values.push(["阶段", phaseText(phase.phase)]);
  if (Number.isFinite(motion?.max_slip_px)) values.push(["最大滑移", motion.max_slip_px.toFixed(2) + " px"]);
  metrics("diagnostics", values);
}

let clipKey = "";
let rulerKey = "";
function updateTimeline() {
  const live = active.mode === "live";
  const state = timelineState();
  const last = Math.max(0, state.frames - 1);
  const frame = Math.min(last, state.frame);
  const ready = live ? Boolean(active.pose && state.frames) : Boolean(videoURL && video.readyState >= 1 && state.frames);
  seek.max = last;
  seek.value = frame;
  seek.disabled = !ready || !last;
  seek.setAttribute("aria-valuetext", "帧 " + frame);
  $("prev-frame").disabled = !ready || frame === 0;
  $("next-frame").disabled = !ready || frame >= last;
  $("play").disabled = !ready;
  $("frame-counter").textContent = "帧 " + frame + " / " + (state.frames ? last : "—");
  $("frame-counter").title = state.fps + " FPS · 总帧数 " + state.frames;
  updatePlayButton();

  const segments = live ? active.clips : videoInfo?.events || [];
  const key = JSON.stringify([active.mode, segments]);
  if (clipKey !== key) {
    clipKey = key;
    const buttons = segments.map((segment) => {
      const button = element("button", segment.label || (
        (Number.isInteger(segment.clip) ? "#" + segment.clip + " · " : "") +
        (ACTIONS[segment.action] || segment.action)
      ));
      button.type = "button";
      button.title = segment.frames + " 帧";
      button.addEventListener("click", () => live ? chooseFrame(0, segment.id) : chooseFrame(segment.start));
      return button;
    });
    $("clips").replaceChildren(...buttons);
  }
  for (const [index, button] of [...$("clips").children].entries()) {
    const segment = segments[index];
    button.disabled = !ready;
    buttonState(button, live ? segment.id === active.clip : frame >= segment.start && frame < segment.start + segment.frames);
  }
  if (rulerKey !== String(last)) {
    rulerKey = String(last);
    const stops = new Set([0, Math.round(last / 4), Math.round(last / 2), Math.round(last * 3 / 4), last]);
    $("ruler").replaceChildren(...[...stops].map((label) => element("span", label)));
  }
  updateDiagnostics();
}

function updatePlayButton() {
  const playing = active.mode === "live" ? Boolean(playback) : !video.paused;
  $("play").classList.toggle("playing", playing);
  $("play").setAttribute("aria-label", playing ? "暂停" : "播放");
}

function chooseFrame(index, clip = active.clip) {
  stopPlayback();
  if (active.mode === "live") {
    active.clip = clip;
    active.frame = Math.min(Math.max(0, index), Math.max(0, timelineState().frames - 1));
    updateTimeline();
    scheduleFrame(0);
  } else if (videoURL && video.readyState >= 1) {
    const { fps, frames } = videoClock();
    const frame = Math.min(Math.max(0, frames - 1), Math.max(0, index));
    // Seek inside the target frame, avoiding floating-point boundary rounding.
    video.currentTime = (frame + .1) / fps;
    updateTimeline();
  }
}

function stopPlayback() {
  if (playback) {
    clearTimeout(playback.timer);
    playback = null;
    cancelFrame();
  }
  if (!video.paused) video.pause();
  updatePlayButton();
}

async function playbackTick(run) {
  if (playback !== run) return;
  const { frames } = timelineState();
  const elapsedFrames = Math.floor((performance.now() - run.start) * run.fps / 1000);
  active.frame = (run.frame + elapsedFrames) % frames;
  const rendered = await renderFrame();
  if (playback !== run) return;
  if (!rendered) {
    stopPlayback();
    return;
  }
  const deadline = run.start + (elapsedFrames + 1) * 1000 / run.fps;
  run.timer = setTimeout(() => playbackTick(run), Math.max(0, deadline - performance.now()));
}

function togglePlayback() {
  if ($("play").disabled) return;
  if (active.mode !== "live") {
    if (video.paused) video.play().catch(() => note("media-note", "无法播放当前视频。"));
    else video.pause();
    return;
  }
  if (playback) {
    stopPlayback();
    chooseFrame(active.pose.frame);
    return;
  }
  cancelFrame();
  const { frame, fps } = timelineState();
  playback = { frame, fps, start: performance.now() };
  updatePlayButton();
  playbackTick(playback);
}

function flashAddress(value) {
  if (typeof value === "number" && Number.isInteger(value) && value >= 0 && value < FLASH_BYTES) {
    return "0x" + value.toString(16).padStart(8, "0").toUpperCase();
  }
  return /^0x[0-9a-f]{1,8}$/i.test(value || "") ? flashAddress(Number(value)) : "";
}

function comma(value) { return Number(value).toLocaleString("zh-CN"); }
function mib(value) { return (value / 2 ** 20).toFixed(2) + " MiB"; }

function writeCommand(filename, address) {
  return address ? "python tools/nor_flash_tool.py --service tools/nor_flash_fast.bin write " + filename +
    " --address " + address + " --backup nor-backup.bin --confirm-write --verify crc32" : "";
}

async function copyWriteCommand(id) {
  try {
    await navigator.clipboard.writeText($(id).textContent);
    return "已复制。";
  } catch {
    return "剪贴板不可用，可选中上方命令手动复制。";
  }
}

function renderOutput() {
  const result = active.result || sampleExport();
  const job = active.job;
  const outOfDate = active.result && active.result.revision !== active.revision;
  note("job-state", active.exporting ? "导出中" : job?.status === "error" ? "导出失败" :
    job?.status === "ready" ? (outOfDate ? "已有较早导出" : "已完成") : result?.sample ? "模板示例" : "");
  let status = job?.message || (result?.sample ? "可下载模板示例，或导出当前工程。" : "完成导出后可下载 BIN 和校验报告。");
  if (outOfDate && !active.exporting) status += " 当前工程已修改，导出结果对应此前的版本。";
  $("job-message").textContent = status;
  $("export-results").hidden = !result;
  note("copy-status", active.copyStatus || "");
  if (!result) return;

  const address = flashAddress(result.flash_address);
  const available = address ? FLASH_BYTES - Number(address) : null;
  const bytes = Number.isFinite(result.bytes) ? result.bytes : null;
  $("capacity").hidden = bytes === null || !available;
  if (bytes !== null && available) {
    $("capacity-bar").max = available;
    $("capacity-bar").value = bytes;
    $("capacity-usage").textContent = mib(bytes) + " / " + mib(available) +
      " · " + (bytes / available * 100).toFixed(1) + "%";
  }
  const values = [];
  if (bytes !== null) values.push(["包大小", comma(bytes) + " B"]);
  if (Number.isFinite(result.frames)) values.push(["帧数", comma(result.frames) + " / " + (result.fps || FPS) + " FPS"]);
  if (result.crc32 != null) {
    const crc = typeof result.crc32 === "number" ? result.crc32.toString(16).padStart(8, "0") : String(result.crc32).replace(/^0x/i, "");
    values.push(["CRC32", "0x" + crc.toUpperCase()]);
  }
  if (Number.isFinite(result.max_wire_us)) {
    values.push(["最重帧 SPI 传输估算", (result.max_wire_us / 1000).toFixed(2) + " / 25 ms"]);
  }
  if (Number.isFinite(result.max_wire_bytes)) values.push(["最重帧的传输量", comma(result.max_wire_bytes) + " B"]);
  if (address) values.push(["外闪起址", address]);
  metrics("output-metrics", values);

  link("package-link", result.package);
  link("report-link", result.report);
  link("firmware-link", result.firmware_url || (result.firmware && "/player.hex"));
  note("firmware-path", result.firmware ? "配套固件 " + result.firmware : "");
  $("write-guide").hidden = !address || !result.package;
  $("write-command").textContent = writeCommand("pet.bin", address);
}

async function generate() {
  const draft = active;
  const revision = draft.revision;
  if ($("generate").disabled || !inspectorValid()) return;
  draft.exporting = true;
  draft.job = { status: "queued", message: "正在提交导出任务…" };
  renderToolbar();
  renderOutput();
  try {
    const { id } = await json("/api/jobs", { ...draft.project, name: draft.project.name.trim() || presetLabel(draft.project.preset) });
    if (!id) throw new Error("服务未返回导出任务编号。");
    while (true) {
      const job = await json("/api/jobs/" + encodeURIComponent(id));
      draft.job = job;
      if (job.status === "error") throw new Error(job.message || "导出失败。");
      if (job.status === "ready") {
        draft.result = { ...job, revision };
        draft.copyStatus = "";
        if (draft === active && draft.revision === revision) {
          if (active.mode === "exported") renderMode();
          else setMode("exported");
        }
        break;
      }
      if (!["queued", "running"].includes(job.status)) throw new Error("服务返回了未知的导出状态。");
      if (draft === active) renderOutput();
      await new Promise((resolve) => setTimeout(resolve, 700));
    }
  } catch (error) {
    draft.job = { status: "error", message: message(error) };
  } finally {
    draft.exporting = false;
    if (draft === active) {
      renderToolbar();
      renderOutput();
    }
  }
}


for (const definition of TRANSFORM_FIELDS) {
  const field = inputField($("transforms"), definition, (key, value, sliding) => {
    setTransform({ [key]: value ?? TRANSFORM[key] }, false, sliding);
  });
  transformInputs.set(definition[0], field);
}

$("project-name").addEventListener("input", (event) => {
  if (videoMode) {
    videoStudio.setName(event.target.value);
    return;
  }
  active.project.name = event.target.value;
  dirty(active, false);
  renderToolbar();
});
$("preset").addEventListener("change", (event) => {
  opening?.abort();
  opening = null;
  const preset = event.target.value;
  if (preset === "video") activateVideo();
  else activate(drafts[preset] || newDraft(preset));
});
$("projects").addEventListener("change", (event) => {
  const current = videoMode ? videoStudio.project() : active.project;
  if (event.target.value && event.target.value !== current.id) openProject(event.target.value);
});
$("save-project").addEventListener("click", () => videoMode ? videoStudio.save() : saveProject());
$("reset-project").addEventListener("click", () => {
  opening?.abort();
  opening = null;
  if (videoMode) {
    videoStudio.replace();
    activateVideo();
  } else activate(newDraft(active.project.preset));
});
$("reset-options").addEventListener("click", () => {
  active.project.options = {};
  renderInspector();
  edit();
});
$("compact").addEventListener("click", () => {
  Object.assign(active.project.options, COMPACT);
  renderInspector();
  edit();
});
$("reset-transform").addEventListener("click", () => {
  delete active.project.transforms[active.slot];
  renderInspector();
  renderParts();
  edit(active, 0);
});
$("part-visible").addEventListener("change", (event) => {
  setTransform({ visible: event.target.checked });
  renderParts();
});

$("pick-png").addEventListener("click", () => $("png-input").click());
$("pick-zip").addEventListener("click", () => $("zip-input").click());
for (const [id, slot] of [["png-input", null], ["zip-input", "zip"]]) {
  $(id).addEventListener("change", (event) => {
    const file = event.target.files[0];
    event.target.value = "";
    if (file) importAsset(active, slot || active.slot, () => ({ blob: file, name: file.name }));
  });
}
$("reset-png").addEventListener("click", () => {
  delete active.project.assets[active.slot];
  delete active.names[active.slot];
  active.imports.delete(active.slot);
  active.assetStatus = "";
  renderParts();
  edit(active, 0);
});
$("reset-zip").addEventListener("click", () => {
  delete active.project.sequences;
  delete active.names.zip;
  active.imports.delete("zip");
  active.assetStatus = "";
  renderParts();
  edit(active, 0);
});
$("apply-example-wing").addEventListener("click", () => {
  importAsset(active, "wing", async () => {
    const response = await fetch(localURL(presets.ikaros.replacement_png));
    if (!response.ok) throw new Error("示例翅膀加载失败。");
    return { blob: await response.blob(), name: "示例翅膀.png" };
  });
});

for (const button of all("[data-mode]")) {
  button.addEventListener("click", () => {
    if (button.dataset.mode === "live" && active.mode === "live" && frameNote) scheduleFrame(0);
    else setMode(button.dataset.mode);
  });
}
for (const button of all("[data-zoom]")) {
  button.addEventListener("click", () => {
    active.zoom = Number(button.dataset.zoom);
    renderZoom();
  });
}
for (const button of all("[data-facing]")) {
  button.addEventListener("click", () => chooseFacing(button.dataset.facing === "left" ? -1 : 1));
}
for (const input of all("[data-guide]")) {
  input.addEventListener("change", () => {
    overlay[input.dataset.guide] = input.checked;
    if (input.dataset.guide === "onion") {
      if (playback) stopPlayback();
      paintLive();
      scheduleFrame(0);
    } else paintGuides();
  });
}

canvas.addEventListener("pointerdown", beginDrag);
canvas.addEventListener("pointermove", dragPart);
for (const kind of ["pointerup", "pointercancel", "lostpointercapture"]) {
  canvas.addEventListener(kind, (event) => endDrag(event.pointerId));
}
seek.addEventListener("input", () => chooseFrame(seek.valueAsNumber));
$("prev-frame").addEventListener("click", () => chooseFrame(timelineState().frame - 1));
$("next-frame").addEventListener("click", () => chooseFrame(timelineState().frame + 1));
$("play").addEventListener("click", togglePlayback);
document.addEventListener("keydown", (event) => {
  if (videoMode || $("workspace").inert || event.altKey || event.ctrlKey || event.metaKey || event.defaultPrevented ||
      event.target.closest("input, select, textarea, summary, [contenteditable]")) return;
  if (event.code === "Space" && !event.repeat && !event.target.closest("button, a") && !$("play").disabled) {
    event.preventDefault();
    togglePlayback();
  } else if ((event.key === "ArrowLeft" || event.key === "ArrowRight") && !seek.disabled) {
    event.preventDefault();
    chooseFrame(timelineState().frame + (event.key === "ArrowRight" ? 1 : -1));
  }
});

for (const event of ["timeupdate", "loadedmetadata", "durationchange", "seeked", "play", "pause"]) {
  video.addEventListener(event, () => {
    if (active && active.mode !== "live") updateTimeline();
  });
}
video.addEventListener("loadeddata", () => {
  if (active && active.mode !== "live") note("media-note", "");
});
video.addEventListener("error", () => {
  if (!active || active.mode === "live" || !videoURL || !video.error) return;
  mediaError = "视频加载失败，请检查预览文件。";
  note("media-note", mediaError);
  updateTimeline();
});
$("generate").addEventListener("click", generate);
$("copy-command").addEventListener("click", async () => {
  const draft = active;
  draft.copyStatus = await copyWriteCommand("write-command");
  if (active === draft) note("copy-status", draft.copyStatus);
});

const videoStudio = createVideoStudio({ renderToolbar, listProjects, remember, isVisible: () => videoMode });

function videoLabel() {
  return presets.video?.label || "纯视频循环";
}

async function start() {
  const saved = lastProject();
  try {
    presets = await json("/api/presets");
  } catch (error) {
    note("startup-status", message(error));
    return;
  }
  const available = presets.has_ikaros_rig ? ["ikaros", "eyja"] : ["eyja"];
  $("preset").replaceChildren(
    ...available.map((preset) => new Option("PNG 桌宠 · " + presetLabel(preset) +
      (preset === presets.default_preset ? "（默认）" : ""), preset)),
    new Option(videoLabel(), "video"),
  );
  activate(newDraft(presets.default_preset), false);
  try {
    await listProjects();
    if (saved && projects.some((project) => project.id === saved)) await openProject(saved);
    else remember(active.project);
  } catch {
    active.saveStatus = "工程列表暂时无法读取。";
    renderToolbar();
  } finally {
    $("workspace").inert = false;
  }
}

start();
