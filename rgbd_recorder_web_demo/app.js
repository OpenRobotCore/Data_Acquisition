"use strict";

const field = (id) => document.getElementById(id);
const radios = Array.from(document.querySelectorAll("input[name=scene]"));
const scenes = { "000": "测试", "001": "取线", "002": "摆线", "003": "插接" };
const states = {
  idle: "待开始", starting: "等待首帧", recording: "采集中", stopping: "正在保存",
  completed: "已保存", failed: "采集失败", incomplete: "未完成", offline: "连接中断",
};
const errors = {
  unauthorized: "请在连接设置中填写有效的 API 令牌。",
  busy: "另一场采集正在运行。",
  invalid_scene: "请选择有效场景。",
  recorder_unavailable: "ROS 采集后端未连接。",
  recorder_timeout: "采集后端响应超时，可重试。",
  preview_unavailable: "等待相机 RGB 画面…",
};
const dateFormat = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});
let token = "";
let selectedScene = "";
let selectedEpisode = "";
let pendingStart = null;
let active = null;
let lastResult = null;
let sampledAt = 0;
let online = false;
let busy = "";
let polling = false;
let statusVersion = 0;
let historyVersion = 0;
let connectionProblem = "";
let actionProblem = "";
const preview = field("preview");
const previewImage = field("preview-image");
let previewSession = null;
let previewUrl = "";

function optionalText(id, value) {
  const element = field(id);
  if (element.textContent !== value) element.textContent = value;
  element.hidden = !value;
}

function showProblem() {
  optionalText("notice", actionProblem || connectionProblem);
}

function reportProblem(error) {
  actionProblem = error.message;
  showProblem();
}

async function request(path, { signal, ...options } = {}) {
  const headers = { ...(options.headers || {}) };
  if (token) headers.Authorization = "Bearer " + token;
  const controller = new AbortController();
  const cancel = () => controller.abort();
  if (signal?.aborted) cancel();
  signal?.addEventListener("abort", cancel, { once: true });
  const timer = setTimeout(() => controller.abort(), 8000);
  let response;
  try {
    response = await fetch(path, { ...options, headers, cache: "no-store", signal: controller.signal });
  } catch (error) {
    if (error.name === "AbortError") throw new Error("采集接口响应超时，可重试。");
    throw new Error("无法连接采集服务。");
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", cancel);
  }
  if (!response.ok) {
    const problem = await response.json().catch(() => ({}));
    const error = new Error(errors[problem.error] || problem.message || ("HTTP " + response.status));
    error.status = response.status;
    throw error;
  }
  return response;
}

async function json(path, options) {
  return (await request(path, options)).json();
}

function clearPreviewImage() {
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = "";
  previewImage.removeAttribute("src");
  previewImage.hidden = true;
}

async function refreshPreview(session) {
  let delay = 0;
  try {
    const query = session.frameId ? "?after=" + encodeURIComponent(session.frameId) : "";
    const response = await request("/v1/preview/rgb" + query, { signal: session.controller.signal });
    if (previewSession !== session) return;
    if (response.status === 200) {
      const frame = await response.blob();
      if (previewSession !== session) return;
      session.frameId = response.headers.get("X-RGBD-Preview-Frame");
      delay = session.frameId ? 0 : 300;
      const previous = previewUrl;
      previewUrl = URL.createObjectURL(frame);
      previewImage.src = previewUrl;
      previewImage.hidden = false;
      if (previous) URL.revokeObjectURL(previous);
      optionalText("preview-status", "");
    }
  } catch (error) {
    if (previewSession !== session) return;
    delay = error.status === 503 ? 250 : 1000;
    session.frameId = null;
    clearPreviewImage();
    optionalText("preview-status", error.message);
  }
  session.timer = setTimeout(() => refreshPreview(session), delay);
}

function updatePreview() {
  preview.querySelector(".preview-toggle").textContent = preview.open ? "收起预览" : "打开预览";
  if (preview.open && !document.hidden) {
    if (!previewSession) {
      previewSession = { controller: new AbortController(), timer: null, frameId: null };
      optionalText("preview-status", "等待相机 RGB 画面…");
      refreshPreview(previewSession);
    }
    return;
  }
  if (previewSession) {
    previewSession.controller.abort();
    clearTimeout(previewSession.timer);
    previewSession = null;
  }
  clearPreviewImage();
  optionalText("preview-status", "");
}

preview.addEventListener("toggle", updatePreview);
document.addEventListener("visibilitychange", updatePreview);

function episodePath(id) {
  return "/v1/episodes/" + encodeURIComponent(id);
}

function formatDuration(value) {
  const seconds = Math.max(0, Math.floor(Number(value) || 0));
  return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map((part) => String(part).padStart(2, "0")).join(":");
}

function formatStart(value) {
  if (!value) return "";
  const time = new Date(value);
  return Number.isNaN(time.getTime()) ? "" : dateFormat.format(time);
}

function isActive(episode) {
  return episode?.state === "starting" || episode?.state === "recording";
}

function track(episode) {
  active = isActive(episode) ? episode : null;
  sampledAt = performance.now();
}

function liveElapsed() {
  if (!active) return lastResult?.elapsed_sec || 0;
  return (active.elapsed_sec || 0) + (online ? (performance.now() - sampledAt) / 1000 : 0);
}

function showStatus() {
  const shown = active || lastResult;
  const selected = active?.scene_code || selectedScene;
  const state = busy === "stop" ? "stopping" : active && !online ? "offline" : shown?.state || "idle";
  const connection = field("connection");
  if (connection.dataset.online !== String(online)) {
    connection.textContent = online ? "已连接" : "未连接";
    connection.dataset.online = String(online);
  }
  const indicator = field("state");
  if (indicator.dataset.state !== state) {
    indicator.textContent = states[state];
    indicator.dataset.state = state;
  }
  field("session-title").textContent = active || !shown ? "当前场次" : "上次采集";
  field("frames").textContent = shown?.saved_frames ?? 0;
  field("elapsed").textContent = formatDuration(liveElapsed());
  const scene = shown?.scene_name || scenes[shown?.scene_code];
  optionalText("episode", shown?.episode_id ? [scene, shown.episode_id].filter(Boolean).join(" · ") : "");
  const started = formatStart(shown?.started_at);
  optionalText("started-at", started ? "开始于 " + started : "");
  const frameGap = active?.last_frame_age_sec;
  let sessionNote = "";
  if (online && state === "recording" && frameGap != null && frameGap > 3) {
    sessionNote = "等待新的 RGB-D 帧";
  } else if (state === "failed") {
    sessionNote = shown.last_error || (shown.saved_frames ? "场次未完整保存" : "本次没有保存有效的 RGB-D 帧");
  }
  optionalText("session-note", sessionNote);

  for (const radio of radios) radio.checked = radio.value === selected;
  field("scenes").disabled = Boolean(active) || busy === "start" || busy === "stop";
  const start = field("start");
  const stop = field("stop");
  start.hidden = Boolean(active);
  start.disabled = !selectedScene || !online || Boolean(active) || Boolean(busy);
  start.textContent = busy === "start" ? "正在开始…" : selectedScene ? "开始采集" : "请先选择场景";
  stop.hidden = !active;
  stop.disabled = !active || !online || Boolean(busy);
  stop.textContent = busy === "stop" ? "正在保存…" : "停止并保存";
  showProblem();
}

function showTokenControls(show) {
  for (const control of field("auth-form").querySelectorAll("label, input, button")) control.hidden = !show;
}

async function refreshStatus() {
  if (polling || busy) return;
  polling = true;
  const version = statusVersion;
  try {
    const { recorders: [device] } = await json("/v1/recorders");
    if (version !== statusVersion) return;
    online = Boolean(device?.online);
    connectionProblem = "";
    if (device) {
      showTokenControls(device.auth_required !== false);
      const free = Number.isFinite(device.free_bytes) ? " · 可用空间 " + (device.free_bytes / 1e9).toFixed(1) + " GB" : "";
      field("device").textContent = device.device_id + free;
    }
    if (online) {
      const previous = active;
      track(device.status);
      if (previous && (!active || previous.episode_id !== active.episode_id)) {
        refreshHistory().catch(reportProblem);
      }
    }
  } catch (error) {
    if (version !== statusVersion) return;
    online = false;
    if (error.status === 401) showTokenControls(true);
    connectionProblem = error.message;
  } finally {
    polling = false;
    showStatus();
  }
}

function markSelection() {
  for (const button of field("episodes").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset.episode === selectedEpisode));
  }
}

async function refreshHistory() {
  const version = ++historyVersion;
  const { episodes } = await json("/v1/episodes");
  if (version !== historyVersion) return;
  lastResult = episodes[0] || null;
  showStatus();
  const list = field("episodes");
  list.replaceChildren();
  if (!episodes.length) {
    const empty = document.createElement("li");
    empty.className = "empty";
    empty.textContent = "暂无采集记录";
    list.append(empty);
  }
  for (const episode of episodes) {
    const row = document.createElement("li");
    const button = document.createElement("button");
    const details = document.createElement("small");
    const started = formatStart(episode.started_at) || episode.episode_id;
    details.textContent = [started, episode.saved_frames + " 组", formatDuration(episode.elapsed_sec),
      episode.local_retention?.data ? "原始帧已归档" : ""].filter(Boolean).join(" · ");
    button.className = "secondary";
    button.dataset.episode = episode.episode_id;
    button.textContent = (episode.scene_name || scenes[episode.scene_code] || "采集") + " · " + states[episode.state];
    button.append(details);
    button.addEventListener("click", () => openEpisode(episode.episode_id).catch(reportProblem));
    row.append(button);
    list.append(row);
  }
  markSelection();
}

async function openEpisode(id) {
  selectedEpisode = id;
  markSelection();
  field("detail").hidden = true;
  const base = episodePath(id);
  const [episode, artifacts] = await Promise.all([json(base), json(base + "/artifacts")]);
  if (selectedEpisode !== id) return;
  field("detail-title").textContent = id;
  field("result").value = episode.label?.result || "unknown";
  field("notes").value = episode.label?.notes || "";
  const list = field("artifacts");
  list.replaceChildren();
  for (const file of artifacts.files) {
    const item = document.createElement("button");
    item.className = "secondary";
    item.textContent = file.path;
    item.addEventListener("click", () => download(file).catch(reportProblem));
    list.append(item);
  }
  field("detail").hidden = false;
}

async function download(file) {
  const blob = await (await request(file.url)).blob();
  const href = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = href;
  link.download = file.path.split("/").pop();
  link.click();
  setTimeout(() => URL.revokeObjectURL(href), 1000);
}

function makeKey() {
  const numbers = crypto.getRandomValues(new Uint32Array(4));
  return Array.from(numbers, (value) => value.toString(16).padStart(8, "0")).join("");
}

function action(name, operation) {
  return async (event) => {
    event.preventDefault();
    if (busy) return;
    busy = name;
    statusVersion++;
    actionProblem = "";
    showStatus();
    try {
      await operation();
    } catch (error) {
      reportProblem(error);
    } finally {
      busy = "";
      showStatus();
      refreshStatus();
    }
  };
}

for (const radio of radios) {
  radio.addEventListener("change", () => {
    selectedScene = radio.value;
    showStatus();
  });
}

field("auth-form").addEventListener("submit", action("connect", async () => {
  token = field("token").value.trim();
  connectionProblem = "";
  await refreshHistory();
  field("auth-form").closest("details").open = false;
}));

field("start").addEventListener("click", action("start", async () => {
  if (!online || active || !selectedScene) return;
  const scene = selectedScene;
  if (!pendingStart || pendingStart.scene !== scene) pendingStart = { scene, key: makeKey() };
  try {
    const result = await json("/v1/episodes", {
      method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": pendingStart.key },
      body: JSON.stringify({ scene_code: scene }),
    });
    pendingStart = null;
    preview.open = false;
    updatePreview();
    track(result);
    if (!active) {
      lastResult = result;
      refreshHistory().catch(reportProblem);
    }
  } catch (error) {
    if (error.status && error.status < 500) pendingStart = null;
    throw error;
  }
}));

field("stop").addEventListener("click", action("stop", async () => {
  if (!online || !active) return;
  lastResult = await json(episodePath(active.episode_id) + "/stop", { method: "POST" });
  track(null);
  refreshHistory().catch(reportProblem);
}));

field("label-form").addEventListener("submit", action("label", async () => {
  const id = selectedEpisode;
  await json(episodePath(id), {
    method: "PATCH", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ result: field("result").value, notes: field("notes").value }),
  });
  await refreshHistory();
}));

field("refresh").addEventListener("click", () => {
  actionProblem = "";
  showProblem();
  refreshHistory().catch(reportProblem);
});

refreshStatus();
refreshHistory().catch(reportProblem);
setInterval(refreshStatus, 1000);
setInterval(() => { field("elapsed").textContent = formatDuration(liveElapsed()); }, 250);
