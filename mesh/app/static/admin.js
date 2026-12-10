/* Mesh admin shell: nav drawer + optional WebGL mesh accent */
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

  function initStagger() {
    document.querySelectorAll(".adm-issue-card[data-stagger]").forEach(function (el, i) {
      el.style.animationDelay = Math.min(i * 0.05, 0.45) + "s";
    });
  }

  /** Lightweight WebGL point-mesh (no Three.js). Falls back to 2D canvas. */
  function initHeroViz() {
    var host = document.getElementById("admHeroViz");
    if (!host) return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      host.style.background =
        "radial-gradient(circle at 30% 40%, rgba(198,255,63,.25), transparent 55%), #0c221d";
      return;
    }

    var canvas = document.createElement("canvas");
    host.appendChild(canvas);
    var gl = canvas.getContext("webgl", { alpha: true, antialias: true });
    if (!gl) {
      initHeroViz2d(canvas);
      return;
    }

    var vs = [
      "attribute vec2 a;",
      "uniform float uT,uR;",
      "void main(){",
      "  float s=0.015*sin(uT*0.7+a.x*8.0+a.y*5.0);",
      "  vec2 p=a+vec2(s,-s*0.6);",
      "  gl_Position=vec4(p,0.0,1.0);",
      "  gl_PointSize=(2.2+1.8*sin(uT+a.x*12.0))*uR;",
      "}",
    ].join("\n");
    var fs = [
      "precision mediump float;",
      "void main(){",
      "  float d=length(gl_PointCoord-vec2(0.5));",
      "  if(d>0.5) discard;",
      "  float a=smoothstep(0.5,0.1,d);",
      "  gl_FragColor=vec4(0.776,1.0,0.247,a*0.85);",
      "}",
    ].join("\n");

    function shader(type, src) {
      var s = gl.createShader(type);
      gl.shaderSource(s, src);
      gl.compileShader(s);
      return s;
    }
    var prog = gl.createProgram();
    gl.attachShader(prog, shader(gl.VERTEX_SHADER, vs));
    gl.attachShader(prog, shader(gl.FRAGMENT_SHADER, fs));
    gl.linkProgram(prog);
    gl.useProgram(prog);

    var N = 64;
    var pts = new Float32Array(N * 2);
    for (var i = 0; i < N; i++) {
      var ang = (i / N) * Math.PI * 2;
      var r = 0.25 + (i % 5) * 0.08;
      pts[i * 2] = Math.cos(ang) * r * 1.4;
      pts[i * 2 + 1] = Math.sin(ang * 1.3) * r;
    }
    var buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, pts, gl.STATIC_DRAW);
    var loc = gl.getAttribLocation(prog, "a");
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    var uT = gl.getUniformLocation(prog, "uT");
    var uR = gl.getUniformLocation(prog, "uR");

    var lineProg = null;
    (function () {
      var lvs = [
        "attribute vec2 a;",
        "void main(){gl_Position=vec4(a,0.0,1.0);}",
      ].join("\n");
      var lfs = [
        "precision mediump float;",
        "uniform float uA;",
        "void main(){gl_FragColor=vec4(0.04,0.65,0.62,uA);}",
      ].join("\n");
      lineProg = gl.createProgram();
      gl.attachShader(lineProg, shader(gl.VERTEX_SHADER, lvs));
      gl.attachShader(lineProg, shader(gl.FRAGMENT_SHADER, lfs));
      gl.linkProgram(lineProg);
    })();

    var edges = [];
    for (var a = 0; a < N; a++) {
      for (var b = a + 1; b < N; b++) {
        var dx = pts[a * 2] - pts[b * 2];
        var dy = pts[a * 2 + 1] - pts[b * 2 + 1];
        if (dx * dx + dy * dy < 0.12) edges.push(a, b);
      }
    }
    var linePts = new Float32Array(edges.length * 2);
    for (var e = 0; e < edges.length; e++) {
      var idx = edges[e];
      linePts[e * 2] = pts[idx * 2];
      linePts[e * 2 + 1] = pts[idx * 2 + 1];
    }
    var lineBuf = gl.createBuffer();

    var dprScale = 1;
    function resize() {
      var dpr = Math.min(window.devicePixelRatio || 1, 2);
      dprScale = dpr;
      var w = host.clientWidth || 320;
      var h = host.clientHeight || 160;
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
      canvas.style.width = w + "px";
      canvas.style.height = h + "px";
      gl.viewport(0, 0, canvas.width, canvas.height);
    }

    gl.enable(gl.BLEND);
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
    resize();
    window.addEventListener("resize", resize);

    var t0 = performance.now();
    function frame(now) {
      var t = (now - t0) / 1000;
      gl.clearColor(0.05, 0.12, 0.1, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);

      gl.useProgram(lineProg);
      var uA = gl.getUniformLocation(lineProg, "uA");
      gl.uniform1f(uA, 0.22 + 0.08 * Math.sin(t * 0.9));
      gl.bindBuffer(gl.ARRAY_BUFFER, lineBuf);
      gl.bufferData(gl.ARRAY_BUFFER, linePts, gl.STATIC_DRAW);
      var la = gl.getAttribLocation(lineProg, "a");
      gl.enableVertexAttribArray(la);
      gl.vertexAttribPointer(la, 2, gl.FLOAT, false, 0, 0);
      gl.drawArrays(gl.LINES, 0, edges.length);

      gl.useProgram(prog);
      gl.uniform1f(uT, t);
      gl.uniform1f(uR, dprScale);
      gl.bindBuffer(gl.ARRAY_BUFFER, buf);
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
      gl.drawArrays(gl.POINTS, 0, N);
      requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
  }

  function initHeroViz2d(canvas) {
    var host = canvas.parentElement;
    var ctx = canvas.getContext("2d");
    var nodes = [];
    for (var i = 0; i < 28; i++) {
      nodes.push({
        x: Math.random(),
        y: Math.random(),
        vx: (Math.random() - 0.5) * 0.00025,
        vy: (Math.random() - 0.5) * 0.00025,
      });
    }
    function resize() {
      var dpr = Math.min(window.devicePixelRatio || 1, 2);
      var w = host.clientWidth || 320;
      var h = host.clientHeight || 160;
      canvas.width = w * dpr;
      canvas.height = h * dpr;
      canvas.style.width = w + "px";
      canvas.style.height = h + "px";
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    resize();
    window.addEventListener("resize", resize);
    function tick() {
      var w = host.clientWidth || 320;
      var h = host.clientHeight || 160;
      ctx.clearRect(0, 0, w, h);
      nodes.forEach(function (n) {
        n.x += n.vx;
        n.y += n.vy;
        if (n.x < 0 || n.x > 1) n.vx *= -1;
        if (n.y < 0 || n.y > 1) n.vy *= -1;
      });
      for (var a = 0; a < nodes.length; a++) {
        for (var b = a + 1; b < nodes.length; b++) {
          var dx = (nodes[a].x - nodes[b].x) * w;
          var dy = (nodes[a].y - nodes[b].y) * h;
          var d2 = dx * dx + dy * dy;
          if (d2 < 90 * 90) {
            ctx.strokeStyle = "rgba(10,167,159," + (0.35 * (1 - d2 / 8100)) + ")";
            ctx.beginPath();
            ctx.moveTo(nodes[a].x * w, nodes[a].y * h);
            ctx.lineTo(nodes[b].x * w, nodes[b].y * h);
            ctx.stroke();
          }
        }
      }
      nodes.forEach(function (n) {
        ctx.fillStyle = "rgba(198,255,63,0.9)";
        ctx.beginPath();
        ctx.arc(n.x * w, n.y * h, 2.2, 0, Math.PI * 2);
        ctx.fill();
      });
      requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      initNav();
      initStagger();
      initHeroViz();
    });
  } else {
    initNav();
    initStagger();
    initHeroViz();
  }
})();
