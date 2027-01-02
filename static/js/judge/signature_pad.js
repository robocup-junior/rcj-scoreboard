/*
 * A signature pad on a canvas (pointer events: a finger, a pen or a mouse). The strokes are kept in
 * the pad object as fractions of the box they were drawn in (`size`), so the page can draw again (a
 * new draw of the review page) or change the canvas's size (the tablet turned) without losing the
 * signature or stretching it: it is scaled evenly into the new box. `toDataURL()` is a PNG, or "" when nothing was drawn.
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
      size: null, // { width, height } of the canvas the strokes are fractions of
      isEmpty: () => strokes.length === 0,
      clear() { strokes.length = 0; this.size = null; },
      toDataURL() {
        if (!strokes.length) return "";
        const canvas = document.createElement("canvas");
        canvas.width = 600;
        canvas.height = Math.round((600 * this.size.height) / this.size.width);
        draw(canvas.getContext("2d"), strokes, 600, canvas.height, 3);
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

  // The pad's strokes as fractions of a `box`: scaled evenly from the box they were drawn in, centred.
  function shown(pad, box) {
    const from = pad.size || box;
    const k = Math.min(box.width / from.width, box.height / from.height);
    const dx = (box.width - from.width * k) / 2, dy = (box.height - from.height * k) / 2;
    return pad.strokes.map((s) => s.map((p) => [(p[0] * from.width * k + dx) / box.width, (p[1] * from.height * k + dy) / box.height]));
  }

  // Draws the pad's strokes on `canvas` (sharp on a high-density screen), again whenever its size changes, and takes new ones.
  function mount(canvas, pad, onChange) {
    const ratio = root.devicePixelRatio || 1;
    const ctx = canvas.getContext("2d");
    const paint = () => draw(ctx, shown(pad, canvas.getBoundingClientRect()), canvas.width, canvas.height, 3 * ratio);
    const resize = () => {
      const box = canvas.getBoundingClientRect();
      if (!box.width) return; // hidden, or gone with an earlier draw of the page
      canvas.width = Math.max(1, Math.round(box.width * ratio));
      canvas.height = Math.max(1, Math.round(box.height * ratio));
      paint();
    };
    resize();
    if (root.ResizeObserver) new ResizeObserver(resize).observe(canvas);
    let current = null;
    const point = (e) => {
      const b = canvas.getBoundingClientRect();
      return [(e.clientX - b.left) / b.width, (e.clientY - b.top) / b.height];
    };
    canvas.onpointerdown = (e) => {
      e.preventDefault();
      canvas.setPointerCapture(e.pointerId);
      // drawing goes on in this box: what is there moves into it as it is shown
      const box = canvas.getBoundingClientRect();
      pad.strokes.splice(0, pad.strokes.length, ...shown(pad, box));
      pad.size = { width: box.width, height: box.height };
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
