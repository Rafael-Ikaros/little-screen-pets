"use strict";

const $ = (id) => document.getElementById(id);
const motion = [
  ["walk_speed", "行走速度", 0.6, 1.4],
  ["stride", "步幅", 0.75, 1.15],
  ["wing", "扇翼幅度", 0, 1.3],
  ["wing_timing", "扇翼速度", 0.7, 1.4],
];
const slots = [
  ["body", "身体"], ["far_leg", "远侧腿"], ["near_leg", "近侧腿"], ["wing", "翅膀"],
];
const defaults = () => Object.fromEntries(motion.map(([key]) => [key, 1]));
const samplePaths = {
  ikaros: "/assets/ikaros/quiet-wings/random-demo.webm",
  eyja: "/assets/eyja/patrol/preview.webm",
};
const projects = Object.fromEntries(Object.keys(samplePaths).map((key) => [key, {
  key, settings: defaults(), assets: {}, zip: null, pending: new Map(),
  sample: { preview: new URL("/samples/" + key + ".webm", location.href).href, fallback: samplePaths[key] },
  source: "sample", revision: 0, result: null, task: null, job: null, inputError: "",
}]));
let active = projects.ikaros;
const video = $("preview");
let shown = { project: null, source: "", url: "", fallback: "", poster: "", resume: false };
let segments = [];
const inputs = new Map();
const parts = new Map();
const projectButtons = Array.from(document.querySelectorAll("[data-preset]"));
const sourceButtons = Array.from(document.querySelectorAll("[data-source]"));

function setText(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

function setRange(input, value) {
  const percent = (Number(value) - Number(input.min)) / (Number(input.max) - Number(input.min));
  input.style.setProperty("--fill", Math.max(0, Math.min(1, percent)) * 100 + "%");
}

function timecode(seconds) {
  if (!Number.isFinite(seconds)) return "--:--.-";
  const tenths = Math.floor(Math.max(0, seconds) * 10 + 0.000001);
  return String(Math.floor(tenths / 600)).padStart(2, "0") + ":" +
    String(Math.floor(tenths / 10) % 60).padStart(2, "0") + "." + tenths % 10;
}

function fileSize(bytes) {
  if (!Number.isFinite(bytes)) return "";
  if (bytes >= 1048576) return (bytes / 1048576).toFixed(2) + " MiB";
  if (bytes >= 1024) return (bytes / 1024).toFixed(1) + " KiB";
  return bytes + " B";
}

function mediaDuration() {
  return Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0;
}

function currentClip() {
  return active.source === "generated" ? active.result : active.sample;
}

function updateTransport() {
  const duration = mediaDuration();
  const position = Math.min(video.currentTime || 0, duration);
  const seek = $("seek");
  seek.disabled = !duration;
  seek.max = duration || 1;
  seek.value = position;
  seek.setAttribute("aria-valuetext", timecode(position));
  setRange(seek, position);
  setText($("elapsed"), timecode(position));
  setText($("duration"), duration ? timecode(duration) : "--:--.-");
  const play = $("play");
  const playing = !video.paused && !video.ended;
  play.disabled = video.readyState < HTMLMediaElement.HAVE_METADATA;
  play.classList.toggle("playing", playing);
  play.setAttribute("aria-label", playing ? "暂停" : "播放");
  for (const { button, start, end } of segments) {
    button.classList.toggle("current", position >= start && position < end);
  }
}

function describeAction(action) {
  const label = String(action ?? "动作");
  if (/idle|rest|stand|relax|待机|站立/i.test(label)) return ["待机", "idle"];
  if (/walk|move|行走|走路/i.test(label)) return ["行走", "walk"];
  if (/wing|flap|扇翼/i.test(label)) return ["扇翼", "gesture"];
  if (/gesture|skill|cast|施法|专属/i.test(label)) return [active.key === "ikaros" ? "扇翼" : "专属动作", "gesture"];
  if (/turn|转身/i.test(label)) return ["转身", "walk"];
  return [label, "other"];
}

function renderTimeline() {
  const clip = currentClip();
  const duration = mediaDuration();
  const fps = Number(clip.fps) || 40;
  const track = $("timeline-track");
  track.replaceChildren();
  segments = [];

  if (duration && Array.isArray(clip.events)) {
    for (const event of clip.events) {
      const start = Number(event.start) / fps;
      const end = Math.min(duration, start + Number(event.frames) / fps);
      if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end <= start) continue;
      const [label, kind] = describeAction(event.action);
      addSegment(label, kind, start, end, duration);
    }
  }
  setText($("timeline-info"), segments.length ? segments.length + " 段" : "");
  if (!segments.length && duration) addSegment("完整片段", "other", 0, duration, duration);
  if (!duration) track.textContent = "等待预览载入";
  updateTransport();
}

function addSegment(label, kind, start, end, duration) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "segment " + kind;
  button.style.left = start / duration * 100 + "%";
  button.style.width = (end - start) / duration * 100 + "%";
  button.textContent = label;
  button.title = label + " · " + timecode(start) + " – " + timecode(end);
  button.setAttribute("aria-label", button.title);
  button.addEventListener("click", () => { video.currentTime = start; updateTransport(); });
  $("timeline-track").append(button);
  segments.push({ button, start, end });
}

function openVideo(url, resume) {
  $("media-note").hidden = false;
  setText($("media-note"), "正在加载预览…");
  shown.resume = resume;
  video.src = url;
  video.load();
  renderTimeline();
}

function syncPreview() {
  const { preview, fallback = "", poster = "" } = currentClip();
  const retainVideo = shown.project === active && shown.source === active.source && shown.url === preview;
  if (retainVideo) {
    if (poster !== shown.poster) {
      video.poster = poster;
      shown.poster = poster;
    }
    renderTimeline();
    return;
  }
  const resume = shown.project === active && !video.paused;
  shown = { project: active, source: active.source, url: preview, fallback, poster, resume };
  video.poster = poster;
  openVideo(preview, resume);
}

function renderSettings() {
  const isIkaros = active.key === "ikaros";
  const busy = Boolean(active.task);
  $("ikaros-settings").hidden = $("ikaros-assets").hidden = !isIkaros;
  $("eyja-assets").hidden = isIkaros;
  if (isIkaros) {
    for (const [key, { input, value }] of inputs) {
      input.value = active.settings[key];
      input.disabled = busy;
      setRange(input, input.value);
      setText(value, Number(input.value).toFixed(2) + "×");
      input.setAttribute("aria-valuetext", value.textContent);
    }
    $("reset-motion").disabled = busy || Object.values(active.settings).every((value) => value === 1);
    $("reset-parts").disabled = busy || (!Object.keys(active.assets).length && !active.pending.size && !active.inputError);
    $("apply-example-wing").hidden = !active.sample.replacement;
    $("apply-example-wing").disabled = busy;
    for (const [slot, { button, img, state }] of parts) {
      const asset = active.assets[slot];
      const src = asset?.data || "/api/parts/" + slot + ".png";
      button.disabled = busy;
      button.classList.toggle("custom-part", Boolean(asset));
      button.title = asset?.name || "选择透明 PNG";
      if (img.getAttribute("src") !== src) {
        img.hidden = true;
        img.src = src;
      }
      setText(state, active.pending.has(slot) ? "读取中…" : asset ? "已替换" : "原图");
    }
  } else {
    $("reset-zip").disabled = busy || (!active.zip && !active.pending.size && !active.inputError);
    $("pick-zip").disabled = busy;
    setText($("zip-label"), active.pending.size ? "正在读取 ZIP…" : active.zip ? "更换序列 ZIP" : "导入序列 ZIP");
    $("zip-name").hidden = !active.zip;
    setText($("zip-name"), active.zip?.name || "");
    $("example-zip").href = active.sample.zip || "/samples/eyja.zip";
  }
  const error = $(isIkaros ? "parts-error" : "zip-error");
  error.hidden = !active.inputError;
  setText(error, active.inputError);
}

function setDownload(id, url) {
  const link = $(id);
  link.hidden = !url;
  if (url) link.href = url;
  else link.removeAttribute("href");
}

function renderOutput() {
  const job = active.job;
  // A failure can leave an earlier export downloadable.
  const output = active.result || active.sample;
  const sample = output === active.sample;
  const hasOutput = Boolean(output.package || output.report);
  const stale = !sample && output.revision !== active.revision;
  const states = { queued: "排队中", running: "生成中", ready: "已生成", error: "生成失败" };
  const messages = {
    queued: "正在等待生成任务…", running: "正在渲染并打包…", error: "生成失败，请重试。",
  };
  const badge = $("job-state");
  const status = job?.status;
  badge.hidden = !status;
  badge.dataset.state = status || "";
  setText(badge, states[status] || "");
  let message = hasOutput && sample ? "可下载示例包与生成报告。" : "生成后可下载外闪包和报告。";
  if (status === "ready") message = stale ? "参数或素材已更改，可重新生成当前版本。" : job.message || "解码预览与导出文件已就绪。";
  else if (status) message = job.message || messages[status] || message;
  setText($("job-message"), message);
  $("retry-job").hidden = status !== "error";
  $("retry-job").disabled = active.pending.size > 0;
  $("generate").disabled = Boolean(active.task || active.pending.size);
  setText($("generate-label"), active.task ? "正在生成…" : "生成预览和外闪包");
  const metrics = [fileSize(output.bytes), Number.isFinite(output.frames) ? output.frames + " 帧" : "",
    Number.isFinite(output.fps) ? output.fps + " FPS" : ""].filter(Boolean);
  $("output-metrics").hidden = !metrics.length;
  setText($("output-metrics"), metrics.join("  /  "));
  $("output-links").hidden = !hasOutput;
  setDownload("package-link", output.package);
  setDownload("report-link", output.report);
}

function renderView() {
  for (const button of projectButtons) button.setAttribute("aria-pressed", button.dataset.preset === active.key);
  for (const button of sourceButtons) {
    button.setAttribute("aria-pressed", button.dataset.source === active.source);
    button.disabled = button.dataset.source === "generated" && !active.result;
  }
  renderSettings();
  renderOutput();
  syncPreview();
}

function edit(project) {
  project.revision += 1;
  if (project === active) {
    renderSettings();
    renderOutput();
  }
}

function toDataURL(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener("load", () => resolve(reader.result));
    reader.addEventListener("error", () => reject(new Error("无法读取文件，请重新选择。")));
    reader.readAsDataURL(blob);
  });
}

async function readImport(project, slot, getFile) {
  if (project.task) return;
  const ticket = Symbol();
  project.pending.set(slot, ticket);
  project.inputError = "";
  if (project === active) { renderSettings(); renderOutput(); }
  try {
    const { blob, name } = await getFile();
    const signature = new Uint8Array(await blob.slice(0, 8).arrayBuffer());
    const zip = slot === "zip";
    const valid = zip
      ? [80, 75, 3, 4].every((byte, index) => byte === signature[index])
      : [137, 80, 78, 71, 13, 10, 26, 10].every((byte, index) => byte === signature[index]);
    if (!valid) throw new Error(zip ? "请选择包含动作序列的 ZIP 文件。" : "请选择有效的透明 PNG 文件。");
    const type = zip ? "application/zip" : "image/png";
    const data = await toDataURL(new Blob([blob], { type }));
    if (!zip) {
      const image = new Image();
      image.src = data;
      try { await image.decode(); }
      catch { throw new Error("PNG 无法解码，请重新选择。"); }
    }
    if (project.pending.get(slot) !== ticket) return;
    if (zip) project.zip = { data, name };
    else project.assets[slot] = { data, name };
    project.revision += 1;
  } catch (error) {
    if (project.pending.get(slot) === ticket) project.inputError = error.message;
  } finally {
    if (project.pending.get(slot) === ticket) {
      project.pending.delete(slot);
      if (project === active) { renderSettings(); renderOutput(); }
    }
  }
}

async function requestJSON(url, options) {
  const response = await fetch(url, options);
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    const detail = data?.message || data?.detail;
    throw new Error(typeof detail === "string" ? detail : "本地服务请求失败（HTTP " + response.status + "）。");
  }
  return data;
}

function pollDelay(signal) {
  return new Promise((resolve) => {
    const finish = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", finish);
      resolve();
    };
    const timer = setTimeout(finish, 750);
    signal.addEventListener("abort", finish, { once: true });
  });
}

async function generate() {
  const project = active;
  if (project.task || project.pending.size) return;
  const controller = new AbortController();
  const { signal } = controller;
  project.task = controller;
  project.job = { status: "queued" };
  renderSettings();
  renderOutput();
  const payload = {
    preset: project.key,
    ...project.settings,
    assets: Object.fromEntries(Object.entries(project.assets).map(([slot, asset]) => [slot, asset.data])),
  };
  if (project.zip) payload.sequences = project.zip.data;
  try {
    const { id } = await requestJSON("/api/jobs", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload), signal,
    });
    if (id == null || id === "") throw new Error("服务未返回任务编号。");
    while (!signal.aborted) {
      const job = await requestJSON("/api/jobs/" + encodeURIComponent(id), { signal, cache: "no-store" });
      if (signal.aborted) break;
      if (job.status === "error") throw new Error(job.message || "生成失败，请重试。");
      project.job = job;
      if (job.status === "ready") {
        const preview = localURL(job.preview);
        if (!preview) throw new Error("任务已完成，服务未返回可用的解码预览。");
        project.result = { ...job, preview, package: localURL(job.package), report: localURL(job.report), revision: project.revision };
        project.source = "generated";
        break;
      }
      if (job.status !== "queued" && job.status !== "running") throw new Error("服务返回了未知的任务状态。");
      if (project === active) renderOutput();
      await pollDelay(signal);
    }
  } catch (error) {
    if (!signal.aborted) project.job = {
      status: "error", message: error instanceof TypeError ? "无法连接本地服务，请确认服务正在运行后重试。" : error.message,
    };
  } finally {
    if (project.task === controller) {
      project.task = null;
      if (project === active) renderView();
    }
  }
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

function renderThumbnail(project, index) {
  const thumb = projectButtons[index].querySelector("video");
  thumb.poster = project.sample.poster || "";
  const source = project.sample.preview + "#t=0.15";
  if (thumb.getAttribute("src") !== source) thumb.src = source;
}

async function loadPresets() {
  try {
    const presets = await requestJSON("/api/presets");
    for (const [index, project] of Object.values(projects).entries()) {
      const preset = presets[project.key];
      if (!preset) continue;
      project.sample = {
        ...project.sample,
        preview: localURL(preset.preview) || localURL(preset.example_preview) || project.sample.preview,
        poster: localURL(preset.poster),
        package: localURL(preset.example_package),
        report: localURL(preset.example_report),
        zip: localURL(preset.source_zip),
        replacement: localURL(preset.replacement_png),
        bytes: preset.example_bytes,
        frames: preset.example_frames,
        fps: preset.example_fps ?? preset.fps ?? (preset.example_frames ? 40 : undefined),
        events: preset.example_events ?? preset.events,
      };
      renderThumbnail(project, index);
    }
    renderView();
  } catch {
    // The default sample routes are still playable if preset metadata is unavailable.
  }
}

for (const [key, label, min, max] of motion) {
  const row = document.createElement("div");
  row.className = "motion-row";
  row.innerHTML = '<div class="motion-label"><label></label><output></output></div><input class="range" type="range">';
  const input = row.querySelector("input");
  const value = row.querySelector("output");
  input.id = "motion-" + key;
  input.min = min;
  input.max = max;
  input.step = 0.01;
  value.htmlFor = input.id;
  row.querySelector("label").htmlFor = input.id;
  row.querySelector("label").textContent = label;
  input.addEventListener("input", () => {
    active.settings[key] = input.valueAsNumber;
    edit(active);
  });
  inputs.set(key, { input, value });
  $("motion-controls").append(row);
}

for (const [slot, label] of slots) {
  const tile = document.createElement("div");
  tile.innerHTML = '<button class="part-button" type="button"><span class="part-thumb" aria-hidden="true"><img alt="" hidden></span><span class="part-text"><strong></strong><small></small></span></button><input type="file" accept="image/png,.png" hidden>';
  const button = tile.querySelector("button");
  const picker = tile.querySelector("input");
  const img = tile.querySelector("img");
  const state = tile.querySelector("small");
  tile.querySelector("strong").textContent = label;
  button.setAttribute("aria-label", "替换" + label + " PNG");
  img.addEventListener("load", () => { img.hidden = false; });
  img.addEventListener("error", () => { img.hidden = true; });
  button.addEventListener("click", () => picker.click());
  picker.addEventListener("change", () => {
    const file = picker.files[0];
    picker.value = "";
    if (file) readImport(projects.ikaros, slot, () => ({ blob: file, name: file.name }));
  });
  parts.set(slot, { button, img, state });
  $("parts-grid").append(tile);
}

for (const [index, button] of projectButtons.entries()) {
  const project = projects[button.dataset.preset];
  renderThumbnail(project, index);
  button.addEventListener("click", () => {
    if (active !== project) {
      active = project;
      renderView();
    }
  });
}
for (const button of sourceButtons) {
  button.addEventListener("click", () => {
    active.source = button.dataset.source;
    renderView();
  });
}

$("reset-motion").addEventListener("click", () => { active.settings = defaults(); edit(active); });
$("reset-parts").addEventListener("click", () => {
  active.assets = {};
  active.pending.clear();
  active.inputError = "";
  edit(active);
});
$("reset-zip").addEventListener("click", () => {
  active.zip = null;
  active.pending.clear();
  active.inputError = "";
  edit(active);
});
$("reset-project").addEventListener("click", () => {
  active.task?.abort();
  active.task = null;
  active.job = null;
  active.result = null;
  active.source = "sample";
  active.settings = defaults();
  active.assets = {};
  active.zip = null;
  active.pending.clear();
  active.inputError = "";
  active.revision = 0;
  video.pause();
  renderView();
  if (mediaDuration()) video.currentTime = 0;
});
$("apply-example-wing").addEventListener("click", () => {
  const project = projects.ikaros;
  readImport(project, "wing", async () => {
    const response = await fetch(project.sample.replacement);
    if (!response.ok) throw new Error("示例翅膀加载失败，请重试。");
    return { blob: await response.blob(), name: "示例翅膀.png" };
  });
});
$("pick-zip").addEventListener("click", () => $("zip-input").click());
$("zip-input").addEventListener("change", (event) => {
  const file = event.target.files[0];
  event.target.value = "";
  if (file) readImport(projects.eyja, "zip", () => ({ blob: file, name: file.name }));
});
$("generate").addEventListener("click", generate);
$("retry-job").addEventListener("click", generate);

$("seek").addEventListener("input", (event) => {
  video.currentTime = event.target.valueAsNumber;
  updateTransport();
});
$("play").addEventListener("click", () => {
  if (video.paused) video.play().catch(() => {
    if (video.error) return;
    $("media-note").hidden = false;
    setText($("media-note"), "无法播放，请再次点击播放。");
  });
  else video.pause();
});
for (const event of ["timeupdate", "play", "pause", "ended"]) video.addEventListener(event, updateTransport);
for (const event of ["loadedmetadata", "durationchange"]) video.addEventListener(event, renderTimeline);
video.addEventListener("loadeddata", () => {
  $("media-note").hidden = true;
  if (shown.resume) {
    shown.resume = false;
    video.play().catch(() => {});
  }
  updateTransport();
});
video.addEventListener("playing", () => { $("media-note").hidden = true; });
video.addEventListener("error", () => {
  if (!video.error) return;
  if (shown.fallback) {
    const fallback = shown.fallback;
    shown.fallback = "";
    openVideo(fallback, shown.resume);
    return;
  }
  $("media-note").hidden = false;
  setText($("media-note"), "预览加载失败，请切换来源或重新生成。");
  updateTransport();
});

renderView();
loadPresets();
