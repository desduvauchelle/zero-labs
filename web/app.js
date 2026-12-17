// Local voice studio UI. Plain ES module, no dependencies. Talks only to the local API (docs/architecture.md).

const TOKEN = new URLSearchParams(location.search).get("token") || "";
const MAX_CHARS = 5000;
const MAX_FILE = 25 * 1024 * 1024;
const $ = (id) => document.getElementById(id);

const state = {
  status: null,
  voices: [],
  selected: localStorage.getItem("voice.selected") || null,
  generating: false,
  history: [],
  current: null, // entry shown in the result card
  connectionLost: false,
  voicesLoadedForModel: false,
};

// ---------- helpers ----------
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === false || v == null) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null) el.append(kid);
  return el;
}
const ICONS = {
  play: '<path d="M8 5.5v13l11-6.5z" fill="currentColor"/>',
  stop: '<path d="M7 7h10v10H7z" fill="currentColor"/>',
  trash: '<path d="M5 7h14M10 7V5h4v2m-6 0l1 12h6l1-12M10 11v5M14 11v5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" fill="none"/>',
  download: '<path d="M12 4v11m0 0l-4-4m4 4l4-4M5 19h14" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" fill="none"/>',
  close: '<path d="M6 6l12 12M18 6L6 18" stroke="currentColor" stroke-width="2" stroke-linecap="round" fill="none"/>',
};
function icon(name) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("aria-hidden", "true");
  s.innerHTML = ICONS[name]; // static strings only
  return s;
}
function iconBtn(name, label, onclick, cls = "") {
  return h("button", { class: "icon-btn " + cls, type: "button", "aria-label": label, title: label, onclick }, icon(name));
}
const fmtTime = (s) => {
  if (!isFinite(s)) s = 0;
  return `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
};
const fmtMB = (b) => (b / 1e6 >= 1000 ? (b / 1e9).toFixed(2) + " GB" : Math.round(b / 1e6) + " MB");
const withToken = (url) => url + (url.includes("?") ? "&" : "?") + "token=" + encodeURIComponent(TOKEN);

class ApiError extends Error {
  constructor(status, code, message) { super(message); this.status = status; this.code = code; }
}
async function api(path, opts = {}) {
  let res;
  try {
    res = await fetch(path, {
      ...opts,
      headers: { "X-Token": TOKEN, ...(opts.body ? { "Content-Type": "application/json" } : {}) },
    });
  } catch (e) {
    setConnectionLost(true);
    throw new ApiError(0, "connection_lost", "The local engine stopped responding.");
  }
  setConnectionLost(false);
  if (res.status === 204) return null;
  let data = null;
  try { data = await res.json(); } catch { /* non-JSON error body */ }
  if (!res.ok) {
    const e = data && data.error;
    throw new ApiError(res.status, e?.code || "http_" + res.status,
      e?.message || `The engine returned an error (HTTP ${res.status}).`);
  }
  return data;
}

// ---------- banners and toasts ----------
function showBanner(key, kind, message, actions = []) {
  hideBanner(key);
  const el = h("div", { class: "banner " + kind, "data-key": key, role: "alert" },
    h("span", { class: "grow" }, message),
    ...actions.map(([label, fn]) => h("button", { class: "btn", type: "button", onclick: fn }, label)));
  $("banners").append(el);
}
function hideBanner(key) { $("banners").querySelectorAll(`[data-key="${key}"]`).forEach((e) => e.remove()); }
function toast(message, kind = "error") {
  const el = h("div", { class: "toast " + kind, role: "alert" },
    h("span", {}, message),
    h("button", { type: "button", "aria-label": "Dismiss", onclick: () => el.remove() }, "Dismiss"));
  $("toasts").append(el);
  setTimeout(() => el.remove(), kind === "error" ? 12000 : 4000);
}
function setConnectionLost(lost) {
  if (lost === state.connectionLost) return;
  state.connectionLost = lost;
  if (lost) {
    showBanner("conn", "error", "The local engine stopped responding. Trying to reconnect…",
      [["Retry now", () => refreshStatus()]]);
  } else {
    hideBanner("conn");
    loadVoices();
  }
}

// ---------- platform / backend ----------
const isMac = () => (state.status?.platform || "darwin") === "darwin";
const cloneFormats = () => (isMac() ? "wav, mp3, m4a, aiff or flac" : "wav, mp3, flac or ogg");
const place = () => (isMac() ? "this Mac" : "this computer");
function applyPlatform(s) {
  document.querySelectorAll("[data-mac]").forEach((el) => {
    if (el.dataset.orig == null) el.dataset.orig = el.textContent;
    el.textContent = isMac() ? el.dataset.orig : el.dataset.orig.replaceAll("this Mac", "this computer");
  });
  $("formats").textContent = cloneFormats();
  // Picker filter only. macOS also lists ogg/opus: newer macOS versions decode them, older ones answer audio_unreadable.
  $("cloneFile").accept = isMac()
    ? "audio/*,.wav,.mp3,.m4a,.aiff,.aif,.flac,.caf,.ogg,.opus"
    : "audio/*,.wav,.mp3,.flac,.ogg,.opus";
  $("shortcut").textContent = isMac() ? "\u2318\u21B5" : "Ctrl+\u21B5";
  const b = s.backend, chip = $("engineChip");
  if (b) {
    const name = b.name === "mlx" ? "MLX" : "PyTorch";
    const dev = { mps: "Apple GPU", cpu: "CPU", cuda: "NVIDIA GPU", gpu: "GPU" }[b.device] || b.device;
    chip.textContent = `${name} \u00B7 ${dev}`;
    chip.title = b.model_id || "";
  }
  chip.hidden = !b;
  $("cpuNote").hidden = !(b && b.name === "torch" && b.device === "cpu");
}

// ---------- status polling ----------
let pollTimer = null;
async function refreshStatus() {
  try {
    const s = await api("/api/status");
    applyStatus(s);
  } catch (e) { /* banner already shown */ }
  schedulePoll();
}
function schedulePoll() {
  clearTimeout(pollTimer);
  const dl = state.status?.model.state === "downloading";
  pollTimer = setTimeout(refreshStatus, dl ? 1000 : state.connectionLost ? 2000 : 4000);
}
function applyStatus(s) {
  const prev = state.status;
  state.status = s;
  const name = s.product?.name || "Voice";
  $("productName").textContent = name;
  $("aboutName").textContent = name;
  document.title = name;
  document.body.dataset.model = s.model.state;
  applyPlatform(s);
  renderModel(s.model);
  const eng = $("enginePill");
  if (s.model.state === "ready") {
    eng.hidden = false;
    eng.textContent = s.engine.state === "ready" ? "Model loaded" : s.engine.state === "loading" ? "Loading model…" : "Model on disk";
  } else eng.hidden = true;
  if (s.engine.state === "error" && s.engine.error) showBanner("engine", "error", s.engine.error);
  else hideBanner("engine");
  if (!prev || prev.model.state !== s.model.state) updateControls();
  if (s.model.state === "ready" && !state.generating) {
    if (s.busy) showBanner("busy", "warn", "The engine is busy with another generation. Please wait a moment.");
    else hideBanner("busy");
  }
}
const dlLast = { bytes: null, at: 0 };
function renderModel(m) {
  const intro = m.state === "missing", prog = m.state === "downloading", err = m.state === "error";
  $("firstRun").hidden = m.state === "ready";
  $("frIntro").hidden = !intro; $("frProgress").hidden = !prog; $("frError").hidden = !err;
  const stall = $("dlStall");
  if (prog) {
    const now = performance.now();
    if (dlLast.bytes !== m.downloaded_bytes) { dlLast.bytes = m.downloaded_bytes; dlLast.at = now; }
    const stalled = now - dlLast.at >= 8000;
    stall.hidden = !stalled;
    $("dlBar").classList.add("active");
    $("dlBar").classList.toggle("stalled", stalled);
  } else { dlLast.bytes = null; stall.hidden = true; $("dlBar").classList.remove("active", "stalled"); }
  if (prog) {
    const pct = m.total_bytes ? Math.min(100, (m.downloaded_bytes / m.total_bytes) * 100) : 0;
    $("dlFill").style.width = pct + "%";
    $("dlBar").setAttribute("aria-valuenow", Math.round(pct));
    $("dlText").textContent = `${fmtMB(m.downloaded_bytes)} of ${fmtMB(m.total_bytes)} · ${Math.round(pct)}%`;
  }
  if (err) $("frErrorMsg").textContent = m.error || "The model download failed for an unknown reason.";
  $("voicesTitle").textContent = m.state === "ready" ? "Voice" : "Meet the voices";
}
async function startDownload() {
  $("downloadBtn").disabled = $("retryBtn").disabled = true;
  try {
    await api("/api/model/download", { method: "POST", body: "{}" });
    await refreshStatus();
  } catch (e) {
    toast("Could not start the download: " + e.message);
  } finally {
    $("downloadBtn").disabled = $("retryBtn").disabled = false;
  }
}

// ---------- voices ----------
let previewAudio = null, previewId = null;
function stopPreview() {
  if (previewAudio) { previewAudio.pause(); previewAudio = null; }
  previewId = null;
  document.querySelectorAll(".voice-actions .playing").forEach((b) => {
    b.classList.remove("playing");
    b.replaceChildren(icon("play"));
    b.setAttribute("aria-label", b.getAttribute("aria-label").replace(/^Stop/, "Play"));
  });
}
function togglePreview(v, btn) {
  const was = previewId === v.id;
  stopPreview();
  if (was) return;
  const a = new Audio(withToken(v.preview_url));
  previewAudio = a; previewId = v.id;
  btn.classList.add("playing");
  btn.replaceChildren(icon("stop"));
  btn.setAttribute("aria-label", `Stop preview of ${v.name}`);
  a.addEventListener("ended", () => { if (previewAudio === a) stopPreview(); });
  a.addEventListener("error", () => { if (previewAudio === a) { stopPreview(); toast(`Could not play the preview for ${v.name}.`); } });
  a.play().catch((e) => { stopPreview(); toast(`Could not play the preview: ${e.message}`); });
}
async function loadVoices() {
  try {
    const d = await api("/api/voices");
    state.voices = d.voices;
    if (!state.voices.some((v) => v.id === state.selected)) state.selected = state.voices[0]?.id || null;
    renderVoices();
    updateControls();
  } catch (e) {
    if (e.code !== "connection_lost") toast("Could not load voices: " + e.message);
  }
}
function selectVoice(id) {
  state.selected = id;
  localStorage.setItem("voice.selected", id);
  renderVoices();
  updateControls();
}
function renderVoices() {
  const grid = $("voices");
  const ae = document.activeElement;
  const focusedCard = ae?.closest?.("[data-card]");
  const focused = focusedCard ? { id: focusedCard.dataset.card, role: ae.dataset.role || "radio" } : null;
  grid.replaceChildren();
  if (!state.voices.length) grid.append(h("p", { class: "empty" }, "No voices found."));
  const ready = state.status?.model.state === "ready";
  for (const v of state.voices) {
    const sel = v.id === state.selected;
    const actions = h("div", { class: "voice-actions" });
    if (v.preview_url) {
      const b = iconBtn("play", `Play preview of ${v.name}`, () => togglePreview(v, b));
      b.dataset.role = "preview";
      if (previewId === v.id) { b.classList.add("playing"); b.replaceChildren(icon("stop")); }
      actions.append(b);
    }
    if (v.kind === "clone") {
      const d = iconBtn("trash", `Delete voice ${v.name}`, () => confirmDelete(v));
      d.dataset.role = "delete";
      actions.append(d);
    }
    const card = h("div", {
      class: "voice", role: "radio", "aria-checked": String(sel), tabindex: sel || (!state.selected && v === state.voices[0]) ? "0" : "-1",
      "data-id": v.id, "aria-label": `${v.name}${v.kind === "clone" ? ", your clone" : ""}. ${v.description || ""}`,
      onclick: () => selectVoice(v.id),
      onkeydown: (e) => {
        if (e.target !== card) return;
        const i = state.voices.indexOf(v);
        if (e.key === " " || e.key === "Enter") { e.preventDefault(); selectVoice(v.id); }
        else if (e.key === "ArrowRight" || e.key === "ArrowDown" || e.key === "ArrowLeft" || e.key === "ArrowUp") {
          e.preventDefault();
          const d = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : -1;
          const n = state.voices[(i + d + state.voices.length) % state.voices.length];
          selectVoice(n.id);
          grid.querySelector(`[data-id="${CSS.escape(n.id)}"]`)?.focus();
        }
      },
    },
      h("div", { class: "voice-head" }, h("span", { class: "voice-name", title: v.name }, v.name), v.kind === "clone" ? h("span", { class: "badge" }, "clone") : null),
      h("div", { class: "voice-desc" }, v.description || ""));
    // The preview/delete buttons are siblings of the radio, not children: nested interactive
    // controls inside role=radio are invisible to assistive technology and the keyboard.
    grid.append(h("div", { class: "voice-card" + (v.kind === "clone" ? " clone" : ""), role: "presentation", "data-card": v.id }, card, actions));
  }
  if (focused) {
    const c = grid.querySelector(`[data-card="${CSS.escape(focused.id)}"]`);
    (c?.querySelector(`[data-role="${focused.role}"]`) || c?.querySelector(".voice"))?.focus();
  }
}

// delete
function confirmDelete(v) {
  const dlg = $("confirmDialog");
  $("confirmText").textContent = `"${v.name}" and its saved sample and transcript will be removed from ${place()}. This cannot be undone.`;
  dlg.returnValue = "";
  dlg.onclose = async () => {
    if (dlg.returnValue !== "ok") return;
    try {
      await api(`/api/voices/${encodeURIComponent(v.id)}`, { method: "DELETE" });
      if (previewId === v.id) stopPreview();
      toast(`Deleted ${v.name}.`, "info");
      await loadVoices();
    } catch (e) { toast(`Could not delete ${v.name}: ${e.message}`); }
  };
  dlg.showModal();
}

// ---------- composer ----------
function updateCount() {
  const n = $("text").value.length;
  const c = $("count");
  c.textContent = `${n.toLocaleString("en-US")} / ${MAX_CHARS.toLocaleString("en-US")}`;
  c.classList.toggle("warn", n > MAX_CHARS);
  if (n > MAX_CHARS) c.textContent += ` (${n - MAX_CHARS} too many)`;
  updateControls();
}
function updateControls() {
  const n = $("text").value.trim().length;
  const ready = state.status?.model.state === "ready";
  const ok = ready && n > 0 && $("text").value.length <= MAX_CHARS && !!state.selected && !state.generating;
  $("generateBtn").disabled = !ok;
  const hint = $("generateHint");
  let msg = "";
  if (!state.generating) {
    if (state.status && !ready) msg = "The voice model is not downloaded yet";
    else if (n === 0) msg = "Type some text first";
    else if ($("text").value.length > MAX_CHARS) msg = `Shorten the text to ${MAX_CHARS.toLocaleString("en-US")} characters or fewer`;
  }
  hint.textContent = msg;
  $("text").disabled = state.generating;
  $("cloneBtn").disabled = state.generating;
  document.querySelectorAll(".chip").forEach((c) => (c.disabled = state.generating));
  document.querySelectorAll(".voice-card").forEach((c) => c.style.pointerEvents = state.generating ? "none" : "");
  document.querySelectorAll(".voice").forEach((c) => c.setAttribute("aria-disabled", String(state.generating)));
}

let timerId = null;
async function generate() {
  if ($("generateBtn").disabled) return;
  const text = $("text").value.trim();
  const voice = state.voices.find((v) => v.id === state.selected);
  state.generating = true;
  stopPreview(); pausePlayer();
  updateControls();
  hideBanner("busy");
  const loading = state.status?.engine.state !== "ready";
  const t0 = performance.now();
  const gs = $("genStatus");
  const tick = () => {
    gs.replaceChildren(...[h("span", { class: "spinner" }),
      `Generating… ${((performance.now() - t0) / 1000).toFixed(1)} s`,
      loading ? h("span", { class: "note" }, "Loading the model, first run takes a little longer.") : null].filter(Boolean));  // replaceChildren(null) would print "null"
  };
  tick();
  timerId = setInterval(tick, 100);
  try {
    const r = await api("/api/generate", { method: "POST", body: JSON.stringify({ text, voice_id: state.selected }) });
    const entry = { ...r, text, voiceName: voice?.name || r.voice_id };
    state.history.unshift(entry);
    showResult(entry, false);
    $("result").scrollIntoView({ block: "nearest", behavior: "smooth" }); // the result card can sit below the fold in a 720 px window
    renderHistory();
    refreshStatus();
  } catch (e) {
    if (e.code === "busy") showBanner("busy", "warn", e.message || "The engine is busy with another generation. Please wait a moment.",
      [["Dismiss", () => hideBanner("busy")]]);
    else if (e.code !== "connection_lost") toast(e.message);
  } finally {
    clearInterval(timerId);
    gs.textContent = "";
    state.generating = false;
    updateControls();
  }
}

// ---------- result / player ----------
const audio = () => $("audio");
function pausePlayer() { audio().pause(); }
function showResult(entry, autoplay) {
  state.current = entry;
  $("result").hidden = false;
  const speed = entry.elapsed_seconds > 0 ? entry.audio_seconds / entry.elapsed_seconds : 0;
  const speedTxt = speed >= 1 ? `${speed.toFixed(1)}× faster than real time` : `${speed.toFixed(2)}× real time (slower than real time)`;
  // A cold generation also loads the model: the elapsed time is real, but it is not a speed figure.
  $("elapsed").textContent = entry.included_model_load
    ? `Generated in ${entry.elapsed_seconds.toFixed(1)} s (including the one-time model load) · ${entry.audio_seconds.toFixed(1)} s of audio`
    : `Generated in ${entry.elapsed_seconds.toFixed(2)} s · ${entry.audio_seconds.toFixed(1)} s of audio · ${speedTxt}`;
  $("resultMeta").textContent = `${entry.voiceName} · ${entry.chars} characters${entry.included_model_load ? " · including model load" : ""}`;
  $("exportStatus").textContent = "";
  const a = audio();
  a.src = withToken(entry.audio_url);
  a.load();
  syncPlayer();
  if (autoplay) a.play().catch((e) => toast("Could not play the audio: " + e.message));
}
function syncPlayer() {
  const a = audio();
  const dur = isFinite(a.duration) && a.duration > 0 ? a.duration : state.current?.audio_seconds || 0;
  const seek = $("seek");
  if (!seek.matches(":active")) seek.value = dur ? Math.round((a.currentTime / dur) * 1000) : 0;
  seek.style.setProperty("--p", seek.value / 10 + "%");
  seek.setAttribute("aria-valuetext", `${fmtTime(a.currentTime)} of ${fmtTime(dur)}`);
  $("time").textContent = `${fmtTime(a.currentTime)} / ${fmtTime(dur)}`;
  const playing = !a.paused && !a.ended;
  $("player").classList.toggle("is-playing", playing);
  $("playBtn").setAttribute("aria-label", playing ? "Pause" : "Play");
}
function initPlayer() {
  const a = audio();
  ["timeupdate", "play", "pause", "ended", "loadedmetadata", "durationchange"].forEach((ev) => a.addEventListener(ev, syncPlayer));
  a.addEventListener("error", () => { if (a.getAttribute("src")) toast("The audio could not be loaded from the local engine."); });
  $("playBtn").addEventListener("click", () => {
    if (a.paused) a.play().catch((e) => toast("Could not play the audio: " + e.message));
    else a.pause();
  });
  $("seek").addEventListener("input", () => {
    const dur = isFinite(a.duration) && a.duration > 0 ? a.duration : state.current?.audio_seconds || 0;
    if (dur) a.currentTime = ($("seek").value / 1000) * dur;
    $("seek").style.setProperty("--p", $("seek").value / 10 + "%");
  });
  $("exportBtn").addEventListener("click", () => exportEntry(state.current));
}

// ---------- export ----------
const nativeBridge = () => window.webkit?.messageHandlers?.native;
window.nativeExportResult = (r) => {
  const el = $("exportStatus");
  if (r?.ok) el.textContent = `Saved to ${r.display || r.path}`;
  else if (r?.cancelled) el.textContent = "Export cancelled";
  else { el.textContent = ""; toast("Export failed. The file could not be saved."); }
  $("exportBtn").disabled = false;
};
function exportEntry(entry) {
  if (!entry) return;
  const bridge = nativeBridge();
  if (bridge) {
    $("exportBtn").disabled = true;
    $("exportStatus").textContent = "Choose where to save…";
    if (state.current?.id !== entry.id) showResult(entry, false);
    bridge.postMessage({ type: "export", id: entry.id });
  } else {
    const link = h("a", { href: withToken(`/api/outputs/${encodeURIComponent(entry.id)}.wav?download=1`), download: "" });
    document.body.append(link); link.click(); link.remove();
    if (state.current?.id === entry.id) $("exportStatus").textContent = "Download started";
    else toast("Download started.", "info");
  }
}

// ---------- history ----------
function renderHistory() {
  $("historySection").hidden = state.history.length === 0;
  const ul = $("history");
  ul.replaceChildren(...state.history.map((e) => h("li", {},
    iconBtn("play", "Replay this recording", () => { showResult(e, true); $("result").scrollIntoView({ block: "nearest", behavior: "smooth" }); }),
    h("div", { class: "h-main" },
      h("div", { class: "h-text" }, e.text),
      h("div", { class: "h-meta" }, `${e.voiceName} · ${e.elapsed_seconds.toFixed(1)} s to generate · ${e.audio_seconds.toFixed(1)} s of audio`)),
    iconBtn("download", "Export this recording as WAV", () => exportEntry(e)))));
}

// ---------- clone dialog ----------
const CLONE_ERRORS = {
  consent_required: ["consent", "Please tick the box to confirm this is your own voice or that you have the speaker's permission."],
  name_required: ["name", "Give the voice a name of 1 to 40 characters."],
  transcript_required: ["transcript", "Type what is said in the clip, word for word. It needs at least 3 words."],
  audio_unreadable: ["file", () => `This file could not be read as audio. Try a ${cloneFormats().replace(" or ", " or a ")} clip.`],
  audio_too_short: ["file", "This clip is shorter than 3 seconds. Use a clip of 5 to 20 seconds."],
  audio_too_long: ["file", "This clip is longer than 30 seconds. Use a clip of 5 to 20 seconds."],
  audio_silent: ["file", "This clip sounds silent. Check the recording and try another one."],
  file_too_large: ["file", "This file is larger than 25 MB. Use a shorter clip or a compressed format such as mp3."],
};
let cloneFile = null;
function setFieldError(field, msg) {
  const f = document.querySelector(`#cloneForm .field[data-field="${field}"]`);
  f.classList.toggle("invalid", !!msg);
  f.querySelector(".field-error").textContent = msg || "";
}
function clearCloneErrors() {
  ["name", "file", "transcript", "consent"].forEach((f) => setFieldError(f, ""));
  $("cloneGeneral").textContent = "";
}
function setCloneFile(f) {
  cloneFile = f;
  $("dropText").textContent = f ? `${f.name} (${(f.size / 1e6).toFixed(1)} MB)` : "Choose a file or drop it here";
}
function openClone() {
  $("cloneForm").reset(); setCloneFile(null); clearCloneErrors();
  $("cloneDialog").showModal();
  $("cloneName").focus();
}
function readBase64(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).split(",")[1] || "");
    r.onerror = () => reject(new Error("The file could not be read."));
    r.readAsDataURL(file);
  });
}
async function submitClone(ev) {
  ev.preventDefault();
  clearCloneErrors();
  const name = $("cloneName").value.trim(), transcript = $("cloneTranscript").value.trim(), consent = $("cloneConsent").checked;
  let bad = false;
  if (!name) { setFieldError("name", CLONE_ERRORS.name_required[1]); bad = true; }
  if (!cloneFile) { setFieldError("file", "Choose or drop an audio clip first."); bad = true; }
  else if (cloneFile.size > MAX_FILE) { setFieldError("file", CLONE_ERRORS.file_too_large[1]); bad = true; }
  if (!transcript) { setFieldError("transcript", CLONE_ERRORS.transcript_required[1]); bad = true; }
  if (!consent) { setFieldError("consent", CLONE_ERRORS.consent_required[1]); bad = true; }
  if (bad) { document.querySelector("#cloneForm .invalid input, #cloneForm .invalid textarea")?.focus(); return; }
  const btn = $("cloneSubmit");
  btn.disabled = true; btn.textContent = "Creating…";
  try {
    const audio_base64 = await readBase64(cloneFile);
    const r = await api("/api/voices", { method: "POST", body: JSON.stringify({ name, transcript, consent: true, filename: cloneFile.name, audio_base64 }) });
    $("cloneDialog").close();
    await loadVoices();
    selectVoice(r.voice.id);
    toast(`Voice "${r.voice.name}" is ready and selected.`, "info");
  } catch (e) {
    const known = CLONE_ERRORS[e.code];
    if (known) setFieldError(known[0], typeof known[1] === "function" ? known[1]() : known[1]);
    else $("cloneGeneral").textContent = e.code === "connection_lost" ? e.message : `${e.message}`;
  } finally {
    btn.disabled = false; btn.textContent = "Create voice";
  }
}
function initClone() {
  $("cloneBtn").addEventListener("click", openClone);
  $("cloneClose").addEventListener("click", () => $("cloneDialog").close());
  $("cloneCancel").addEventListener("click", () => $("cloneDialog").close());
  $("cloneForm").addEventListener("submit", submitClone);
  $("cloneFile").addEventListener("change", (e) => { setCloneFile(e.target.files[0] || null); setFieldError("file", ""); });
  const drop = $("drop");
  ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => {
    const f = e.dataTransfer?.files?.[0];
    if (f) { setCloneFile(f); setFieldError("file", ""); }
  });
  // keep a stray drop outside the zone from navigating away from the app
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => e.preventDefault());
}

// ---------- about ----------
function initAbout() {
  const btn = $("aboutBtn"), pop = $("aboutPop");
  const close = () => { pop.hidden = true; btn.setAttribute("aria-expanded", "false"); };
  btn.addEventListener("click", (e) => { e.stopPropagation(); pop.hidden = !pop.hidden; btn.setAttribute("aria-expanded", String(!pop.hidden)); });
  document.addEventListener("click", (e) => { if (!pop.contains(e.target)) close(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !pop.hidden) { close(); btn.focus(); } });
}

// ---------- boot ----------
function init() {
  if (!TOKEN) showBanner("token", "error", "This page was opened without its access token. Open it from the app or use the full link printed by the server.");
  initPlayer(); initClone(); initAbout();
  $("text").addEventListener("input", updateCount);
  $("text").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); generate(); } });
  document.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && !document.querySelector("dialog[open]")) { e.preventDefault(); generate(); } });
  document.querySelectorAll("[data-sample]").forEach((b) => b.addEventListener("click", () => { $("text").value = b.dataset.sample; updateCount(); $("text").focus(); }));
  $("generateBtn").addEventListener("click", generate);
  $("downloadBtn").addEventListener("click", startDownload);
  $("retryBtn").addEventListener("click", startDownload);
  updateCount();
  refreshStatus().then(loadVoices);
}
init();
