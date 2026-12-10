/* Mesh admin v2 — drawer, count-up, richer WebGL mesh */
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
      el.style.animationDelay = Math.min(i * 0.06, 0.5) + "s";
    });
  }

  function easeOutCubic(t) {
    return 1 - Math.pow(1 - t, 3);
  }

  function initCountUp() {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      document.querySelectorAll("[data-count]").forEach(function (el) {
        el.textContent = el.getAttribute("data-count") || "0";
      });
      return;
    }
    document.querySelectorAll("[data-count]").forEach(function (el) {
      var target = parseInt(el.getAttribute("data-count") || "0", 10) || 0;
      var start = performance.now();
      var dur = 900;
      function tick(now) {
        var p = Math.min(1, (now - start) / dur);
        el.textContent = String(Math.round(target * easeOutCubic(p)));
        if (p < 1) requestAnimationFrame(tick);
      }
      requestAnimationFrame(tick);
    });
  }

  function initHeroViz() {
    var host = document.getElementById("admHeroViz");
    if (!host) return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      host.style.background =
        "radial-gradient(circle at 35% 40%, rgba(214,255,75,.28), transparent 55%), #0a0c10";
      return;
    }

    var canvas = document.createElement("canvas");
    host.appendChild(canvas);
    var gl = canvas.getContext("webgl", { alpha: true, antialias: true, premultipliedAlpha: false });
    if (!gl) {
      initHeroViz2d(canvas);
      return;
    }

    function shader(type, src) {
      var s = gl.createShader(type);
      gl.shaderSource(s, src);
      gl.compileShader(s);
      return s;
    }

    var vs = [
      "attribute vec2 aPos;",
      "attribute float aSeed;",
      "uniform float uT;",
      "uniform float uR;",
      "varying float vA;",
      "void main(){",
      "  float wob=0.03*sin(uT*0.85+aSeed*6.283);",
      "  vec2 p=aPos+vec2(wob,-wob*0.7);",
      "  gl_Position=vec4(p,0.0,1.0);",
      "  gl_PointSize=(2.4+2.6*(0.5+0.5*sin(uT*1.4+aSeed*10.0)))*uR;",
      "  vA=0.55+0.45*sin(uT+aSeed*8.0);",
      "}",
    ].join("\n");

    var fs = [
      "precision mediump float;",
      "varying float vA;",
      "void main(){",
      "  vec2 c=gl_PointCoord-vec2(0.5);",
      "  float d=length(c);",
      "  if(d>0.5) discard;",
      "  float a=smoothstep(0.5,0.08,d)*vA;",
      "  gl_FragColor=vec4(0.839,1.0,0.294,a);",
      "}",
    ].join("\n");

    var prog = gl.createProgram();
    gl.attachShader(prog, shader(gl.VERTEX_SHADER, vs));
    gl.attachShader(prog, shader(gl.FRAGMENT_SHADER, fs));
    gl.linkProgram(prog);

    var lvs = "attribute vec2 a;void main(){gl_Position=vec4(a,0.0,1.0);}";
    var lfs = [
      "precision mediump float;",
      "uniform float uA;",
      "uniform vec3 uC;",
      "void main(){gl_FragColor=vec4(uC,uA);}",
    ].join("\n");
    var lineProg = gl.createProgram();
    gl.attachShader(lineProg, shader(gl.VERTEX_SHADER, lvs));
    gl.attachShader(lineProg, shader(gl.FRAGMENT_SHADER, lfs));
    gl.linkProgram(lineProg);

    var N = 72;
    var pos = new Float32Array(N * 2);
    var seed = new Float32Array(N);
    for (var i = 0; i < N; i++) {
      var t = i / N;
      var ang = t * Math.PI * 2 * 1.7;
      var r = 0.18 + (i % 7) * 0.07 + 0.04 * Math.sin(i * 1.7);
      pos[i * 2] = Math.cos(ang) * r * 1.55;
      pos[i * 2 + 1] = Math.sin(ang * 0.92) * r * 1.1;
      seed[i] = Math.random();
    }

    var posBuf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, posBuf);
    gl.bufferData(gl.ARRAY_BUFFER, pos, gl.STATIC_DRAW);
    var seedBuf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, seedBuf);
    gl.bufferData(gl.ARRAY_BUFFER, seed, gl.STATIC_DRAW);

    var edges = [];
    for (var a = 0; a < N; a++) {
      for (var b = a + 1; b < N; b++) {
        var dx = pos[a * 2] - pos[b * 2];
        var dy = pos[a * 2 + 1] - pos[b * 2 + 1];
        if (dx * dx + dy * dy < 0.11) edges.push(a, b);
      }
    }
    var linePts = new Float32Array(edges.length * 2);
    for (var e = 0; e < edges.length; e++) {
      var idx = edges[e];
      linePts[e * 2] = pos[idx * 2];
      linePts[e * 2 + 1] = pos[idx * 2 + 1];
    }
    var lineBuf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, lineBuf);
    gl.bufferData(gl.ARRAY_BUFFER, linePts, gl.STATIC_DRAW);

    var dprScale = 1;
    function resize() {
      var dpr = Math.min(window.devicePixelRatio || 1, 2);
      dprScale = dpr;
      var w = host.clientWidth || 320;
      var h = Math.max(host.clientHeight || 168, 140);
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

    var uT = gl.getUniformLocation(prog, "uT");
    var uR = gl.getUniformLocation(prog, "uR");
    var aPos = gl.getAttribLocation(prog, "aPos");
    var aSeed = gl.getAttribLocation(prog, "aSeed");
    var la = gl.getAttribLocation(lineProg, "a");
    var uA = gl.getUniformLocation(lineProg, "uA");
    var uC = gl.getUniformLocation(lineProg, "uC");

    var t0 = performance.now();
    function frame(now) {
      var t = (now - t0) / 1000;
      gl.clearColor(0.04, 0.05, 0.07, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);

      gl.useProgram(lineProg);
      gl.uniform1f(uA, 0.16 + 0.1 * Math.sin(t * 0.8));
      /* copper-ish lines */
      gl.uniform3f(uC, 0.77, 0.48, 0.23);
      gl.bindBuffer(gl.ARRAY_BUFFER, lineBuf);
      gl.enableVertexAttribArray(la);
      gl.vertexAttribPointer(la, 2, gl.FLOAT, false, 0, 0);
      gl.drawArrays(gl.LINES, 0, edges.length);

      gl.uniform1f(uA, 0.12 + 0.08 * Math.cos(t * 1.1));
      gl.uniform3f(uC, 0.37, 0.78, 1.0);
      gl.drawArrays(gl.LINES, 0, edges.length);

      gl.useProgram(prog);
      gl.uniform1f(uT, t);
      gl.uniform1f(uR, dprScale);
      gl.bindBuffer(gl.ARRAY_BUFFER, posBuf);
      gl.enableVertexAttribArray(aPos);
      gl.vertexAttribPointer(aPos, 2, gl.FLOAT, false, 0, 0);
      gl.bindBuffer(gl.ARRAY_BUFFER, seedBuf);
      gl.enableVertexAttribArray(aSeed);
      gl.vertexAttribPointer(aSeed, 1, gl.FLOAT, false, 0, 0);
      gl.drawArrays(gl.POINTS, 0, N);
      requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
  }

  function initHeroViz2d(canvas) {
    var host = canvas.parentElement;
    var ctx = canvas.getContext("2d");
    var nodes = [];
    for (var i = 0; i < 36; i++) {
      nodes.push({
        x: Math.random(),
        y: Math.random(),
        vx: (Math.random() - 0.5) * 0.00035,
        vy: (Math.random() - 0.5) * 0.00035,
      });
    }
    function resize() {
      var dpr = Math.min(window.devicePixelRatio || 1, 2);
      var w = host.clientWidth || 320;
      var h = Math.max(host.clientHeight || 168, 140);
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
      var h = Math.max(host.clientHeight || 168, 140);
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
          if (d2 < 100 * 100) {
            var alpha = 0.28 * (1 - d2 / 10000);
            ctx.strokeStyle = "rgba(196,122,58," + alpha + ")";
            ctx.beginPath();
            ctx.moveTo(nodes[a].x * w, nodes[a].y * h);
            ctx.lineTo(nodes[b].x * w, nodes[b].y * h);
            ctx.stroke();
          }
        }
      }
      nodes.forEach(function (n) {
        ctx.fillStyle = "rgba(214,255,75,0.92)";
        ctx.beginPath();
        ctx.arc(n.x * w, n.y * h, 2.4, 0, Math.PI * 2);
        ctx.fill();
      });
      requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);
  }

  function boot() {
    initNav();
    initStagger();
    initCountUp();
    initHeroViz();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
