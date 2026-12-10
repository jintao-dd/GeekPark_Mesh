/* Mesh admin — nav drawer only. No decorative WebGL / count-up. */
(function () {
  "use strict";

  function initNav() {
    var toggle = document.querySelector(".adm-nav-toggle");
    var scrim = document.querySelector(".adm-scrim");
    if (!toggle) return;

    function close() {
      document.body.classList.remove("adm-nav-open");
      toggle.setAttribute("aria-expanded", "false");
    }
    function open() {
      document.body.classList.add("adm-nav-open");
      toggle.setAttribute("aria-expanded", "true");
    }

    toggle.addEventListener("click", function () {
      if (document.body.classList.contains("adm-nav-open")) close();
      else open();
    });
    if (scrim) scrim.addEventListener("click", close);
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") close();
    });
    document.querySelectorAll(".adm-side-nav a").forEach(function (a) {
      a.addEventListener("click", function () {
        if (window.matchMedia("(max-width: 900px)").matches) close();
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initNav);
  } else {
    initNav();
  }
})();
