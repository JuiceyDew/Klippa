// klipper-webui hub page
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var state = { serial: null, selected: null, log: "klippy", status: null, cam: null };

  // ---------- helpers ----------
  function api(path, opts) {
    opts = opts || {};
    var init = { method: opts.method || "GET", headers: {} };
    if (opts.body) { init.body = JSON.stringify(opts.body); init.headers["Content-Type"] = "application/json"; }
    return fetch(path, init).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) { j._status = r.status; return j; });
    });
  }
  var toastTimer;
  function toast(msg, bad) {
    var t = $("toast");
    t.textContent = msg; t.className = "toast" + (bad ? " bad" : ""); t.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(function () { t.hidden = true; }, 4000);
  }
  function confirmBox(title, text, okLabel) {
    var d = $("confirm");
    $("confirm-title").textContent = title; $("confirm-text").textContent = text;
    $("confirm-ok").textContent = okLabel || "Continue";
    d.returnValue = "";
    d.showModal();
    return new Promise(function (res) { d.addEventListener("close", function () { res(d.returnValue === "ok"); }, { once: true }); });
  }
  function fmtTemp(v) { return typeof v === "number" ? v.toFixed(1) : "--"; }
  function fmtDur(s) {
    if (!s) return "";
    s = Math.round(s); var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
    return (h ? h + " h " : "") + m + " min elapsed";
  }
  // segmented control: move the thumb under the selected button
  function segSet(seg, btn) {
    var btns = Array.prototype.slice.call(seg.querySelectorAll(".seg-btn"));
    seg.style.setProperty("--n", btns.length);
    seg.style.setProperty("--i", Math.max(0, btns.indexOf(btn)));
    btns.forEach(function (b) {
      b.classList.toggle("is-on", b === btn);
      b.setAttribute(b.getAttribute("role") === "tab" ? "aria-selected" : "aria-checked", b === btn);
    });
  }
  function capital(s) { return s ? s.charAt(0).toUpperCase() + s.slice(1) : s; }

  // ---------- status ----------
  var WORDS = {
    ready: ["Ready", "ok"], printing: ["Printing", "live"], paused: ["Paused", "warn"],
    complete: ["Print complete", "ok"], cancelled: ["Print cancelled", "warn"],
    error: ["Error", "bad"], shutdown: ["Shut down", "bad"], startup: ["Starting", "warn"],
    disconnected: ["Klipper not running", "bad"]
  };
  function renderStatus(s) {
    state.status = s;
    var word, cls, msg = (s.klippy_message || "").trim();
    var p = s.print || {};
    if (!s.moonraker) { word = "Waiting for Moonraker"; cls = "warn"; msg = msg || "Moonraker is not answering on port 7125. It may still be starting."; }
    else if (s.klippy_state === "ready" && WORDS[p.state] && p.state !== "standby") { word = WORDS[p.state][0]; cls = WORDS[p.state][1]; }
    else if (s.klippy_state === "error" && /Unable to connect|serial/i.test(msg)) { word = "Printer not connected"; cls = "bad"; }
    else { var w = WORDS[s.klippy_state] || [capital(s.klippy_state || "unknown"), ""]; word = w[0]; cls = w[1]; }
    $("state-word").textContent = word;
    $("state-dot").className = "dot " + (cls || "");
    $("head-word").textContent = word;
    $("head-dot").className = "dot " + (cls || "");
    $("state-file").textContent = p.filename && (p.state === "printing" || p.state === "paused") ? p.filename : "";
    var m = $("state-msg");
    var showMsg = msg && s.klippy_state !== "ready";
    m.hidden = !showMsg; m.textContent = showMsg ? msg : "";
    m.className = "state-msg" + (cls === "bad" ? " is-error" : "");

    [["extruder", "t-ext"], ["heater_bed", "t-bed"]].forEach(function (pair) {
      var t = (s.temps || {})[pair[0]] || {};
      $(pair[1]).textContent = fmtTemp(t.temperature);
      $(pair[1] + "-target").textContent = t.target > 0 ? "target " + t.target.toFixed(0) + " °C" : "target off";
      $(pair[1]).closest(".temp").classList.toggle("is-heating", t.target > 0);
    });

    var busy = p.state === "printing" || p.state === "paused";
    $("progress").hidden = !busy;
    if (busy) {
      var pct = Math.max(0, Math.min(1, p.progress || 0));
      $("progress-pct").textContent = (pct * 100).toFixed(1) + "%";
      $("progress-time").textContent = fmtDur(p.duration);
      $("bar-fill").style.width = "100%";
      $("bar-fill").style.transform = "scaleX(" + pct + ")";
    }
    $("sleep-hint").textContent = s.sleep_blocked ? "Sleep blocked while this print runs" : "";
    document.title = (busy ? Math.round((p.progress || 0) * 100) + "% · " : "") + "Klipper setup";

    var v = [];
    if (s.klipper_version) v.push("Klipper " + s.klipper_version.replace(/-g[0-9a-f]+.*$/, ""));
    if (s.moonraker_version) v.push("Moonraker " + s.moonraker_version.replace(/-\d+-g[0-9a-f]+$/, ""));
    v.push("webui " + s.version);
    $("versions").textContent = v.join(" · ");
    $("cfg-dir").textContent = (s.data_dir || "printer_data") + "/config";
    renderServices(s);
  }

  function renderServices(s) {
    var ul = $("svc-rows"); ul.textContent = "";
    var rows = [];
    rows.push({ name: "Moonraker API", state: s.moonraker ? "running" : "not answering", ok: s.moonraker, svc: "moonraker" });
    rows.push({ name: "Klipper host", state: s.moonraker ? (s.klippy_state || "unknown") : "unknown",
                ok: s.klippy_state === "ready", svc: "klipper" });
    rows.forEach(function (r) {
      var unit = (s.services || {})[r.svc];
      var li = document.createElement("li"); li.className = "row";
      var dot = document.createElement("span"); dot.className = "dot " + (r.ok ? "ok" : unit === "active" ? "warn" : "bad");
      var name = document.createElement("span"); name.className = "row-name"; name.textContent = r.name;
      var st = document.createElement("span"); st.className = "row-state";
      st.textContent = r.state;
      if (unit) st.title = r.svc + ".service: " + unit;
      li.append(dot, name, st);
      if (s.service_manager !== "none") {
        var b = document.createElement("button"); b.className = "btn btn-sm";
        b.innerHTML = '<svg><use href="#i-rotate"/></svg>Restart';
        b.addEventListener("click", function () { act({ action: "restart_service", service: r.svc }, "Restart " + r.svc + ".service?"); });
        li.append(b);
      }
      ul.append(li);
    });
    $("svc-sub").textContent = s.service_manager === "user" ? "systemd user services for this account"
      : s.service_manager === "system" ? "System services, restarted through Moonraker" : "Background processes behind the printer";
  }

  function pollStatus() {
    api("/hub/api/status").then(renderStatus).catch(function () {
      renderStatus({ moonraker: false, version: "?", klippy_message: "The hub itself is not answering." });
    }).finally(function () { setTimeout(pollStatus, 2000); });
  }

  // ---------- actions ----------
  function act(body, question) {
    var busy = state.status && state.status.print && /printing|paused/.test(state.status.print.state);
    var go = busy
      ? confirmBox("A print is running", "Restarting stops the print immediately.", "Restart anyway")
      : question ? confirmBox(question, "The printer reconnects in a few seconds.", "Restart") : Promise.resolve(true);
    return go.then(function (ok) {
      if (!ok) return;
      body.force = busy;
      return api("/hub/api/action", { method: "POST", body: body }).then(function (r) {
        if (r.ok) toast("Done"); else toast(r.error || r.message || "Failed", true);
      });
    });
  }
  document.querySelectorAll("[data-action]").forEach(function (b) {
    b.addEventListener("click", function () { act({ action: b.dataset.action }); });
  });

  // ---------- serial ----------
  function renderSerial(s) {
    state.serial = s;
    var ul = $("ports"); ul.textContent = "";
    if (state.selected === null) state.selected = s.current;
    var list = s.devices.slice();
    if (s.current && !list.some(function (d) { return d.path === s.current; })) {
      list.unshift({ path: s.current, label: s.current.split("/").pop(), missing: true, access: true });
    }
    if (!list.length) {
      var e = document.createElement("li"); e.className = "empty";
      e.textContent = "No USB serial devices found. Plug in the printer and turn it on, then scan again.";
      ul.append(e);
    }
    list.forEach(function (d) {
      var li = document.createElement("li");
      var label = document.createElement("label"); label.className = "port";
      var r = document.createElement("input"); r.type = "radio"; r.name = "port"; r.value = d.path;
      r.checked = d.path === state.selected;
      r.addEventListener("change", function () { state.selected = d.path; updateSerialFoot(); });
      var text = document.createElement("div");
      var n = document.createElement("div"); n.className = "port-name"; n.textContent = d.label;
      var p = document.createElement("div"); p.className = "port-path"; p.textContent = d.path; p.title = d.path;
      text.append(n, p);
      var tag = document.createElement("span"); tag.className = "tag";
      if (d.missing) { tag.textContent = "In config, not plugged in"; tag.classList.add("bad"); }
      else if (!d.access) { tag.textContent = "No permission"; tag.classList.add("bad"); }
      else if (d.path === s.current) tag.textContent = "In use";
      else tag.hidden = true;
      label.append(r, text, tag); li.append(label); ul.append(li);
    });
    $("perm").hidden = s.access_ok;
    $("perm-cmd").textContent = s.fix || "";
    updateSerialFoot();
  }
  function updateSerialFoot() {
    var s = state.serial; if (!s) return;
    var changed = state.selected && state.selected !== s.current;
    $("serial-apply").disabled = !changed;
    $("serial-hint").textContent = changed ? "Saves printer.cfg (with a backup) and restarts Klipper"
      : s.current ? (s.current_present ? "Klipper is set to this port" : "The configured port is not connected") : "No [mcu] serial set";
  }
  function loadSerial() { return api("/hub/api/serial").then(renderSerial); }
  $("serial-refresh").addEventListener("click", function () { state.selected = null; loadSerial().then(function () { toast("Scanned"); }); });
  $("serial-apply").addEventListener("click", function () {
    var path = state.selected;
    api("/hub/api/serial", { method: "POST", body: { path: path } }).then(function (r) {
      if (!r.ok) return toast(r.error || "Could not save", true);
      toast("Saved. Restarting Klipper");
      return api("/hub/api/action", { method: "POST", body: { action: "restart" } }).then(loadSerial);
    });
  });
  $("perm-copy").addEventListener("click", function () {
    navigator.clipboard.writeText($("perm-cmd").textContent.replace(/\s+#.*$/, "")).then(function () { toast("Copied"); });
  });

  // ---------- logs ----------
  function colorize(text) {
    var frag = document.createDocumentFragment();
    text.split("\n").forEach(function (line, i) {
      var span = document.createElement("span");
      if (/error|exception|traceback|shutdown/i.test(line)) span.className = "l-err";
      else if (/warn/i.test(line)) span.className = "l-warn";
      span.textContent = (i ? "\n" : "") + line;
      frag.append(span);
    });
    return frag;
  }
  function loadLog() {
    return api("/hub/api/logs?name=" + state.log + "&lines=400").then(function (r) {
      var pre = $("log");
      var atBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 24;
      pre.textContent = "";
      pre.append(colorize(r.text || "Log is empty or not created yet: " + (r.path || "")));
      if ($("log-follow").checked && (atBottom || pre.dataset.first !== "0")) pre.scrollTop = pre.scrollHeight;
      pre.dataset.first = "0";
    });
  }
  document.querySelectorAll("[data-log]").forEach(function (b) {
    b.addEventListener("click", function () {
      state.log = b.dataset.log;
      segSet($("log-seg"), b);
      $("log-download").href = "/server/files/logs/" + state.log + ".log";
      $("log").dataset.first = "1";
      loadLog();
    });
  });
  $("log-refresh").addEventListener("click", loadLog);
  setInterval(function () { if ($("log-follow").checked && !document.hidden) loadLog(); }, 3000);

  // ---------- camera ----------
  var camVisible = { frame: false, thumb: false };
  function camTransform(s) {
    var tf = [];
    if (s.rotate) tf.push("rotate(" + s.rotate + "deg)");
    if (s.flip) tf.push("scaleX(-1)");
    return tf.join(" ") || "rotate(0deg)";
  }
  function fitRotated(img, box, rot) {
    // a 90/270 rotated picture swaps its box so it still fits the frame
    if (rot % 180) { img.style.width = box.clientHeight + "px"; img.style.height = box.clientWidth + "px"; }
    else { img.style.width = ""; img.style.height = ""; }
  }
  function setStream(img, on) {
    // only hold a stream while the picture is on screen; ffmpeg stops when nobody watches
    if (on && !img.getAttribute("src")) img.src = "/webcam/stream?t=" + Date.now();
    if (!on && img.getAttribute("src")) { img.removeAttribute("src"); }
  }
  function updateStreams() {
    var c = state.cam, live = !!(c && c.active && c.ffmpeg && c.access_ok) && !document.hidden;
    setStream($("cam-img"), live && camVisible.frame);
    setStream($("cam-thumb-img"), live && camVisible.thumb);
  }
  function renderCamera(c) {
    state.cam = c;
    var s = c.settings, on = s.enabled !== "off";
    segSet($("cam-seg"), document.querySelector('[data-cam="' + (on ? "auto" : "off") + '"]'));

    var sel = $("cam-device");
    if (document.activeElement !== sel) {
    sel.textContent = "";
    if (!c.cameras.length) {
      var o = document.createElement("option"); o.textContent = "No camera plugged in"; o.value = ""; sel.append(o);
    }
    c.cameras.forEach(function (d) {
      var o = document.createElement("option");
      o.value = d.path; o.textContent = d.name + "  (" + d.node + ")";
      o.selected = d.path === c.active; sel.append(o);
    });
    }
    sel.disabled = c.cameras.length < 2;
    $("cam-res").value = s.resolution; $("cam-fps").value = String(s.fps);
    $("cam-rot-label").textContent = s.rotate + "°";
    $("cam-flip").setAttribute("aria-pressed", s.flip);
    $("cam-flip").classList.toggle("btn-primary", !!s.flip);

    var title = "", sub = "", cmd = "";
    if (!c.ffmpeg) { title = "ffmpeg is not installed"; sub = "The live view needs ffmpeg. Install it with your package manager, then restart the web UI service."; }
    else if (!c.access_ok) { title = "No permission to open the camera"; sub = "Run this once, then log out and back in"; cmd = c.fix; }
    else if (c.error && c.active && !c.has_frame) { title = "The camera gave no picture"; sub = c.error; }
    $("cam-notice").hidden = !title;
    $("cam-notice-title").textContent = title; $("cam-notice-sub").textContent = sub;
    $("cam-cmd-row").hidden = !cmd; $("cam-cmd").textContent = cmd || "";

    var live = !!(c.active && c.ffmpeg && c.access_ok);
    $("cam-img").hidden = !live; $("cam-live").hidden = !live;
    $("cam-empty").hidden = live;
    $("cam-thumb").hidden = !live;
    $("cam-snap").hidden = !live;
    $("cam-empty-title").textContent = !on ? "Camera off" : c.cameras.length ? "Camera unavailable" : "No camera";
    $("cam-empty-text").textContent = !on ? "Turn it on to see the printer."
      : c.cameras.length ? "See the note below." : "Plug in a USB camera; it shows up here.";
    $("cam-live-text").textContent = c.transcoding ? "live · encoded" : "live";
    $("cam-sub").textContent = c.registered
      ? "Live view from " + (c.cameras.filter(function (d) { return d.path === c.active; })[0] || {}).name + ". Also in Mainsail and used for timelapses."
      : "Live view from a USB camera, also shown in Mainsail and used for timelapses";

    var tf = camTransform(s);
    [["cam-img", "cam-frame"], ["cam-thumb-img", "cam-thumb"]].forEach(function (p) {
      $(p[0]).style.setProperty("--cam-tf", tf); fitRotated($(p[0]), $(p[1]), s.rotate);
    });
    updateStreams();
  }
  function loadCamera() { return api("/hub/api/camera").then(renderCamera); }
  function saveCamera(patch) {
    return api("/hub/api/camera", { method: "POST", body: patch }).then(function (r) {
      if (r.ok === false) return toast(r.error || "Could not save", true);
      // new settings: reconnect the picture
      setStream($("cam-img"), false); setStream($("cam-thumb-img"), false);
      renderCamera(r);
    });
  }
  document.querySelectorAll("[data-cam]").forEach(function (b) {
    b.addEventListener("click", function () { saveCamera({ enabled: b.dataset.cam }); });
  });
  $("cam-device").addEventListener("change", function (e) { saveCamera({ device: e.target.value || null }); });
  $("cam-res").addEventListener("change", function (e) { saveCamera({ resolution: e.target.value }); });
  $("cam-fps").addEventListener("change", function (e) { saveCamera({ fps: +e.target.value }); });
  $("cam-rotate").addEventListener("click", function () { saveCamera({ rotate: ((state.cam ? state.cam.settings.rotate : 0) + 90) % 360 }); });
  $("cam-flip").addEventListener("click", function () { saveCamera({ flip: !(state.cam && state.cam.settings.flip) }); });
  $("cam-copy").addEventListener("click", function () {
    navigator.clipboard.writeText($("cam-cmd").textContent.replace(/\s+#.*$/, "")).then(function () { toast("Copied"); });
  });
  ["cam-img", "cam-thumb-img"].forEach(function (id) {
    $(id).addEventListener("error", function () {
      // stream dropped (camera unplugged, settings changed): retry on the next poll
      $(id).removeAttribute("src");
    });
  });
  var camIo = new IntersectionObserver(function (entries) {
    entries.forEach(function (e) { camVisible[e.target.id === "cam-frame" ? "frame" : "thumb"] = e.isIntersecting; });
    updateStreams();
  });
  camIo.observe($("cam-frame")); camIo.observe($("cam-thumb"));
  document.addEventListener("visibilitychange", updateStreams);
  window.addEventListener("resize", function () { if (state.cam) renderCamera(state.cam); });

  // ---------- nav ----------
  var links = document.querySelectorAll(".nav .nav-item");
  var io = new IntersectionObserver(function (entries) {
    entries.forEach(function (e) {
      if (!e.isIntersecting) return;
      links.forEach(function (a) { a.classList.toggle("is-active", a.getAttribute("href") === "#" + e.target.id); });
    });
  }, { rootMargin: "-20% 0px -70% 0px" });
  ["overview", "camera", "connection", "services", "logs", "backup"].forEach(function (id) { io.observe($(id)); });
  document.addEventListener("keydown", function (e) {
    if (e.key.toLowerCase() === "m" && !e.ctrlKey && !e.metaKey && !e.altKey && !/input|textarea/i.test(e.target.tagName)) location.href = "/";
  });
  $("host").textContent = location.hostname === "127.0.0.1" || location.hostname === "localhost" ? "this computer" : location.hostname;

  segSet($("log-seg"), document.querySelector("[data-log].is-on"));
  pollStatus(); loadSerial(); loadLog(); loadCamera();
  setInterval(function () { if (!document.hidden) loadSerial(); }, 5000);
  setInterval(function () { if (!document.hidden) loadCamera(); }, 3000);
})();
