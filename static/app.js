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
