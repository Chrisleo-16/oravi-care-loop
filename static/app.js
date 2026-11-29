/* Countdown for the ward session chip. The server sends the seconds left, so a wrong tablet clock cannot change it. */
(function () {
  var chip = document.querySelector("[data-countdown]");
  if (!chip) { return; }
  var left = parseInt(chip.getAttribute("data-countdown"), 10);
  var mins = chip.querySelector(".mins");
  var label = chip.querySelector(".ward-left");
  var started = Date.now();
  function tick() {
    var remaining = left - Math.floor((Date.now() - started) / 1000);
    if (remaining <= 0) {
      chip.classList.add("over");
      chip.classList.remove("soon");
      if (label) { label.textContent = "Session ended"; }
      return;
    }
    if (remaining <= 300) { chip.classList.add("soon"); }
    if (mins) { mins.textContent = String(Math.ceil(remaining / 60)); }
    setTimeout(tick, 1000);
  }
  tick();
})();

/* Camera QR scanner. Native BarcodeDetector when present, otherwise the vendored jsQR decoder. */
(function () {
  var active = null;

  function $(sel, root) { return (root || document).querySelector(sel); }

  function setMsg(root, text) {
    var m = $(".scan-msg", root);
    if (m) { m.textContent = text || ""; }
  }

  function stop(root) {
    if (!root) { return; }
    var video = $(".scan-video", root);
    if (video && video.srcObject) {
      video.srcObject.getTracks().forEach(function (t) { t.stop(); });
      video.srcObject = null;
    }
    var panel = $(".scan-panel", root);
    if (panel) { panel.hidden = true; }
    if (root._scanTimer) { clearTimeout(root._scanTimer); root._scanTimer = null; }
    active = null;
  }

  function targetPath(text) {
    text = (text || "").trim();
    try {
      var u = new URL(text, window.location.origin);
      if (u.origin === window.location.origin && /^\/(s|bed|p)\//.test(u.pathname)) {
        return u.pathname + u.search;
      }
    } catch (e) {}
    return null;
  }

  function accept(root, text) {
    text = (text || "").trim();
    if (!text) { return; }
    stop(root);
    var path = targetPath(text);
    if (path) {
      window.location.href = path;
      return;
    }
    var form = root.closest("form");
    var input = $(".scan-input", root);
    if (input) { input.value = text; }
    var action = form ? (form.getAttribute("action") || "") : "";
    if (!form || action === "/scan" || action.indexOf("/scan?") === 0) {
      window.location.href = "/scan?scan=" + encodeURIComponent(text);
      return;
    }
    form.submit();
  }

  function tickJsQR(root, video, canvas, ctx) {
    if (!root.isConnected || active !== root) { return; }
    if (video.readyState >= 2 && video.videoWidth) {
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      ctx.drawImage(video, 0, 0);
      var img = ctx.getImageData(0, 0, canvas.width, canvas.height);
      var result = window.jsQR(img.data, img.width, img.height, { inversionAttempts: "dontInvert" });
      if (result && result.data) { accept(root, result.data); return; }
    }
    root._scanTimer = setTimeout(function () { tickJsQR(root, video, canvas, ctx); }, 80);
  }

  function tickDetector(root, video, detector) {
    if (!root.isConnected || active !== root) { return; }
    detector.detect(video).then(function (codes) {
      if (codes && codes.length && codes[0].rawValue) { accept(root, codes[0].rawValue); return; }
      root._scanTimer = setTimeout(function () { tickDetector(root, video, detector); }, 80);
    }).catch(function () {
      root._scanTimer = setTimeout(function () { tickDetector(root, video, detector); }, 200);
    });
  }

  function loadJsQR(cb) {
    if (window.jsQR) { cb(); return; }
    var s = document.createElement("script");
    s.src = "/static/jsQR.js";
    s.onload = function () { cb(); };
    s.onerror = function () { cb(new Error("load")); };
    document.head.appendChild(s);
  }

  function start(root) {
    if (!root) { return; }
    if (active && active !== root) { stop(active); }
    var panel = $(".scan-panel", root);
    var video = $(".scan-video", root);
    panel.hidden = false;
    setMsg(root, "Starting the camera. Keep the code inside the frame.");
    if (!window.isSecureContext) {
      setMsg(root, "This browser only allows the camera on HTTPS or on this same computer. On a hospital network over HTTP, use the tablet camera app to open the code, or type the code instead.");
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      setMsg(root, "This browser does not provide a camera here. Type the code instead, or use the tablet camera app to open the wristband link.");
      return;
    }
    navigator.mediaDevices.getUserMedia({
      audio: false,
      video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 }, height: { ideal: 720 } }
    }).then(function (stream) {
      video.srcObject = stream;
      return video.play();
    }).then(function () {
      active = root;
      var track = video.srcObject && video.srcObject.getVideoTracks()[0];
      var torchBtn = $(".scan-torch", root);
      var caps = track && track.getCapabilities ? track.getCapabilities() : {};
      if (caps && caps.torch && torchBtn) {
        torchBtn.hidden = false;
        torchBtn.setAttribute("aria-pressed", "false");
        torchBtn.onclick = function () {
          var on = torchBtn.getAttribute("aria-pressed") === "true";
          track.applyConstraints({ advanced: [{ torch: !on }] }).then(function () {
            torchBtn.setAttribute("aria-pressed", on ? "false" : "true");
            torchBtn.textContent = on ? "Turn torch on" : "Turn torch off";
          }).catch(function () {});
        };
      }
      setMsg(root, "Point the camera at the wristband, bed label or medication barcode.");
      if (window.BarcodeDetector) {
        try {
          var det = new BarcodeDetector({ formats: ["qr_code"] });
          tickDetector(root, video, det);
          return;
        } catch (e) {}
      }
      loadJsQR(function (err) {
        if (err || !window.jsQR) {
          setMsg(root, "The camera started, but the QR decoder could not be loaded. Type the code instead.");
          return;
        }
        var canvas = document.createElement("canvas");
        var ctx = canvas.getContext("2d", { willReadFrequently: true });
        tickJsQR(root, video, canvas, ctx);
      });
    }).catch(function (err) {
      var denied = err && (err.name === "NotAllowedError" || err.name === "PermissionDeniedError");
      setMsg(root, denied
        ? "Camera access was denied. Allow the camera in the browser settings, or type the code instead."
        : "The camera could not be started. Type the code instead, or use the tablet camera app to open the wristband link.");
    });
  }

  document.addEventListener("click", function (e) {
    var startBtn = e.target.closest && e.target.closest(".scan-start");
    if (startBtn) {
      e.preventDefault();
      start(startBtn.closest("[data-scanner]"));
    }
    var closeBtn = e.target.closest && e.target.closest(".scan-close");
    if (closeBtn) {
      e.preventDefault();
      stop(closeBtn.closest("[data-scanner]"));
    }
  });
})();
