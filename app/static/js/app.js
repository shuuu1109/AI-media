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

// Copy buttons: <button data-copy="element-id">
(function () {
  "use strict";
  document.querySelectorAll("button[data-copy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var el = document.getElementById(btn.getAttribute("data-copy"));
      if (!el) { return; }
      var done = function () { btn.textContent = "コピーしました"; };
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(el.value).then(done, function () { el.select(); document.execCommand("copy"); done(); });
      } else { el.focus(); el.select(); document.execCommand("copy"); done(); }
    });
  });
  // Voice picker writes engine|voice into the hidden fields of its form.
  document.querySelectorAll("select[data-voice-pick]").forEach(function (sel) {
    sel.addEventListener("change", function () {
      var parts = sel.value.split("|");
      sel.form.querySelector("input[name=engine]").value = parts[0];
      sel.form.querySelector("input[name=voice]").value = parts[1];
    });
  });
})();
