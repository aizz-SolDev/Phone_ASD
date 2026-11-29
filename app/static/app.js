"use strict";

/* SolDev Mirror - shell logic
   Talks to the local FastAPI server: REST for control, /ws/stream for the
   binary JPEG frames, /ws/events for the one-per-second status ticker. */

const $ = (id) => document.getElementById(id);

const state = {
  status: null,
  devices: [],
  selected: null,
  source: "android",
  crop: { top: 0, bottom: 0, left: 0, right: 0 },
  fit: "auto",
  live: false,
  frames: 0,
  lastFrameAt: 0,
  nativeShell: false,
};

/* ---------------- helpers ---------------- */

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch (err) {
      data = { detail: text };
    }
  }
  if (!response.ok) {
    throw new Error((data && (data.detail || data.message)) || response.statusText);
  }
  return data;
}

const post = (path, body) =>
  api(path, { method: "POST", body: JSON.stringify(body || {}) });

let toastTimer = null;
function toast(message, isError = false) {
  const el = $("toast");
  el.textContent = message;
  el.classList.toggle("err", !!isError);
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 3200);
}

function fmtUptime(seconds) {
  if (!seconds) return "–";
  const total = Math.floor(seconds);
  const h = String(Math.floor(total / 3600)).padStart(2, "0");
  const m = String(Math.floor((total % 3600) / 60)).padStart(2, "0");
  const s = String(total % 60).padStart(2, "0");
  return `${h}:${m}:${s}`;
}

function escapeHtml(text) {
  return String(text).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
}

/* ---------------- control widgets ---------------- */

function segment(id, onChange) {
  const root = $(id);
  root.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-v]");
    if (!button) return;
    root.dataset.value = button.dataset.v;
    [...root.querySelectorAll("button")].forEach((item) =>
      item.classList.toggle("on", item === button)
    );
    onChange(button.dataset.v);
  });
  return root;
}

function pill(id, onChange) {
  const el = $(id);
  el.addEventListener("click", () => {
    const next = el.dataset.on !== "true";
    el.dataset.on = String(next);
    el.textContent = next ? "ON" : "OFF";
    onChange(next);
  });
  return el;
}

function slider(id, labelId, format, onInput) {
  const input = $(id);
  const label = $(labelId);
  const sync = () => {
    label.textContent = format(input.value);
  };
  input.addEventListener("input", () => {
    sync();
    if (onInput) onInput(Number(input.value));
  });
  sync();
  return input;
}

/* ---------------- log drawer ---------------- */

function renderLog(events) {
  if (!Array.isArray(events)) return;
  const body = $("log-body");
  body.innerHTML = events
    .map((entry) => {
      const cls = entry.level === "error" ? "err" : entry.level === "warn" ? "warn" : "";
      return `<span class="${cls}">[${entry.level}] ${escapeHtml(entry.message)}</span>`;
    })
    .join("\n");
  body.scrollTop = body.scrollHeight;
}

/* ---------------- status pill ---------------- */

const STATE_LABEL = {
  idle: "Idle",
  starting: "Menyiapkan…",
  running: "Mirroring",
  error: "Error",
};

function renderStatusPill(session) {
  const pillEl = $("status-pill");
  const text = $("status-text");
  const stateName = (session && session.state) || "idle";
  pillEl.className = `status-pill ${stateName}`;
  text.textContent = STATE_LABEL[stateName] || stateName;
}

/* ---------------- devices ---------------- */

function renderDevices(devices) {
  state.devices = devices || [];
  const select = $("device-select");
  const previous = state.selected;
  select.innerHTML = "";

  if (!state.devices.length) {
    const option = document.createElement("option");
    option.disabled = true;
    option.selected = true;
    option.textContent = "tidak ada perangkat";
    select.appendChild(option);
    state.selected = null;
    return;
  }

  state.devices.forEach((device) => {
    const option = document.createElement("option");
    option.value = device.serial;
    option.textContent = `${device.display_name} · ${device.connection} · ${device.state}`;
    select.appendChild(option);
  });

  const stillThere = state.devices.some((device) => device.serial === previous);
  state.selected = stillThere ? previous : state.devices[0].serial;
  select.value = state.selected;
}

/* ---------------- iOS capability card ---------------- */

function renderIos(info) {
  if (!info) return;
  const native = info.native || {};
  $("ios-note").textContent = native.notes || info.notes || "";
  const airplayReady = Boolean(info.airplay_ready);
  const nativeReady = Boolean(native.available);
  const tag = $("ios-tag");
  tag.textContent = nativeReady || airplayReady ? "siap" : "butuh komponen";
  tag.className = `tag${nativeReady || airplayReady ? "" : " warn"}`;
  const rows = [
    ["Apple USB service (usbmuxd)", native.usbmuxd_ready !== false],
    ["iOS 17-26 · AirPlay (uxplay)", airplayReady],
    ["iOS 27+ · pymobiledevice3", nativeReady],
    ["iOS 27+ · iPhone iOS 27 terdeteksi", Boolean(native.ios27_ready)],
    ["iOS 27+ · Developer Mode", native.developer_mode === true],
    ["Apple driver (USB)", info.apple_driver],
  ];
  let extra = "";
  if (native.usbmuxd_ready === false && native.usbmuxd_hint) {
    extra += `<li class="warn-item">${escapeHtml(native.usbmuxd_hint)}</li>`;
  }
  if (!airplayReady) extra += `<li>${escapeHtml(info.instructions || "")}</li>`;
  if (native.developer_mode === false && native.developer_mode_hint) {
    extra += `<li class="warn-item">${escapeHtml(native.developer_mode_hint)}</li>`;
  }
  $("ios-caps").innerHTML =
    rows
      .map(([name, ok]) => `<li>${name}<span>${ok ? "siap" : "belum"}</span></li>`)
      .join("") + extra;
}

/* ---------------- status rendering ---------------- */

function renderSession(session) {
  if (!session) return;
  renderStatusPill(session);

  const size = session.device_size || { width: 0, height: 0 };
  const link = session.serial ? (session.serial.includes(":") ? "Wi-Fi" : "USB") : "–";
  const busy = session.state === "running" || session.state === "starting";
  const live = session.state === "running";
  // While idle the metrics must not keep showing the previous session.
  $("m-link").textContent = live ? link : "–";
  $("m-res").textContent = live && size.width ? `${size.width}×${size.height}` : "–";
  $("m-uptime").textContent = live ? fmtUptime(session.uptime) : "–";
  $("m-fps").textContent = live && session.stats ? `${session.stats.fps} fps` : "–";

  $("btn-start").disabled = busy;
  $("btn-stop-left").disabled = !busy;
  $("device-frame").classList.toggle("live", busy && state.frames > 0);

  // iOS 27+ runs pymobiledevice3's own viewer: embed it instead of our canvas.
  const viewer = live ? session.viewer_url || "" : "";
  const iosView = $("ios-view");
  const frameEl = $("device-frame");
  if (viewer) {
    if (iosView.getAttribute("src") !== viewer) iosView.setAttribute("src", viewer);
    frameEl.classList.add("ios-mode", "stretch");
    frameEl.classList.remove("live");
  } else {
    if (iosView.hasAttribute("src")) iosView.removeAttribute("src");
    frameEl.classList.remove("ios-mode");
  }

  if (session.error && session.state === "error") {
    $("dev-hint").textContent = `error: ${session.error}`;
  }
  renderLog(session.events);
}

async function refreshStatus() {
  try {
    const data = await api("/api/status");
    state.status = data;
    renderDevices(data.devices);
    const adb = data.adb || {};
    const scr = data.scrcpy || {};
    $("dev-hint").textContent = adb.error
      ? `adb error: ${adb.error}`
      : `${adb.version || "-"} · scrcpy ${scr.version || "-"}${scr.jar ? "" : " · jar HILANG"}`;
    renderIos(data.ios);
    renderSession(data.session);
  } catch (err) {
    $("dev-hint").textContent = `gagal ambil status: ${err.message}`;
  }
}

/* ---------------- session control ---------------- */

function sessionPayload() {
  return {
    serial: state.selected || "",
    source: state.source,
    airplay_port: Number($("airplay-port").value) || 7100,
    airplay_name: $("airplay-name").value.trim() || "SolDev Mirror",
    ios_port: Number($("ios-port").value) || 8788,
    ios_audio: $("ios-audio").checked,
    max_size: Number($("opt-maxsize").value),
    max_fps: Number($("opt-maxfps").value),
    bit_rate: Number($("opt-bitrate").value) * 1000000,
    codec: $("opt-codec").value,
    preview_width: Number($("opt-preview").value),
    quality: Number($("opt-quality").value),
    target_fps: Number($("opt-maxfps").value),
    stay_awake: $("opt-stayawake").checked,
  };
}

async function startSession() {
  if (state.source !== "airplay" && !state.selected) {
    toast("Pilih perangkat dulu", true);
    return;
  }
  $("btn-start").disabled = true;
  try {
    await post("/api/session/start", sessionPayload());
    toast("Mirroring dimulai");
  } catch (err) {
    $("btn-start").disabled = false;
    toast(err.message, true);
  }
}

async function stopSession() {
  try {
    await post("/api/session/stop");
    state.frames = 0;
    $("device-frame").classList.remove("live");
    toast("Sesi dihentikan");
  } catch (err) {
    toast(err.message, true);
  }
}

/* ---------------- wireless (wireless debugging) ---------------- */

async function enableWireless() {
  if (!state.selected) {
    toast("Pilih perangkat USB dulu", true);
    return;
  }
  try {
    const out = await post("/api/wireless/enable", {
      serial: state.selected,
      port: Number($("wifi-port").value) || 5555,
    });
    if (out.ip) {
      $("wifi-host").value = out.ip;
      toast(`Wi-Fi ADB aktif di ${out.ip}:${$("wifi-port").value}`);
    } else {
      toast(out.output || "tcpip aktif, IP tidak terdeteksi", true);
    }
  } catch (err) {
    toast(err.message, true);
  }
}

async function connectWireless() {
  const host = $("wifi-host").value.trim();
  if (!host) {
    toast("Isi host/IP dulu", true);
    return;
  }
  try {
    const out = await post("/api/wireless/connect", {
      host,
      port: Number($("wifi-port").value) || 5555,
    });
    toast(out.output || "connect dikirim");
    await refreshStatus();
  } catch (err) {
    toast(err.message, true);
  }
}

async function pairWireless() {
  const host = $("wifi-host").value.trim();
  const port = Number($("pair-port").value);
  const code = $("pair-code").value.trim();
  if (!host || !port || !code) {
    toast("Host, pair port dan code wajib diisi", true);
    return;
  }
  try {
    const out = await post("/api/wireless/pair", { host, port, code });
    toast(out.output || "pairing dikirim");
  } catch (err) {
    toast(err.message, true);
  }
}

async function discoverServices() {
  const list = $("mdns-list");
  list.innerHTML = "<li>mencari…</li>";
  try {
    const out = await api("/api/wireless/discover");
    if (!out.services.length) {
      list.innerHTML =
        "<li>tidak ada service <span>pastikan wireless debugging ON</span></li>";
      return;
    }
    list.innerHTML = out.services
      .map(
        (svc) =>
          `<li data-host="${svc.host}" data-port="${svc.port}" data-kind="${svc.kind}">` +
          `${svc.kind} <span>${svc.host}:${svc.port}</span></li>`
      )
      .join("");
  } catch (err) {
    list.innerHTML = `<li>gagal: ${escapeHtml(err.message)}</li>`;
  }
}

/* ---------------- preview canvas ---------------- */

const canvas = $("preview");
const ctx = canvas.getContext("2d", { alpha: false });

function cropInsets(frameWidth, frameHeight) {
  const scale = frameWidth / 720; // crop values are expressed at 720px reference
  const c = state.crop;
  const limitY = frameHeight * 0.45;
  const limitX = frameWidth * 0.45;
  return {
    top: Math.min(c.top * scale, limitY),
    bottom: Math.min(c.bottom * scale, limitY),
    left: Math.min(c.left * scale, limitX),
    right: Math.min(c.right * scale, limitX),
  };
}

function drawFrame(bitmap) {
  const frame = $("device-frame");
  const insets = cropInsets(bitmap.width, bitmap.height);
  const srcW = Math.max(bitmap.width - insets.left - insets.right, 8);
  const srcH = Math.max(bitmap.height - insets.top - insets.bottom, 8);

  if (canvas.width !== srcW || canvas.height !== srcH) {
    canvas.width = srcW;
    canvas.height = srcH;
  }
  ctx.drawImage(
    bitmap,
    insets.left, insets.top, srcW, srcH,
    0, 0, srcW, srcH
  );

  state.lastFrame = { width: bitmap.width, height: bitmap.height, insets };
  state.frames += 1;
  state.lastFrameAt = performance.now();

  frame.classList.add("live");
  frame.classList.toggle("edge", state.fit === "edge");
  frame.classList.toggle("stretch", state.fit !== "auto");
}

async function drawBlob(blob) {
  let bitmap;
  try {
    bitmap = await createImageBitmap(blob);
  } catch (err) {
    return; // malformed frame: skip it
  }
  if (state.bitmap && state.bitmap.close) state.bitmap.close();
  state.bitmap = bitmap;
  drawFrame(bitmap);
}

function redraw() {
  if (state.bitmap) drawFrame(state.bitmap);
}

/* ---------------- input forwarding ---------------- */

function sendInput(action, payload) {
  return post("/api/input", { action, payload: payload || {} }).catch((err) =>
    toast(err.message, true)
  );
}

function pointToDevice(event) {
  const info = state.lastFrame;
  if (!info) return null;
  const rect = canvas.getBoundingClientRect();
  const nx = (event.clientX - rect.left) / rect.width;
  const ny = (event.clientY - rect.top) / rect.height;
  const insets = info.insets;
  const px = insets.left + nx * (info.width - insets.left - insets.right);
  const py = insets.top + ny * (info.height - insets.top - insets.bottom);
  return { x: px / info.width, y: py / info.height };
}

let dragStart = null;
canvas.addEventListener("pointerdown", (event) => {
  dragStart = pointToDevice(event);
});
canvas.addEventListener("pointerup", (event) => {
  const start = dragStart;
  dragStart = null;
  const end = pointToDevice(event);
  if (!start || !end) return;
  const distance = Math.hypot(end.x - start.x, end.y - start.y);
  if (distance > 0.05) {
    sendInput("swipe", {
      x1: start.x, y1: start.y, x2: end.x, y2: end.y, ms: 180,
    });
  } else {
    sendInput("tap", { x: end.x, y: end.y });
  }
});

/* ---------------- websockets ---------------- */

function wsUrl(path) {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  return `${proto}://${location.host}${path}`;
}

function connectFrameStream() {
  const socket = new WebSocket(wsUrl("/ws/stream"));
  socket.binaryType = "blob";
  socket.addEventListener("message", (event) => {
    if (typeof event.data === "string") {
      try {
        const payload = JSON.parse(event.data);
        if (payload && payload.state) renderSession(payload);
      } catch (err) {
        /* ignore */
      }
      return;
    }
    drawBlob(event.data);
  });
  socket.addEventListener("error", () => socket.close());
  socket.addEventListener("close", () => setTimeout(connectFrameStream, 1500));
}

function connectStatusStream() {
  const socket = new WebSocket(wsUrl("/ws/events"));
  socket.addEventListener("message", (event) => {
    try {
      const payload = JSON.parse(event.data);
      if (payload && payload.state) renderSession(payload);
    } catch (err) {
      /* ignore */
    }
  });
  socket.addEventListener("error", () => socket.close());
  socket.addEventListener("close", () => setTimeout(connectStatusStream, 2000));
}

/* ---------------- native window bridge ---------------- */

function toggleCollapseLocal() {
  const root = document.documentElement;
  root.dataset.collapsed = root.dataset.collapsed === "true" ? "false" : "true";
}

async function windowAction(action) {
  const bridge = window.pywebview && window.pywebview.api;
  if (bridge && typeof bridge.window_action === "function") {
    try {
      return await bridge.window_action(action);
    } catch (err) {
      return { ok: false, reason: String(err) };
    }
  }
  if (action === "collapse" || action === "expand") {
    toggleCollapseLocal();
  } else if (action === "fullscreen") {
    if (!document.fullscreenElement) document.documentElement.requestFullscreen();
    else document.exitFullscreen();
  }
  return { ok: false, reason: "browser mode" };
}

/* ---------------- live tuning ---------------- */

let tuneTimer = null;
function tuneEncoder() {
  const session = state.status && state.status.session;
  if (!session || session.state !== "running") return;
  clearTimeout(tuneTimer);
  tuneTimer = setTimeout(() => {
    post("/api/session/tuning", {
      preview_width: Number($("opt-preview").value),
      quality: Number($("opt-quality").value),
    }).catch(() => {});
  }, 220);
}

/* ---------------- wiring ---------------- */

function bindControls() {
  segment("seg-conn", (value) => {
    document.querySelectorAll("[data-conn]").forEach((el) => {
      el.classList.toggle("hidden", el.dataset.conn !== value);
    });
  });
  // Android (adb/scrcpy) vs iOS (AirPlay receiver)
  segment("seg-source", (value) => {
    state.source = value;
    document.querySelectorAll("[data-src]").forEach((el) => {
      el.classList.toggle("hidden", el.dataset.src !== value);
    });
    $("dev-hint").textContent =
      value === "airplay"
        ? "Mode iOS: tekan Start, lalu pilih 'SolDev Mirror' di Screen Mirroring iPhone."
        : "";
  });
  segment("seg-theme", (value) => {
    document.documentElement.dataset.mode = value;
  });
  segment("seg-fit", (value) => {
    state.fit = value;
    redraw();
  });
  // frameless window: size presets replace the native resize border
  segment("seg-size", (value) => windowAction(`size_${value}`));

  pill("pill-rotate", (on) =>
    toast(`Auto-rotate game ${on ? "ON" : "OFF"} — belum di-wire`)
  );
  pill("pill-audio", (on) =>
    toast(`Audio sink ${on ? "ON" : "OFF"} — audio forwarding belum di-wire`)
  );

  slider("opt-maxsize", "opt-maxsize-v", (v) => v);
  slider("opt-maxfps", "opt-maxfps-v", (v) => v);
  slider("opt-bitrate", "opt-bitrate-v", (v) => `${v}M`);
  slider("opt-preview", "opt-preview-v", (v) => v, tuneEncoder);
  slider("opt-quality", "opt-quality-v", (v) => v, tuneEncoder);
  slider("audio-vol", "audio-vol-v", (v) => v);

  ["top", "bottom", "left", "right"].forEach((side) => {
    slider(`crop-${side}`, `crop-${side}-v`, (v) => v, (v) => {
      state.crop[side] = v;
      redraw();
    });
  });

  $("btn-start").addEventListener("click", startSession);
  $("btn-stop-left").addEventListener("click", stopSession);
  $("btn-stop").addEventListener("click", stopSession);
  $("btn-restart").addEventListener("click", async () => {
    await stopSession();
    setTimeout(startSession, 450);
  });
  $("btn-refresh").addEventListener("click", refreshStatus);
  $("device-select").addEventListener("change", (event) => {
    state.selected = event.target.value;
  });

  $("btn-enable-wifi").addEventListener("click", enableWireless);
  $("btn-connect").addEventListener("click", connectWireless);
  $("btn-pair").addEventListener("click", pairWireless);
  $("btn-discover").addEventListener("click", discoverServices);
  $("mdns-list").addEventListener("click", (event) => {
    const item = event.target.closest("li[data-host]");
    if (!item) return;
    $("wifi-host").value = item.dataset.host;
    if (item.dataset.kind === "pairing") $("pair-port").value = item.dataset.port;
    else $("wifi-port").value = item.dataset.port;
    toast(`${item.dataset.host}:${item.dataset.port} diisi ke form`);
  });

  $("btn-crop-reset").addEventListener("click", () => {
    ["top", "bottom", "left", "right"].forEach((side) => {
      state.crop[side] = 0;
      $(`crop-${side}`).value = "0";
      $(`crop-${side}-v`).textContent = "0";
    });
    redraw();
    toast("Crop di-reset");
  });
  $("btn-crop-save").addEventListener("click", () => {
    localStorage.setItem("soldev.crop", JSON.stringify(state.crop));
    toast("Crop disimpan");
  });

  $("btn-log").addEventListener("click", () =>
    $("log-drawer").classList.toggle("open")
  );
  $("btn-log-close").addEventListener("click", () =>
    $("log-drawer").classList.remove("open")
  );

  $("btn-collapse").addEventListener("click", () =>
    windowAction(
      document.documentElement.dataset.collapsed === "true" ? "expand" : "collapse"
    )
  );
  $("btn-collapse-2").addEventListener("click", () => windowAction("collapse"));
  $("btn-min").addEventListener("click", () => windowAction("minimize"));
  $("btn-close").addEventListener("click", () => windowAction("close"));
  $("btn-fullscreen").addEventListener("click", () => windowAction("fullscreen"));
  $("btn-max").addEventListener("click", () => windowAction("maximize"));

  $("chk-on-top").addEventListener("change", async () => {
    const result = await windowAction("toggle_top");
    if (result && typeof result.on_top === "boolean") {
      $("chk-on-top").checked = result.on_top;
    }
  });

  $("btn-ios-diagnose").addEventListener("click", async () => {
    $("btn-ios-diagnose").disabled = true;
    try {
      const out = await post("/api/ios/diagnose", {});
      $("log-body").textContent = out.output || "";
      $("log-drawer").classList.add("open");
      toast("Diagnosa iOS dibuka di panel Log");
    } catch (err) {
      toast(err.message, true);
    } finally {
      $("btn-ios-diagnose").disabled = false;
    }
  });

  $("btn-dev-mode").addEventListener("click", async () => {
    $("btn-dev-mode").disabled = true;
    try {
      const out = await post("/api/ios/enable-dev-mode", {});
      toast(out.output || "Permintaan Developer Mode dikirim");
    } catch (err) {
      toast(err.message, true);
    } finally {
      $("btn-dev-mode").disabled = false;
    }
  });

  $("btn-mount-ddi").addEventListener("click", async () => {
    $("btn-mount-ddi").disabled = true;
    try {
      const out = await post("/api/ios/mount-ddi", {});
      toast(out.output || "DDI ter-mount");
    } catch (err) {
      toast(err.message, true);
    } finally {
      $("btn-mount-ddi").disabled = false;
    }
  });

  $("btn-about").addEventListener("click", async () => {
    const bridge = window.pywebview && window.pywebview.api;
    if (bridge && bridge.app_info) {
      const info = await bridge.app_info();
      toast(`${info.name} · shell: ${info.shell}`);
    } else {
      toast(`SolDev Mirror · browser mode · API: ${location.host}`);
    }
  });

  document.querySelectorAll(".gesture").forEach((button) => {
    button.addEventListener("click", () => {
      if (!state.selected) {
        toast("Belum ada sesi aktif", true);
        return;
      }
      sendInput(button.dataset.action, {});
    });
  });
}

function restoreCrop() {
  let saved = null;
  try {
    saved = JSON.parse(localStorage.getItem("soldev.crop") || "null");
  } catch (err) {
    saved = null;
  }
  if (!saved) return;
  ["top", "bottom", "left", "right"].forEach((side) => {
    const value = Number(saved[side]) || 0;
    state.crop[side] = value;
    const input = $(`crop-${side}`);
    if (input) {
      input.value = String(value);
      $(`crop-${side}-v`).textContent = String(value);
    }
  });
}

function boot() {
  bindControls();
  restoreCrop();
  refreshStatus();
  connectFrameStream();
  connectStatusStream();
  setInterval(refreshStatus, 6000);
}

boot();





