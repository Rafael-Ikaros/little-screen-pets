"use strict";

function createVideoStudio({ renderToolbar, listProjects, remember, isVisible }) {
  const DEMO_URL = "/samples/video-demo.gif";
  const JOBS_URL = "/api/video/jobs";
  const DEFAULTS = {
    fps: 24, fit: "cover", dx: 0, dy: 0, scale: 1, background: "#000000",
    start_sec: 0, end_sec: null, palette_mode: "adaptive", delta_threshold: 0, seamless: false,
  };
  const fields = Object.fromEntries(Object.keys(DEFAULTS).map((key) => [key, $("video-" + key.replaceAll("_", "-"))]));
  const sourceCanvas = $("video-canvas");
  const context = sourceCanvas.getContext("2d");
  const estimateCanvas = $("video-quantized-canvas");
  const estimateContext = estimateCanvas.getContext("2d");
  const decoded = $("video-preview");
  const player = makePlayer();
  let draft = newDraft();
  let objectURL = "";
  let sourceLoad;
  let sourceImage;
  let previewMessage = "";
  let pane = "source";
  let previewTick = 0;
  let previewEnd = 0;
  let task;
  let result;
  let estimate;
  let projectOpening = false;

  function newDraft(project) {
    return {
      id: project?.id || null, name: project?.name ?? "纯视频工程",
      options: { ...DEFAULTS, ...project?.options }, filename: project?.filename ?? null,
      sourceURL: localURL(project?.source_url), file: null,
      demo: Boolean(project && !project.source_url && !project.filename),
      revision: 0, dirty: !project, status: "", saving: false,
    };
  }

  function makePlayer() {
    const media = document.createElement("video");
    media.preload = "auto";
    media.muted = true;
    media.playsInline = true;
    return media;
  }

  function releaseMedia(media) {
    media.pause();
    media.removeAttribute("src");
    media.load();
  }

  function sourceKind(filename) {
    const extension = filename?.split(".").pop()?.toLowerCase();
    if (["mp4", "webm", "mov"].includes(extension)) return "browser";
    if (["gif", "webp", "apng", "png", "zip"].includes(extension)) return "file";
    return "";
  }

  function hasSource() {
    return Boolean(draft.demo || draft.file || draft.sourceURL);
  }

  function editsLocked() {
    return Boolean(draft.saving || task?.controller || task?.id);
  }

  function syncToolbar(opening) {
    projectOpening = opening;
    $("preset").value = "video";
    if (document.activeElement !== $("project-name")) $("project-name").value = draft.name;
    $("projects").value = draft.id || "";
    $("project-name").readOnly = draft.saving;
    $("save-project").disabled = opening || editsLocked() || !hasSource();
    $("reset-project").disabled = opening || editsLocked();
    $("video-generate").disabled = opening || editsLocked() || !hasSource();
    $("project-status").textContent = draft.status || (draft.dirty ? "当前视频工程有未保存的内容" : "工程已保存");
    $("video-settings").disabled = opening || editsLocked();
    syncClipActions();
  }

  function setStatus(value) {
    draft.status = value;
    renderToolbar();
  }

  function markEdited() {
    draft.revision++;
    draft.dirty = true;
    draft.status = "";
    if (!editsLocked()) task = null;
    renderToolbar();
    renderJob();
  }

  function writeFields() {
    for (const [key, input] of Object.entries(fields)) {
      if (input.type === "checkbox") input.checked = draft.options[key];
      else input.value = draft.options[key] ?? "";
    }
  }

  function readFields() {
    for (const input of Object.values(fields)) {
      if (!input.reportValidity()) throw new Error("请检查视频参数。");
    }
    const options = { ...draft.options };
    if (options.end_sec !== null && options.end_sec <= options.start_sec) {
      fields.end_sec.focus();
      throw new Error("结束时间须晚于起始时间。");
    }
    return options;
  }

  function setName(value) {
    draft.name = value;
    draft.dirty = true;
    draft.status = "";
    renderToolbar();
  }

  async function request(url, { method = "GET", body, type, signal } = {}) {
    const response = await fetch(url, {
      method, body, signal, cache: "no-store",
      headers: type ? { "Content-Type": type } : undefined,
    });
    if (!response.ok) {
      const value = await response.json().catch(() => ({}));
      const detail = Array.isArray(value.detail) ? value.detail.map((issue) => issue.msg).join("；") : value.detail;
      throw Object.assign(new Error(value.message || detail || "本地服务返回 HTTP " + response.status), { status: response.status, url });
    }
    return response;
  }

  async function save() {
    if ($("save-project").disabled) return;
    const name = draft.name.trim();
    if (!name) {
      setStatus("请填写工程名称。");
      $("project-name").focus();
      return;
    }
    let options;
    try { options = readFields(); }
    catch (error) { setStatus(error.message); return; }

    const manifest = { id: draft.id, name, preset: "video", filename: draft.filename, options };
    const media = draft.demo ? "demo" : draft.file ? "upload" : "keep";
    draft.saving = true;
    setStatus("正在保存视频工程…");
    try {
      const query = new URLSearchParams({ manifest: JSON.stringify(manifest), media });
      const response = await request("/api/video/projects?" + query, {
        method: "POST", body: draft.file || undefined, type: draft.file ? "application/octet-stream" : undefined,
      });
      const saved = await response.json();
      if (!saved.id || saved.preset !== "video" || (!draft.demo && !localURL(saved.source_url))) {
        throw new Error("服务未返回完整的已保存视频工程。");
      }
      const revision = draft.revision;
      draft = newDraft(saved);
      draft.revision = revision;
      draft.saving = true;
      writeFields();
      if (media === "upload") loadSource();
      if (isVisible()) remember(draft);
      draft.status = "已保存「" + draft.name + "」";
      try { await listProjects(); }
      catch { draft.status += " 工程列表暂时无法刷新。"; }
    } catch (error) {
      draft.status = message(error);
    } finally {
      draft.saving = false;
      renderToolbar();
    }
  }

  function replace(project) {
    if (editsLocked()) throw new Error("请先完成或取消当前视频导出或保存。");
    draft = newDraft(project);
    task = result = null;
    writeFields();
    decoded.removeAttribute("src");
    decoded.load();
    note("video-copy-status", "");
    loadSource();
    renderJob();
  }

  function fill(ctx, media, width, height, options) {
    const ratio = (options.fit === "cover" ? Math.max : Math.min)(SIDE / width, SIDE / height) * options.scale;
    const w = width * ratio;
    const h = height * ratio;
    ctx.fillStyle = options.background;
    ctx.fillRect(0, 0, SIDE, SIDE);
    ctx.drawImage(media, (SIDE - w) / 2 + options.dx, (SIDE - h) / 2 + options.dy, w, h);
  }

  function paintSource() {
    if (sourceImage) fill(context, sourceImage, sourceImage.naturalWidth, sourceImage.naturalHeight, draft.options);
    else if (player.readyState >= 2) fill(context, player, player.videoWidth, player.videoHeight, draft.options);
    else {
      context.fillStyle = draft.options.background;
      context.fillRect(0, 0, SIDE, SIDE);
    }
    $("video-time").textContent = player.currentTime.toFixed(2) + " s";
    $("video-seek").value = player.currentTime;
  }

  function showPane(next) {
    if (next !== "quantized" || estimate?.error) clearEstimate(next !== "quantized");
    pane = next;
    stopSample();
    decoded.pause();
    buttonState($("video-show-source"), pane === "source");
    buttonState($("video-show-quantized"), pane === "quantized");
    buttonState($("video-show-output"), pane === "output");
    updatePreview();
  }

  function frameReady() {
    return Boolean(sourceImage || (player.readyState >= 2 && !player.seeking && player.paused));
  }

  function updatePreview() {
    const sourcePane = pane !== "output";
    const hasClock = sourcePane && player.readyState >= 1 && !player.error;
    $("video-transport").hidden = !hasClock;
    $("video-seek").disabled = !Number.isFinite(player.duration);
    $("video-seek").max = Number.isFinite(player.duration) ? player.duration : 0;
    $("video-show-quantized").disabled = pane !== "quantized" && !frameReady();
    $("video-estimate-caption").hidden = pane !== "quantized";
    syncClipActions();

    if (sourcePane) paintSource();
    if (pane === "quantized") requestEstimate();
    const showEstimate = pane === "quantized" && frameReady() && estimate?.ready;
    sourceCanvas.hidden = !sourcePane || Boolean(showEstimate);
    estimateCanvas.hidden = !showEstimate;
    decoded.hidden = sourcePane;
    const text = pane === "output" ? (decoded.error ? "外闪解码 WebM 加载失败。" : "") :
      pane === "quantized" && frameReady() ? (estimate?.error || (showEstimate ? "" : "正在估算本帧的 256 色…")) :
      previewMessage;
    note("video-preview-note", text);
  }

  function clearEstimate(keepReady = false) {
    if (keepReady && estimate?.ready) return;
    estimate?.controller.abort();
    estimate = null;
  }

  function requestEstimate() {
    if (!frameReady() || !isVisible()) {
      clearEstimate(true);
      return;
    }
    const { fit, dx, dy, scale, background } = draft.options;
    const key = JSON.stringify([sourceImage ? "poster" : player.currentTime, fit, dx, dy, scale, background]);
    if (estimate?.key === key) return;
    clearEstimate();
    const controller = new AbortController();
    const work = { key, controller };
    estimate = work;
    const timer = setTimeout(async () => {
      const { signal } = controller;
      try {
        const body = await encodeFrame(sourceCanvas, signal);
        const response = await request("/api/video/quantize", { method: "POST", type: "image/png", body, signal });
        const image = await createImageBitmap(await response.blob());
        try {
          signal.throwIfAborted();
          estimateContext.clearRect(0, 0, SIDE, SIDE);
          estimateContext.drawImage(image, 0, 0, SIDE, SIDE);
          work.ready = true;
        } finally {
          image.close();
        }
      } catch (error) {
        if (signal.aborted) return;
        work.error = "单帧估色失败。再次点击「本帧 256 色」可重试。" + message(error);
      }
      updatePreview();
    }, 120);
    controller.signal.addEventListener("abort", () => clearTimeout(timer), { once: true });
  }

  function syncClipActions() {
    const canSet = pane !== "output" && player.readyState >= 2 && !player.seeking && !editsLocked() && !projectOpening;
    $("video-set-start").disabled = !canSet;
    $("video-set-end").disabled = !canSet || player.currentTime === 0;
  }

  function setClipPoint(key) {
    if (projectOpening || editsLocked() || player.readyState < 2 || player.seeking) return;
    stopSample();
    const time = Math.round(player.currentTime * 1e6) / 1e6;
    if (key === "end_sec" && time <= 0) return;
    fields[key].value = time;
    fields[key].dispatchEvent(new Event("input", { bubbles: true }));
  }

  function stopSample() {
    cancelAnimationFrame(previewTick);
    previewTick = 0;
    previewEnd = 0;
    player.pause();
    $("video-play").textContent = "预览片段";
  }

  function sampleClock() {
    paintSource();
    if (player.paused || player.currentTime >= previewEnd) {
      stopSample();
      updatePreview();
    }
    else previewTick = requestAnimationFrame(sampleClock);
  }

  async function playSample() {
    if (previewEnd) { stopSample(); updatePreview(); return; }
    if (pane === "quantized") showPane("source");
    const token = sourceLoad;
    try {
      const { start, end } = clipBounds(draft.options, player.duration);
      if (player.currentTime < start || player.currentTime >= end) player.currentTime = start;
      previewEnd = Math.min(end, player.currentTime + 5);
      await player.play();
      if (token !== sourceLoad || !previewEnd || !isVisible() || pane !== "source") return;
      previewMessage = "";
      $("video-play").textContent = "暂停预览";
      updatePreview();
      previewTick = requestAnimationFrame(sampleClock);
    } catch (error) {
      if (token === sourceLoad && previewEnd) {
        stopSample();
        previewMessage = error.message;
        updatePreview();
      } else if (token === sourceLoad && !player.error && error.name !== "AbortError") {
        previewMessage = error.message;
        updatePreview();
      }
    }
  }

  function show() {
    updatePreview();
  }

  function pause() {
    clearEstimate(true);
    stopSample();
    decoded.pause();
  }

  function loadSource() {
    clearEstimate();
    sourceLoad?.abort();
    sourceLoad = new AbortController();
    releaseMedia(player);
    if (objectURL) URL.revokeObjectURL(objectURL);
    objectURL = draft.file ? URL.createObjectURL(draft.file) : "";
    sourceImage = null;
    previewMessage = "请选择视频素材。";
    $("video-filename").textContent = draft.demo ? "内置示例 · video-demo.gif" : draft.filename || "尚未选择素材";
    showPane("source");

    const url = draft.demo ? DEMO_URL : objectURL || draft.sourceURL;
    if (!url) return;
    previewMessage = "正在加载源素材…";
    updatePreview();
    if (sourceKind(draft.filename) === "browser") {
      player.src = url;
      return;
    }
    void loadPoster(url, draft.file, draft.filename, sourceLoad.signal);
  }

  async function loadPoster(url, file, filename, signal) {
    let posterURL;
    try {
      if (/\.zip$/i.test(filename || "")) {
        const zip = file || await (await request(url, { signal })).blob();
        const poster = await zipPoster(zip);
        signal.throwIfAborted();
        posterURL = URL.createObjectURL(poster);
      }
      const image = new Image();
      image.src = posterURL || url;
      await image.decode();
      signal.throwIfAborted();
      sourceImage = image;
      previewMessage = "";
      updatePreview();
      $("video-filename").textContent += " · 首帧预览";
    } catch {
      if (!signal.aborted) {
        previewMessage = "源素材无法显示首帧，导出时将继续处理原文件。";
        updatePreview();
      }
    } finally {
      if (posterURL) URL.revokeObjectURL(posterURL);
    }
  }

  // Read only the ZIP directory and the first numbered PNG from a local file.
  async function zipPoster(zip) {
    const tail = new DataView(await zip.slice(Math.max(0, zip.size - 65_557)).arrayBuffer());
    let end = tail.byteLength - 22;
    while (end >= 0 && (tail.getUint32(end, true) !== 0x06054b50 ||
        end + 22 + tail.getUint16(end + 20, true) !== tail.byteLength)) end--;
    if (end < 0) throw new Error("无有效 ZIP 目录");
    const size = tail.getUint32(end + 12, true);
    const offset = tail.getUint32(end + 16, true);
    if (offset + size > zip.size) throw new Error("无有效 ZIP 目录");
    const directory = await zip.slice(offset, offset + size).arrayBuffer();
    const data = new DataView(directory);
    const decoder = new TextDecoder();
    let first;
    for (let i = 0; i + 46 <= data.byteLength && data.getUint32(i, true) === 0x02014b50;) {
      const nameSize = data.getUint16(i + 28, true);
      const name = decoder.decode(new Uint8Array(directory, i + 46, nameSize));
      if (/\d+\.png$/i.test(name) && !name.startsWith("__MACOSX/") &&
          (!first || name.localeCompare(first.name, undefined, { numeric: true }) < 0)) {
        first = { name, method: data.getUint16(i + 10, true), size: data.getUint32(i + 20, true), offset: data.getUint32(i + 42, true) };
      }
      i += 46 + nameSize + data.getUint16(i + 30, true) + data.getUint16(i + 32, true);
    }
    if (!first) throw new Error("ZIP 内无编号 PNG");
    const header = new DataView(await zip.slice(first.offset, first.offset + 30).arrayBuffer());
    if (header.getUint32(0, true) !== 0x04034b50) throw new Error("无有效 PNG 条目");
    const start = first.offset + 30 + header.getUint16(26, true) + header.getUint16(28, true);
    const compressed = zip.slice(start, start + first.size, "image/png");
    if (first.method === 0) return compressed;
    if (first.method !== 8) throw new Error("ZIP 压缩格式不支持预览");
    const stream = compressed.stream().pipeThrough(new DecompressionStream("deflate-raw"));
    return new Response(stream, { headers: { "Content-Type": "image/png" } }).blob();
  }

  function chooseSource(file, demo = false) {
    if (projectOpening || editsLocked()) return;
    if (file && !sourceKind(file.name)) {
      setStatus("请选择支持的视频、动图或 PNG 序列 ZIP。");
      return;
    }
    draft.file = file;
    draft.filename = file?.name ?? null;
    draft.sourceURL = "";
    draft.demo = demo;
    markEdited();
    loadSource();
  }

  function clipBounds(options, duration) {
    const start = options.start_sec;
    const end = options.end_sec ?? duration;
    if (!Number.isFinite(end)) throw new Error("无法读取视频时长，请填写结束时间。");
    if (end <= start || end > duration + 0.001) throw new Error("请将起止时间设在原片范围内。");
    return { start, end: Math.min(end, duration) };
  }

  function waitForMedia(media, events, ready, signal) {
    signal.throwIfAborted();
    if (media.error) return Promise.reject(new Error("浏览器无法解码该视频，请检查编码格式。"));
    if (ready()) return Promise.resolve();
    return new Promise((resolve, reject) => {
      const listeners = new AbortController();
      const options = { signal: listeners.signal };
      const finish = (error) => {
        clearTimeout(timer);
        listeners.abort();
        if (error) reject(error);
        else resolve();
      };
      const timer = setTimeout(() => finish(new Error("等待浏览器解码视频超时，可重试。")), 15_000);
      signal.addEventListener("abort", () => finish(signal.reason), options);
      media.addEventListener("error", () => finish(new Error("浏览器无法解码该视频，请检查编码格式。")), options);
      for (const event of events) media.addEventListener(event, () => {
        if (ready()) finish();
      }, options);
    });
  }

  async function seekFrame(media, time, signal) {
    if (Math.abs(media.currentTime - time) > 0.000001) media.currentTime = time;
    await waitForMedia(media, ["seeked", "loadeddata"], () => !media.seeking && media.readyState >= 2, signal);
    if (Math.abs(media.currentTime - time) > 0.002) throw new Error("已达到原片末尾，请缩短结束时间。");
  }

  function encodeFrame(target, signal) {
    return new Promise((resolve, reject) => {
      target.toBlob((blob) => {
        if (signal.aborted) reject(signal.reason);
        else if (blob) resolve(blob);
        else reject(new Error("无法生成 PNG 帧。"));
      }, "image/png");
    });
  }

  function jobURL(job) {
    return JOBS_URL + "/" + encodeURIComponent(job.id);
  }

  function progress(job, status, text) {
    job.status = status;
    job.text = text;
    renderJob();
  }

  async function jobStatus(job, signal) {
    return (await request(jobURL(job), { signal })).json();
  }

  async function uploadFrames(job, media, start, signal) {
    const target = document.createElement("canvas");
    target.width = target.height = SIDE;
    const ctx = target.getContext("2d", { alpha: false });
    for (; job.uploaded < job.config.frame_count; job.uploaded++) {
      await seekFrame(media, start + job.uploaded / job.config.fps, signal);
      fill(ctx, media, media.videoWidth, media.videoHeight, job.config);
      const blob = await encodeFrame(target, signal);
      await request(jobURL(job) + "/frames/" + job.uploaded, {
        method: "PUT", body: blob, type: "image/png", signal,
      });
      renderJob();
    }
  }

  async function compile(job, signal) {
    if (job.phase === "compile") {
      // A compile request can reach the server even when its reply is lost.
      if (job.compileSent) {
        const remote = await jobStatus(job, signal);
        if (remote.status !== "uploading") job.phase = "poll";
      }
      if (job.phase === "compile") {
        job.compileSent = true;
        await request(jobURL(job) + "/compile", { method: "POST", signal });
        job.phase = "poll";
      }
    }
    while (true) {
      const remote = await jobStatus(job, signal);
      if (remote.status === "ready") return remote;
      if (remote.status === "error") {
        job.id = null;
        throw new Error(remote.message || "视频编译失败。");
      }
      if (!["uploading", "queued", "running"].includes(remote.status)) throw new Error("服务返回了未知的导出状态。");
      progress(job, remote.status === "queued" ? "排队中" : "编译中", remote.message || "正在编译视频外闪包…");
      await waitForPoll(signal);
    }
  }

  function waitForPoll(signal) {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        signal.removeEventListener("abort", abort);
        resolve();
      }, 700);
      function abort() {
        clearTimeout(timer);
        reject(signal.reason);
      }
      signal.addEventListener("abort", abort, { once: true });
      if (signal.aborted) abort();
    });
  }

  async function runJob(job, signal) {
    let media;
    try {
      const type = job.config.source_type;
      if (type === "browser" && (!job.id || job.phase === "upload")) {
        media = makePlayer();
        media.src = objectURL || draft.sourceURL;
        await waitForMedia(media, ["loadedmetadata", "durationchange"], () => media.readyState >= 1, signal);
        const clip = clipBounds(job.config, media.duration);
        job.start = clip.start;
        if (!job.id) {
          job.config.frame_count = Math.ceil((clip.end - clip.start) * job.config.fps - 1e-9);
          if (!Number.isSafeInteger(job.config.frame_count) || job.config.frame_count < 2) {
            throw new Error("截取范围不足 2 帧，请延长片段或提高帧率。");
          }
        }
      }
      if (!job.id) {
        // Keep the create request alive long enough to get an ID for cancellation.
        signal.throwIfAborted();
        const response = await request(JOBS_URL, {
          method: "POST", type: "application/json", body: JSON.stringify(job.config), signal: AbortSignal.timeout(15_000),
        });
        const created = await response.json();
        if (!created.id) throw new Error("服务未返回视频任务编号。");
        job.id = created.id;
      }
      signal.throwIfAborted();
      if (job.phase === "upload") {
        if (type === "browser") {
          progress(job, "上传帧", "正在本机解码并逐帧上传 PNG…");
          await uploadFrames(job, media, job.start, signal);
          releaseMedia(media);
          media = null;
        } else if (type === "file") {
          progress(job, "上传素材", "正在上传原始素材…");
          const file = draft.file || await (await request(draft.sourceURL, { signal })).blob();
          await request(jobURL(job) + "/source", { method: "PUT", body: file, type: "application/octet-stream", signal });
        }
        job.phase = "compile";
      }
      progress(job, "编译中", "正在提交编译…");
      const remote = await compile(job, signal);
      signal.throwIfAborted();
      job.id = null;
      result = { ...remote, revision: draft.revision };
      const url = localURL(result.preview);
      if (url) decoded.src = url;
      else releaseMedia(decoded);
      note("video-copy-status", "");
      showPane(url ? "output" : "source");
      progress(job, "已完成", remote.message || "视频外闪包已就绪。");
    } catch (error) {
      if (signal.aborted) return;
      if (error.status === 404 && job.id && error.url?.startsWith(jobURL(job))) job.id = null;
      job.failed = true;
      progress(job, "导出失败", message(error));
    } finally {
      if (media) releaseMedia(media);
    }
  }

  function startJob(resume = false) {
    if (task?.controller || !hasSource()) return;
    if (!resume || !task?.id) {
      let options;
      try { options = readFields(); }
      catch (error) { setStatus(error.message); return; }
      const type = draft.demo ? "demo" : sourceKind(draft.filename);
      if (!type) { setStatus("工程缺少可识别的素材文件名。"); return; }
      task = {
        config: {
          ...options, source_type: type, filename: draft.filename || "video-demo.gif", frame_count: null,
        },
        phase: "upload", uploaded: 0,
      };
    }
    const job = task;
    job.failed = false;
    job.controller = new AbortController();
    stopSample();
    progress(job, "准备中", "正在准备视频素材…");
    renderToolbar();
    job.promise = runJob(job, job.controller.signal).finally(() => {
      if (job.canceling) return;
      job.controller = null;
      renderToolbar();
      renderJob();
    });
  }

  async function cancelJob() {
    const job = task;
    if (!job || job.canceling || (!job.id && !job.controller)) return;
    job.canceling = true;
    job.controller?.abort();
    progress(job, "正在取消", "正在取消视频任务…");
    await job.promise;
    try {
      if (job.id) await request(jobURL(job), { method: "DELETE", signal: AbortSignal.timeout(15_000) });
      job.id = null;
      progress(job, "已取消", "已取消导出，可重新开始。");
    } catch (error) {
      if (error.status === 404) {
        job.id = null;
        progress(job, "已取消", "已取消导出，可重新开始。");
      } else {
        progress(job, "取消失败", message(error));
      }
    } finally {
      job.controller = null;
      job.canceling = false;
      job.failed = false;
      renderToolbar();
      renderJob();
    }
  }

  function renderJob() {
    note("video-job-state", task?.status || "");
    const stale = result && result.revision !== draft.revision;
    $("video-job-message").textContent = (task?.text || "导出完成后可播放从 video.bin 解码的预览。") +
      (stale ? " 当前显示上次导出的结果。" : "");
    const active = Boolean(task?.controller || task?.id);
    const bar = $("video-job-progress");
    $("video-job-controls").hidden = !active && !task?.failed;
    bar.hidden = !task?.controller || task.canceling;
    if (task?.status === "上传帧") {
      bar.max = task.config.frame_count;
      bar.value = task.uploaded;
      $("video-job-message").textContent = task.text + " " + comma(task.uploaded) + " / " + comma(task.config.frame_count) + " 帧";
    } else bar.removeAttribute("value");
    $("video-cancel").hidden = !active;
    $("video-cancel").disabled = Boolean(task?.canceling);
    $("video-retry").hidden = !task?.failed || Boolean(task?.controller);
    $("video-results").hidden = !result;
    $("video-show-output").disabled = !localURL(result?.preview);
    if (!result) return;

    const address = flashAddress(result.flash_address);
    const available = address ? FLASH_BYTES - Number(address) : 0;
    const hasBytes = Number.isFinite(result.bytes);
    $("video-capacity").hidden = !hasBytes || !available;
    if (hasBytes && available) {
      $("video-capacity-bar").max = available;
      $("video-capacity-bar").value = result.bytes;
      $("video-capacity-usage").textContent = mib(result.bytes) + " / " + mib(available) +
        " · " + (result.bytes / available * 100).toFixed(1) + "%";
    }
    const values = [];
    if (hasBytes) values.push(["包大小", comma(result.bytes) + " B"]);
    if (Number.isFinite(result.frames)) values.push(["帧数", comma(result.frames) + " / " + result.fps + " FPS"]);
    if (result.crc32 != null) {
      const crc = typeof result.crc32 === "number" ? result.crc32.toString(16).padStart(8, "0") : String(result.crc32).replace(/^0x/i, "");
      values.push(["CRC32（payload）", "0x" + crc.toUpperCase()]);
    }
    if (Number.isFinite(result.max_wire_us) && result.fps > 0) {
      values.push(["最重帧 SPI 传输估算", (result.max_wire_us / 1000).toFixed(2) + " / " + (1000 / result.fps).toFixed(2) + " ms"]);
    }
    if (Number.isInteger(result.over_budget_frames)) values.push(["超 SPI 预算帧", comma(result.over_budget_frames)]);
    if (address) values.push(["外闪起址", address]);
    metrics("video-output-metrics", values);
    const warnings = [];
    if (available && result.bytes > available) warnings.push("视频包超出 16 MiB NOR 可用素材区。");
    if (result.over_budget_frames > 0) warnings.push("部分帧超过单帧 SPI 时间预算，可降低帧率或调整内容后重试。");
    note("video-budget-warning", warnings.join(" "));
    link("video-package-link", result.package);
    link("video-report-link", result.report);
    link("video-firmware-link", result.firmware);
    $("video-write-guide").hidden = !address || !localURL(result.package);
    $("video-write-command").textContent = writeCommand("video.bin", address);
  }

  for (const [key, input] of Object.entries(fields)) {
    input.addEventListener("input", () => {
      if (!input.validity.valid) return;
      draft.options[key] = input.type === "checkbox" ? input.checked :
        input.type === "number" ? (input.value === "" ? null : input.valueAsNumber) : input.value;
      markEdited();
      if (key === "start_sec" || key === "end_sec") stopSample();
      if (key === "start_sec" && player.readyState >= 1 && draft.options.start_sec < player.duration &&
          Math.abs(player.currentTime - draft.options.start_sec) > 0.000001) {
        player.currentTime = draft.options.start_sec;
      }
      updatePreview();
    });
  }

  for (const event of ["loadeddata", "seeking", "seeked", "durationchange", "timeupdate"]) {
    player.addEventListener(event, () => {
      if (player.readyState >= 2 && previewMessage === "正在加载源素材…") previewMessage = "";
      if (isVisible() && pane !== "output") updatePreview();
    });
  }
  player.addEventListener("loadedmetadata", () => {
    if (draft.options.start_sec > 0 && draft.options.start_sec < player.duration) player.currentTime = draft.options.start_sec;
    updatePreview();
  });
  player.addEventListener("error", () => {
    if (!player.error) return;
    previewMessage = "浏览器无法解码该视频，请检查编码格式。";
    updatePreview();
  });
  player.addEventListener("ended", () => { stopSample(); updatePreview(); });
  $("video-pick").addEventListener("click", () => $("video-input").click());
  $("video-input").addEventListener("change", (event) => {
    const file = event.target.files[0];
    event.target.value = "";
    if (file) chooseSource(file);
  });
  const dropZone = $("video-drop-zone");
  for (const type of ["dragenter", "dragover"]) {
    dropZone.addEventListener(type, (event) => {
      if (!event.dataTransfer.types.includes("Files")) return;
      event.preventDefault();
      const canDrop = !projectOpening && !editsLocked();
      event.dataTransfer.dropEffect = canDrop ? "copy" : "none";
      dropZone.classList.toggle("dragging", canDrop);
    });
  }
  dropZone.addEventListener("dragleave", (event) => {
    if (!dropZone.contains(event.relatedTarget)) dropZone.classList.remove("dragging");
  });
  dropZone.addEventListener("drop", (event) => {
    event.preventDefault();
    dropZone.classList.remove("dragging");
    if (projectOpening || editsLocked()) return;
    const { files } = event.dataTransfer;
    if (files.length === 1) chooseSource(files[0]);
    else if (files.length > 1) setStatus("请一次拖入一个素材文件。");
  });
  $("video-demo").addEventListener("click", () => chooseSource(null, true));
  $("video-show-source").addEventListener("click", () => showPane("source"));
  $("video-show-quantized").addEventListener("click", () => showPane("quantized"));
  $("video-set-start").addEventListener("click", () => setClipPoint("start_sec"));
  $("video-set-end").addEventListener("click", () => setClipPoint("end_sec"));
  $("video-show-output").addEventListener("click", () => showPane("output"));
  $("video-play").addEventListener("click", playSample);
  $("video-seek").addEventListener("input", (event) => {
    stopSample();
    player.currentTime = event.target.valueAsNumber;
    updatePreview();
  });
  decoded.addEventListener("error", updatePreview);
  decoded.addEventListener("loadeddata", updatePreview);
  document.addEventListener("visibilitychange", () => { if (document.hidden) pause(); });
  $("video-generate").addEventListener("click", () => startJob());
  $("video-retry").addEventListener("click", () => startJob(true));
  $("video-cancel").addEventListener("click", cancelJob);
  $("video-copy-command").addEventListener("click", () => copyWriteCommand("video-write-command").then(
    (status) => note("video-copy-status", status),
  ));
  writeFields();
  updatePreview();

  return { syncToolbar, show, pause, save, replace, setName, setStatus, project: () => draft };
}
