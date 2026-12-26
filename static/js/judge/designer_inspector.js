/* The judge screen designer: the Screen tab's inspector for the selected tile (docked beside the
 * preview, never a pop-up). It names the tile, says why a fixed one is locked and sets its size and
 * place with numbers. The grid tab (designer_grid.js) owns the change: `hooks.rect(patch)` tries a
 * new {x, y, w, h} and answers whether it was applied, `hooks.remove()`, `hooks.open()`. The block
 * and group inspectors belong to the Blocks tab. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var esc = D.BlocksUI.esc, pill = D.BlocksUI.pill;
  var KIND = { checkbox: "Checkbox", counter: "Counter", yesno: "Yes/No question", text: "Instruction text", list: "List of victims" };

  function num(label, f, value, min, max) {
    return '<label class="jd-num-f"><span>' + label + '</span><input class="form-control jd-num" type="number" inputmode="numeric" step="8" data-f="' + f + '" value="' + value
      + '" min="' + min + '" max="' + max + '"></label>';
  }

  // The marker of where a block or group came from: the template's, or made in this stage.
  function source(item, template) {
    return item.origin === "stage" ? pill("Added in this stage", "accent") : pill("From template" + (template ? " " + template : ""));
  }

  // ctx: {name, why, locked, kind: "f"|"b"|"g", item, template, tile: {x,y,w,h}, lim, area, device, pageName, deviceName, error}
  function html(ctx) {
    var t = ctx.tile, lim = ctx.lim, pills, out;
    if (ctx.kind === "f") pills = pill("Locked tile", "mute");
    else if (ctx.kind === "g") pills = pill("Group") + (ctx.library ? "" : source(ctx.item, ctx.template));
    else pills = pill(KIND[ctx.item.kind] || ctx.item.kind) + (ctx.library ? "" : source(ctx.item, ctx.template));
    if (ctx.kind === "b" && D.BlocksUI.unlinked(ctx.item, ctx.library)) pills += pill("To do · Not linked", "warn");
    out = '<h3 class="jd-h">' + esc(ctx.name) + '</h3><div class="jd-pills">' + pills + "</div>";
    if (ctx.shares) out += '<p class="jd-hint">Shares the place of ' + esc(ctx.shares) + ": the judge sees it when the flow switches to it. Size and place are that tile's.</p>";
    if (ctx.optional) out += "<p>" + esc(ctx.why) + "</p>";
    if (ctx.locked) {
      out += "<p>" + esc(ctx.why) + '</p><p class="jd-hint">Locked: it cannot be removed. It can be moved and resized within the limits below.</p>';
    }
    if (ctx.clock) out += clockField(ctx.clock);
    out += '<div class="jd-ro">From the left <b>' + t.x + "</b> px · from the top <b>" + t.y + "</b> px · <b>" + t.w + " × " + t.h + "</b> px</div>"
      + '<div class="jd-ro">Width ' + lim.min[0] + "–" + lim.max[0] + " px · height " + lim.min[1] + "–" + lim.max[1] + " px</div>"
      + '<p class="jd-hint">This arrangement is for ' + esc(ctx.pageName) + " · " + esc(ctx.deviceName) + " only.</p>"
      + "<h4>Size and place</h4>"
      + '<div class="jd-nums">' + num("Width (px)", "w", t.w, lim.min[0], Math.min(lim.max[0], ctx.area.w)) + num("Height (px)", "h", t.h, lim.min[1], Math.min(lim.max[1], ctx.area.h))
      + num("Left (px)", "x", t.x, 0, ctx.area.w - t.w) + num("Top (px)", "y", t.y, 0, ctx.area.h - t.h) + "</div>"
      + (ctx.error ? '<div class="jd-err" role="alert">' + esc(ctx.error) + "</div>" : "")
      + '<p class="jd-hint">Keyboard: <kbd>←↑↓→</kbd> move the tile, <kbd>Shift</kbd> + arrows resize it' + (ctx.locked ? "" : ", <kbd>Delete</kbd> removes it") + ".</p>";
    if (ctx.optional) out += '<div class="jd-actions"><button type="button" class="btn btn-sm btn-outline-danger" data-act="remove">Remove from this screen</button></div>';
    else if (!ctx.locked) {
      out += '<div class="jd-actions"><button type="button" class="btn btn-sm btn-outline-secondary" data-act="open">Edit ' + (ctx.kind === "g" ? "the group" : "the block") + " →</button>"
        + '<button type="button" class="btn btn-sm btn-outline-danger" data-act="remove">Remove from this screen</button></div>'
        + (ctx.kind === "g" ? '<p class="jd-hint">Its blocks stay in the group and in the ' + (ctx.library ? "template" : "stage") + '.</p>' : '<p class="jd-hint">It stays a block of the ' + (ctx.library ? "template" : "stage") + '.</p>');
    }
    return out;
  }

  function mmss(sec) { return Math.floor(sec / 60) + ":" + ("0" + (sec % 60)).slice(-2); }

  // The Time input of the rules the run clock fills: one choice for the whole screen. With no link of its own the clock fills the
  // one the rules make it (`default`), so that one shows as chosen (none has a limit: "Not linked" shows, never the first node by itself); a screen whose rules have no Time input has no choice.
  function clockField(c) {
    var current = c.inputs.some(function (i) { return i.id === c.current; }) ? c.current : (c.inputs.filter(function (i) { return i.default; })[0] || {}).id || "";
    var opts = (current ? "" : '<option value="" selected>Not linked: no Time input has a limit</option>') + c.inputs.map(function (i) {
      return '<option value="' + esc(i.id) + '"' + (i.id === current ? " selected" : "") + ">" + esc(i.label) + " · " + (i.limit == null ? "no limit" : mmss(i.limit)) + "</option>";
    }).join("");
    if (!c.inputs.length) return '<p class="jd-hint">The rules have no Time input, so the clock has no limit.</p>';
    return '<div class="jd-field"><label class="form-label" for="jd-clock">Time input</label><select class="form-select" id="jd-clock" data-f="clock">' + opts + "</select>"
      + '<div class="jd-hint">One choice for the whole screen: both run clocks follow it.</div></div>';
  }

  function none() {
    return '<h3 class="jd-h">Nothing selected</h3><p class="jd-hint">Choose a tile to move or resize it, or a block in the palette to place it. <kbd>Esc</kbd> clears.</p>';
  }

  function bind(root, hooks) {
    root.addEventListener("change", function (e) {
      var f = e.target.dataset && e.target.dataset.f;
      if (!f) return;
      if (f === "clock") { hooks.clock(e.target.value); return; }
      var v = parseInt(e.target.value, 10);
      if (isNaN(v)) { hooks.refresh(); return; }
      hooks.rect({ [f]: v });
    });
    root.addEventListener("click", function (e) {
      var b = e.target.closest("[data-act]");
      if (!b || !root.contains(b)) return;
      if (b.dataset.act === "remove") hooks.remove();
      else if (b.dataset.act === "open") hooks.open();
    });
  }

  D.Inspector = { html: html, none: none, bind: bind };
})();
