/* Mesh admin — drawer + quiet reveal (minimalist-ui motion) */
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

  function initReveal() {
    var nodes = document.querySelectorAll("[data-reveal]");
    if (!nodes.length) return;
    if (!window.matchMedia("(prefers-reduced-motion: no-preference)").matches) {
      nodes.forEach(function (el) {
        el.classList.add("is-in");
      });
      return;
    }
    if (!("IntersectionObserver" in window)) {
      nodes.forEach(function (el) {
        el.classList.add("is-in");
      });
      return;
    }
    var io = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (entry) {
          if (!entry.isIntersecting) return;
          var el = entry.target;
          var delay = Number(el.getAttribute("data-reveal-delay") || 0);
          window.setTimeout(function () {
            el.classList.add("is-in");
          }, delay);
          io.unobserve(el);
        });
      },
      { rootMargin: "0px 0px -8% 0px", threshold: 0.08 }
    );
    nodes.forEach(function (el, i) {
      if (!el.hasAttribute("data-reveal-delay")) {
        el.setAttribute("data-reveal-delay", String(Math.min(i * 70, 420)));
      }
      io.observe(el);
    });
  }

  function boot() {
    initNav();
    initReveal();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
