/*
 * A signature pad on a canvas (pointer events: a finger, a pen or a mouse). The strokes are kept in
 * the pad object as fractions of the canvas, so the page can draw again (a resize, a new draw of the
 * review page) without losing the signature. `toDataURL()` is a PNG, or "" when nothing was drawn.
 *
 *   const pad = RCJJudge.SignaturePad.create();
 *   RCJJudge.SignaturePad.mount(canvas, pad, onChange);   // after every draw of the page
 *
 * Browser: window.RCJJudge.SignaturePad.
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});

  function create() {
    const strokes = [];
    return {
      strokes,
      isEmpty: () => strokes.length === 0,
      clear: () => { strokes.length = 0; },
      toDataURL() {
        if (!strokes.length) return "";
        const canvas = document.createElement("canvas");
        canvas.width = 600;
        canvas.height = 200;
        draw(canvas.getContext("2d"), strokes, 600, 200, 3);
        return canvas.toDataURL("image/png");
      },
    };
  }

  function draw(ctx, strokes, w, h, width) {
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, w, h);
    ctx.lineWidth = width;
    ctx.lineCap = ctx.lineJoin = "round";
    ctx.strokeStyle = "#2c1a10";
    strokes.forEach((s) => {
      ctx.beginPath();
      s.forEach((p, i) => (i ? ctx.lineTo(p[0] * w, p[1] * h) : ctx.moveTo(p[0] * w, p[1] * h)));
      if (s.length === 1) ctx.lineTo(s[0][0] * w + 0.1, s[0][1] * h);
      ctx.stroke();
    });
  }

  // Draws the pad's strokes on `canvas` (sharp on a high-density screen) and takes new ones.
  function mount(canvas, pad, onChange) {
    const box = canvas.getBoundingClientRect();
    const ratio = root.devicePixelRatio || 1;
    canvas.width = Math.max(1, Math.round(box.width * ratio));
    canvas.height = Math.max(1, Math.round(box.height * ratio));
    const ctx = canvas.getContext("2d");
    const paint = () => draw(ctx, pad.strokes, canvas.width, canvas.height, 3 * ratio);
    paint();
    let current = null;
    const point = (e) => {
      const b = canvas.getBoundingClientRect();
      return [(e.clientX - b.left) / b.width, (e.clientY - b.top) / b.height];
    };
    canvas.onpointerdown = (e) => {
      e.preventDefault();
      canvas.setPointerCapture(e.pointerId);
      current = [point(e)];
      pad.strokes.push(current);
      paint();
    };
    canvas.onpointermove = (e) => {
      if (!current) return;
      current.push(point(e));
      paint();
    };
    const end = () => {
      if (!current) return;
      current = null;
      if (onChange) onChange();
    };
    canvas.onpointerup = canvas.onpointercancel = end;
  }

  J.SignaturePad = { create, mount };
})(window);
