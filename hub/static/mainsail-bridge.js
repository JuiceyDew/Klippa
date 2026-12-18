// Adds a "Setup" link to Mainsail's top bar that opens the klipper-webui hub.
// Mainsail re-renders its top bar, so the link is re-added when it disappears.
(function () {
  "use strict";
  var ICON =
    '<svg viewBox="0 0 24 24" fill="none" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6"/></svg>';

  function ensureLink() {
    if (document.querySelector(".kw-hub-link")) return;
    var bar = document.querySelector("header.topbar .v-toolbar__content");
    if (!bar) return;
    var a = document.createElement("a");
    a.className = "kw-hub-link";
    a.href = "/hub";
    a.title = "Setup: services, serial port, logs, backup";
    a.innerHTML = ICON + "<span>Setup</span>";
    // Place it just before the right-hand action group (e-stop, notifications, settings).
    var spacer = bar.querySelector(".v-spacer, .spacer");
    if (spacer && spacer.nextSibling) bar.insertBefore(a, spacer.nextSibling);
    else bar.appendChild(a);
  }

  var pending = false;
  new MutationObserver(function () {
    if (pending) return;
    pending = true;
    requestAnimationFrame(function () { pending = false; ensureLink(); });
  }).observe(document.documentElement, { childList: true, subtree: true });
  ensureLink();
})();
