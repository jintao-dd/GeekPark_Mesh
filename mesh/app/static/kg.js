(function () {
  "use strict";
  var KEY = "mesh_kg_collapsed";
  function applyCollapsed(on) {
    document.body.classList.toggle("kg-collapsed", !!on);
    try { localStorage.setItem(KEY, on ? "1" : "0"); } catch (_) {}
  }
  var btn = document.getElementById("kgCollapse");
  if (btn) {
    try { if (localStorage.getItem(KEY) === "1") applyCollapsed(true); } catch (_) {}
    btn.addEventListener("click", function () {
      if (window.matchMedia("(max-width: 900px)").matches) {
        document.body.classList.toggle("kg-nav-open");
        return;
      }
      applyCollapsed(!document.body.classList.contains("kg-collapsed"));
    });
  }
})();
