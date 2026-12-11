// AI MEDIA STUDIO admin UI helpers (no inline scripts: CSP script-src 'self').
(function () {
  "use strict";

  // Confirmation for destructive / costly actions.
  document.addEventListener("submit", function (event) {
    var form = event.target;
    var message = form.getAttribute("data-confirm");
    if (message && !window.confirm(message)) {
      event.preventDefault();
      return;
    }
    var buttons = form.querySelectorAll("button");
    buttons.forEach(function (b) { b.disabled = true; });
  });

  // Bar chart heights (set via CSSOM so no inline style attributes are needed).
  document.querySelectorAll(".bar span[data-h]").forEach(function (el) {
    var h = parseInt(el.getAttribute("data-h"), 10) || 0;
    el.style.height = Math.max(1, Math.min(100, h)) + "%";
  });

  // Optional auto refresh (dashboard), paused while the user is typing.
  var marker = document.querySelector("[data-autorefresh]");
  if (marker) {
    var seconds = parseInt(marker.getAttribute("data-autorefresh"), 10) || 60;
    setInterval(function () {
      var active = document.activeElement;
      if (document.visibilityState === "visible" &&
          !(active && /INPUT|TEXTAREA|SELECT/.test(active.tagName))) {
        window.location.reload();
      }
    }, seconds * 1000);
  }
})();
