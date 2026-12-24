/* The judge screen designer: the Screen tab. A palette of the blocks and groups that are not placed
 * yet, the live preview (RCJJudge.Renderer in design mode) with an editing overlay on its grid, and
 * the inspector of the selected tile. Every page (Start, Scoring, Review and sign) has its own
 * arrangement per device (Tablet landscape, Tablet portrait, Phone); a change touches only the one
 * on show and always leaves it valid: inside the tile area, no overlap, inside the limits of the tile.
 *
 *   D.Grid.mount(el, api) -> { render(), destroy() }    (`api` as designer.js builds it)
 *
 * The overlay is drawn on top of the renderer's `.rj-grid` after each of its draws (`onRender`):
 * one `.jd-ot` per `.rj-tile`, at the same px. Tiles are free: they move and resize by pointer
 * (drag, corner handle; snapped to 8 px, Alt = free, lined up with the edges near them) or keyboard
 * (arrows, Shift + arrows 8 px, Delete); the palette places by drag or Enter. Pointer math is in
 * reference px: the screen distance divided by the frame's scale. Try it opens the page full screen in the real judge renderer (try mode). A change that would overlap is refused and nothing changes. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var L = D.Layouts;
  var esc = D.BlocksUI.esc, PAGES = D.BlocksUI.PAGE, DEVICES = D.BlocksUI.DEVICE, clamp = L.clamp, SNAP = L.SNAP, TOL = 4;
  var BADGE = { counter: "1,2,3", yesno: "Y/N", checkbox: "☐", list: "list", text: "Aa" };

  function mount(el, api) {
    var page = "scoring", device = window.innerWidth < 700 ? "phone" : "land", zoom = "fit", tryer = null;
    var view = null, lastBundle = null, lastDoc = null, lastRev = -1, shown = {};
    var alts = {}, pendingAlt = null; // {slot group id: the group sharing its tile that is on show}
    var lastPicked = null, drag = null, pdrag = null, deferred = false, typed = false, pendingFocus = null, error = "", swallow = false;
    var preview, pal, insp, tools, stageWatch = null;

    // --- reading the draft ------------------------------------------------------------------------

    function info() { return api.data().bundle.tiles; }
    function arr() { return L.arrangement(api.doc(), page, device); }
    function box() { return L.area(info().grid, page, device); }
    // The limits of a tile on the device on show (a phone's clock is measured at a phone's font).
    function limitsOf(ref, w) { return api.limits(ref, w, device); }
    function readonly() { return api.readonly(); }

    function item(ref) {
      var id = ref.slice(2);
      return (ref[0] === "b" ? api.doc().blocks : ref[0] === "g" ? api.doc().groups : []).filter(function (x) { return x.id === id; })[0] || null;
    }

    function nameOf(ref) {
      var f, x;
      if (ref[0] === "f") { f = info().fixed[ref.slice(2)]; return f ? f.name : ref; }
      x = item(ref);
      return (x && x.label && x.label.trim()) || (ref[0] === "g" ? "Untitled group" : "Untitled block");
    }

    function tileName(ref) { return ref[0] === "g" ? nameOf(ref) + " (group)" : nameOf(ref); }

    function grouped(id) { return api.doc().groups.some(function (g) { return g.members.indexOf(id) >= 0; }); }

    function placedHere(ref) { var a = arr(); return !!a && !!L.find(a, ref); }

    // --- groups a flow switches into another group's place -----------------------------------------
    // They have no tile of their own: the slot group's tile draws them (flow_eval.js slotOf). The edit
    // view shows such a tile with one tab per group that can take the place.

    function flowNow() { return { screen: api.doc() }; }
    function may(slot) { return window.RCJJudge.Flow.sharers(flowNow(), slot); }
    function sharing(slot) { return L.sharing(api.doc(), slot); }
    // The group whose tile draws the tile-less group `gid`, or null.
    function hostOf(gid) {
      var placed = window.RCJJudge.Flow.placedGroups(flowNow());
      if (placed.has(gid)) return null;
      return Array.from(placed).filter(function (slot) { return may(slot).indexOf(gid) >= 0; })[0] || null;
    }
    function shownAlt(slot) { return alts[slot] && sharing(slot).indexOf(alts[slot]) >= 0 ? alts[slot] : slot; }
    function shownMap() {
      var out = {};
      Object.keys(alts).forEach(function (slot) { out[slot] = shownAlt(slot); });
      return out;
    }
    // The group tile under `at` whose place the group tile `ref` may share, as a group id.
    function shareAt(ref, at) {
      var a = arr();
      if (ref[0] !== "g" || !at || !a) return null;
      var t = a.filter(function (t) { return t.ref !== ref && t.ref[0] === "g" && at.x >= t.x && at.x < t.x + t.w && at.y >= t.y && at.y < t.y + t.h; })[0];
      // a group the Run flow shows keeps its own tile: without it that step would be ignored
      var own = window.RCJJudge.Flow.showActs(flowNow(), ref.slice(2)).length;
      return t && !own && may(t.ref.slice(2)).indexOf(ref.slice(2)) >= 0 ? t.ref.slice(2) : null;
    }

    function showAlt(slot, gid) {
      alts[slot] = gid;
      lastRev = -1; // the same screen, drawn again with the other group
      error = "";
      api.select({ t: "tile", id: "g:" + slot });
      render();
    }

    // The group `gid` gives up its own tiles (every page and device) and is drawn in `slot`'s.
    function share(gid, slot) {
      if (readonly()) return refuse("This tournament is archived: nothing can be changed.");
      var name = nameOf("g:" + gid), host = nameOf("g:" + slot);
      alts[slot] = gid;
      error = "";
      var had = [], lost = [];
      L.PAGES.forEach(function (p) {
        L.DEVICES.forEach(function (d) { var a = L.arrangement(api.doc(), p, d); if (a && L.find(a, "g:" + slot)) had.push([p, d]); });
      });
      api.commit("Put " + name + " in the place of " + host, function () {
        L.removeRef(api.doc(), "g:" + gid);
        L.fitRef(api.doc(), "g:" + slot, info()); // the tile grows to the larger of the two
      });
      api.select({ t: "tile", id: "g:" + slot });
      had.forEach(function (x) { if (!L.find(L.arrangement(api.doc(), x[0], x[1]), "g:" + slot)) lost.push(PAGES[x[0]] + ", " + DEVICES[x[1]]); });
      api.say(name + " now shares the place of " + host + ": the judge sees it there when the flow switches to it."
        + (lost.length ? " No room for the larger tile on " + lost.join("; ") + ": " + host + " was taken off there." : ""));
    }

    // The page a locked tile ("f:rv_list") is on, from its name's prefix; "" for a block's or group's tile.
    function fixedPage(ref) { return ref[0] === "f" ? { st: "start", sc: "scoring", rv: "review" }[ref.slice(2, 4)] || "" : ""; }

    function selTile() {
      var s = api.sel(), a = arr();
      return s && s.t === "tile" && a ? L.find(a, s.id) : null;
    }

    // --- the skeleton ------------------------------------------------------------------------------

    function seg(label, key, values, current) {
      return '<div class="btn-group" role="group" aria-label="' + label + '">' + Object.keys(values).map(function (k) {
        return '<button type="button" class="btn btn-sm ' + (k === current ? "btn-primary" : "btn-outline-secondary") + '" data-' + key + '="' + k + '" aria-pressed="' + (k === current) + '">' + values[k] + "</button>";
      }).join("") + "</div>";
    }

    function skeleton() {
      // The left column holds the inspector and, under it, the Checks card (docked by D.Cards); the preview card sits right of it.
      el.innerHTML = '<div class="jd-tools" role="toolbar" aria-label="Screen"></div>'
        + '<div class="jd-split"><div class="jd-left" data-jd-cards>'
        + '<aside class="jd-insp panel" aria-label="Inspector"><div class="panel-head"><div class="panel-title">Inspector</div></div><div class="panel-body" id="jd-insp"></div></aside></div>'
        + '<div class="jd-col">'
        + '<div class="jd-pal" id="jd-pal" role="group" aria-label="Blocks and groups to place"></div>'
        + '<div class="jd-pvbox"><div class="jd-preview" id="jd-preview" aria-label="Preview of the judge screen"></div></div></div></div>';
      tools = el.querySelector(".jd-tools");
      pal = el.querySelector("#jd-pal");
      preview = el.querySelector("#jd-preview");
      insp = el.querySelector("#jd-insp");
    }

    function renderTools() {
      var landscape = device === "land", a = arr(), ae = document.activeElement, keep = null;
      if (ae && tools.contains(ae)) keep = Object.keys(ae.dataset).map(function (k) { return "[data-" + k + '="' + CSS.escape(ae.dataset[k]) + '"]'; }).join("");
      tools.innerHTML = '<div class="jd-trow"><span class="form-label jd-lbl">Page</span>' + seg("Page", "page", PAGES, page) + "</div>"
        + '<div class="jd-trow"><span class="form-label jd-lbl">Device</span>' + seg("Device", "device", DEVICES, device)
        + (landscape || readonly() ? "" : '<button type="button" class="btn btn-sm btn-outline-secondary" data-act="copy">Copy from tablet landscape</button>') + "</div>"
        + '<div class="jd-trow"><button type="button" class="btn btn-sm btn-outline-secondary" data-act="try" aria-haspopup="dialog">Try it</button>'
        + seg("Preview size", "zoom", { fit: "Fit", full: "100%" }, zoom) + "</div>"
        + (a ? "" : '<p class="jd-hint jd-stack-note">The ' + PAGES[page] + " page has no arrangement for " + DEVICES[device]
          + ": the judge sees the tablet landscape tiles one under the other. Copy it to arrange this device.</p>");
      var again = keep && tools.querySelector("button" + keep.replace(/\[data-(aria-pressed)[^\]]*\]/g, ""));
      if (again) again.focus({ preventScroll: true });
    }

    // A fixed tile that may be removed (a Start photo).
    function optional(ref) { var f = ref[0] === "f" && info().fixed[ref.slice(2)]; return !!(f && f.optional); }
    function fixedLocked(ref) { return ref[0] === "f" && !optional(ref); }

    // The removable fixed tiles of the page on show (Start: the photos; Review: the map): the way to put a removed one back.
    function fixedChips() {
      var list = Object.keys(info().fixed).filter(function (id) { return info().fixed[id].optional && info().fixed[id].page === page; });
      if (!list.length) return "";
      return '<span class="form-label jd-pal-t">' + (page === "start" ? "Photos" : "Map") + "</span>" + list.map(function (id) {
        var ref = "f:" + id, here = placedHere(ref);
        return '<button type="button" class="btn btn-sm btn-outline-secondary jd-pchip' + (here ? " is-placed" : "") + '" data-pal="' + ref + '" aria-label="' + esc(nameOf(ref)) + (here ? ", on this arrangement already" : ", place it") + '">' + esc(nameOf(ref)) + "</button>";
      }).join("");
    }

    function chip(ref) {
      var g = ref[0] === "g", x = item(ref), host = g ? hostOf(ref.slice(2)) : null, here = placedHere(ref) || !!host, warn = !g && D.BlocksUI.unlinked(x, api.library());
      var from = x.origin === "stage" ? "Added in this stage" : "From template";
      return '<button type="button" class="btn btn-sm ' + (g ? "btn-outline-primary" : "btn-outline-secondary") + ' jd-pchip' + (g ? " grp" : "") + (here ? " is-placed" : "") + '" data-pal="' + esc(ref) + '" aria-label="' + esc(nameOf(ref)) + (g ? ", group" : "")
        + (host ? ", shares the place of " + esc(nameOf("g:" + host)) : here ? ", on this arrangement already" : ", place it") + '" title="' + (host ? "Shares the place of " + esc(nameOf("g:" + host)) : here ? "On this arrangement already" : "Drag onto the grid, or press Enter to place it") + " · " + from + '">'
        + '<span class="pill mute">' + (g ? "group" : BADGE[x.kind]) + "</span>" + esc(nameOf(ref))
        + (warn ? ' <span class="pill warn">Not linked</span>' : "") + (api.library() ? "" : '<span class="jd-src">' + (x.origin === "stage" ? "Added in this stage" : "From template") + "</span>") + "</button>";
    }

    function renderPalette() {
      var doc = api.doc(), blocks = doc.blocks.filter(function (b) { return !grouped(b.id); });
      var ae = document.activeElement, keep = ae && ae.dataset && ae.dataset.pal && pal.contains(ae) ? ae.dataset.pal : null;
      pal.innerHTML = '<span class="form-label jd-pal-t">Blocks</span>' + (blocks.map(function (b) { return chip("b:" + b.id); }).join("") || '<span class="jd-hint">' + (doc.blocks.length ? "All blocks are in groups: they are placed with their group." : "None yet: make one in the Blocks tab.") + "</span>")
        + fixedChips() + '<span class="form-label jd-pal-t">Groups</span>' + (doc.groups.map(function (g) { return chip("g:" + g.id); }).join("") || '<span class="jd-hint">None yet.</span>');
      if (keep) { var n = pal.querySelector('[data-pal="' + CSS.escape(keep) + '"]'); if (n) n.focus({ preventScroll: true }); }
    }

    function renderInspector() {
      var t = selTile(), s = api.sel(), body;
      if (!t) { insp.innerHTML = D.Inspector.none(); return; }
      var ref = s.id, kind = ref[0], fixedInfo = kind === "f" ? info().fixed[ref.slice(2)] : null;
      var on = kind === "g" ? "g:" + shownAlt(ref.slice(2)) : ref; // the group of a shared tile that is on show
      body = D.Inspector.html({
        name: nameOf(on), shares: on === ref ? "" : nameOf(ref), why: fixedInfo ? fixedInfo.why : "", locked: fixedLocked(ref), optional: optional(ref), kind: kind, item: kind === "f" ? null : item(on),
        template: el.closest("[data-jd]").dataset.template, tile: t, lim: limitsOf(ref, t.w), area: box(),
        pageName: PAGES[page], deviceName: DEVICES[device], error: error,
        library: api.library(),
        clock: !api.library() && /^f:(st|sc)_clock$/.test(ref) ? { inputs: api.data().time_inputs || [], current: ((api.doc().clock || {}).link || {}).input || "" } : null,
      });
      var next = document.createElement("fieldset");
      next.className = "jd-fields";
      next.disabled = readonly();
      next.dataset.ref = ref;
      next.innerHTML = body;
      // the same tile's number fields stay the same elements: the focus stays in them, or moves on to the next one
      var was = insp.querySelector("fieldset"), nums = was && was.dataset.ref === ref && was.querySelector(".jd-nums");
      if (!nums) { insp.replaceChildren(next); return; }
      var parts = Array.from(next.childNodes), fresh = next.querySelector(".jd-nums"), i = parts.indexOf(fresh);
      fresh.querySelectorAll("input").forEach(function (n) {
        var field = nums.querySelector('[data-f="' + n.dataset.f + '"]');
        field.min = n.min;
        field.max = n.max;
        field.value = n.getAttribute("value");
      });
      while (nums.previousSibling) nums.previousSibling.remove();
      while (nums.nextSibling) nums.nextSibling.remove();
      nums.before.apply(nums, parts.slice(0, i));
      nums.after.apply(nums, parts.slice(i + 1));
    }

    // Try it's Map pick list: the toolbar's (the house pick list, one choice), drawn here by script as the overlay is.
    function mapPick() {
      var maps = api.data().maps || [], box = document.createElement("div");
      box.className = "jd-try-map";
      if (!maps.length) { box.innerHTML = '<span class="pill mute">Map: template sample</span>'; return box; }
      box.innerHTML = '<div class="pl-pop" data-pl-popover data-pl-filter data-pl-no-submit data-label="Map" data-empty="">'
        + '<button type="button" class="btn btn-sm pl-pop-btn" aria-haspopup="dialog" aria-expanded="false" data-pl-pop-btn hidden></button>'
        + '<div class="pl-pop-panel" data-pl-pop-panel><div class="picklist" data-picklist data-group="all" data-noun="maps" role="radiogroup" aria-label="Map" style="--pl-rows:8"><div class="pl-scroll" data-pl-scroll>'
        + maps.map(function (m) {
          var id = "jd-try-map_" + m.id;
          return '<div class="form-check pl-row" data-pl-row><input class="form-check-input" type="radio" name="jd-try-map" id="' + id + '" value="' + m.id + '"'
            + (String(m.id) === String(api.map()) ? " checked" : "") + '><label class="form-check-label" for="' + id + '">' + esc(m.name) + "</label></div>";
        }).join("") + "</div></div></div></div>";
      return box;
    }

    // The window Try it shows the page in: the size of the device being designed, or a common tablet or phone (D144).
    // The choice stays in this browser. A tablet is listed held sideways; Rotate turns any size.
    var TRY_KEY = "rcj:judge-designer:try-size";
    var TRY_SIZES = [
      ["design", "The device being designed", null],
      ["1080x810", 'iPad 10.2"', [1080, 810]],
      ["1180x820", "iPad Air", [1180, 820]],
      ["1194x834", 'iPad Pro 11"', [1194, 834]],
      ["1280x800", "Galaxy Tab A", [1280, 800]],
      ["1024x768", "1024 by 768", [1024, 768]],
      ["390x844", "Phone", [390, 844]]
    ];

    function loadTryChoice() {
      var saved = null;
      try { saved = JSON.parse(localStorage.getItem(TRY_KEY)); } catch (e) { /* no stored choice */ }
      var known = saved && TRY_SIZES.some(function (s) { return s[0] === saved.id; });
      return { id: known ? saved.id : "design", turned: !!(saved && saved.turned) };
    }

    function saveTryChoice(choice) {
      try { localStorage.setItem(TRY_KEY, JSON.stringify(choice)); } catch (e) { /* the choice just is not remembered */ }
    }

    // { w, h } of a choice; null is the designed size of the device (the renderer knows it), turned it is swapped.
    function trySize(choice) {
      var row = TRY_SIZES.filter(function (s) { return s[0] === choice.id; })[0], wh = row && row[2];
      if (!wh) return choice.turned ? designedSize(true) : null;
      return choice.turned ? { w: wh[1], h: wh[0] } : { w: wh[0], h: wh[1] };
    }

    function designedSize(turned) {
      var v = window.RCJJudge.Renderer.designedSize(api.data().bundle, page, device);
      return turned ? { w: v.h, h: v.w } : v;
    }

    function sizePick(choice) {
      var box = document.createElement("div");
      box.className = "jd-try-size";
      box.innerHTML = '<div class="pl-pop" data-pl-popover data-pl-no-submit data-label="Size" data-empty="">'
        + '<button type="button" class="btn btn-sm pl-pop-btn" aria-haspopup="dialog" aria-expanded="false" data-pl-pop-btn hidden></button>'
        + '<div class="pl-pop-panel" data-pl-pop-panel><div class="picklist" data-picklist data-group="all" data-noun="sizes" role="radiogroup" aria-label="Size" style="--pl-rows:7"><div class="pl-scroll" data-pl-scroll>'
        + TRY_SIZES.map(function (s) {
          var id = "jd-try-size_" + s[0];
          return '<div class="form-check pl-row" data-pl-row><input class="form-check-input" type="radio" name="jd-try-size" id="' + id + '" value="' + s[0] + '"'
            + (s[0] === choice.id ? " checked" : "") + '><label class="form-check-label" for="' + id + '">' + esc(s[1] + (s[2] ? " · " + s[2][0] + " × " + s[2][1] : "")) + "</label></div>";
        }).join("") + "</div></div></div></div>";
      return box;
    }

    // --- the preview -------------------------------------------------------------------------------

    function visibleHeight() {
      var box = preview.getBoundingClientRect();
      return Math.max(Math.round(window.innerHeight * 0.4), window.innerHeight - (box.top + window.scrollY) - 12); // never a thumbnail, whatever the header above holds (the page scrolls)
    }

    // The preview card is the renderer's `.rj-stage`: hugCard() sizes it to the device frame it shows (the
    // frame scaled by the renderer's `--z`) plus its padding, so there is no empty area around the frame.
    function hugCard() {
      var stage = preview.querySelector(".rj-stage"), dev = stage && stage.querySelector(".rj-dev");
      if (!dev) return;
      var z = parseFloat(dev.style.getPropertyValue("--z")) || 1, edge = 2 * parseFloat(getComputedStyle(stage).paddingLeft);
      // a scrollbar the card shows (a phone that scrolls, a 100% frame wider than the room) takes room of the card's own, not of the frame's
      var w = Math.ceil(dev.offsetWidth * z) + edge + stage.offsetWidth - stage.clientWidth, h = Math.ceil(dev.offsetHeight * z) + edge + stage.offsetHeight - stage.clientHeight;
      if (stage.style.getPropertyValue("--jd-w") !== w + "px") stage.style.setProperty("--jd-w", w + "px");
      if (stage.style.getPropertyValue("--jd-h") !== h + "px") stage.style.setProperty("--jd-h", h + "px");
    }

    function scroller() { return preview.querySelector(".rj-stage"); }

    // Fit shows a tablet whole (width and height); a phone is tall and narrow, so it fits by width only
    // and the card scrolls, no taller than what the window shows.
    function sizePreview() {
      var phone = device === "phone" && zoom === "fit";
      if (phone) preview.style.setProperty("--jd-max", visibleHeight() + "px");
      else preview.style.removeProperty("--jd-max");
      preview.classList.toggle("jd-scrolls", phone);
    }

    function bundleNow() { return Object.assign({}, api.data().bundle, { screen: api.doc(), page: page }); }

    function syncView() {
      var b = api.data().bundle, top = scroller() ? scroller().scrollTop : 0;
      sizePreview();
      if (!view) {
        // fit() keeps 28 px of air above and below the frame; the card has 8 px (its padding), so it may ask for 20 more
        view = window.RCJJudge.Renderer.create(preview, { bundle: bundleNow(), mode: "design", device: device, library: api.library(), shown: shownMap, fitHeight: function () { return device === "phone" ? null : visibleHeight() + 20; }, onRender: decorate });
        // a refit (the window or the box changed) changes the frame's style: the card follows
        stageWatch = new MutationObserver(hugCard);
        stageWatch.observe(preview, { attributes: true, attributeFilter: ["style"], subtree: true });
        view.setZoom(zoom);
        shown = { page: page, device: device };
        lastBundle = b; lastDoc = api.doc(); lastRev = api.rev();
        return;
      }
      if (shown.page !== page || shown.device !== device) top = 0; // another page or device starts at the top
      redraw(b);
      // A redraw replaces the frame: the box would jump to the top. Put it back, and keep the tile the
      // keyboard just moved in view.
      if (scroller() && scroller().scrollTop !== top) scroller().scrollTop = top;
      keepInView();
    }

    function keepInView() {
      var ae = document.activeElement, box = scroller(), r; // after holdFocus: the tile has it again
      if (!box || box.scrollHeight <= box.clientHeight || !ae || !ae.classList || !ae.classList.contains("jd-ot") || !preview.contains(ae)) return;
      box = box.getBoundingClientRect();
      r = ae.getBoundingClientRect();
      if (r.bottom < box.top + 24 || r.top > box.bottom - 24) ae.scrollIntoView({ block: "nearest" });
    }

    // A redraw replaces the overlay: the tile (or group tab) the keyboard is on gets the focus again.
    function holdFocus() {
      var ae = document.activeElement, ot = preview.contains(ae) && ae.closest(".jd-ot");
      if (!ot || pendingFocus || pendingAlt) return;
      if (ae.dataset.alt) pendingAlt = ae.dataset.alt;
      else pendingFocus = ot.dataset.ref;
    }

    function redraw(b) {
      if (shown.page !== page || shown.device !== device || b !== lastBundle || api.doc() !== lastDoc || api.rev() !== lastRev) holdFocus();
      if (shown.page !== page) { view.setPage(page); shown.page = page; }
      if (shown.device !== device) { view.setDevice(device); shown.device = device; }
      if (b !== lastBundle) { lastBundle = b; lastDoc = api.doc(); lastRev = api.rev(); view.setBundle(bundleNow()); }
      else if (api.doc() !== lastDoc || api.rev() !== lastRev) { lastDoc = api.doc(); lastRev = api.rev(); view.setScreen(api.doc()); }
      else view.refit();
    }

    // The editing overlay: the cells (their rectangles are the only geometry read) and one handle
    // layer per tile, over the renderer's own grid.
    function decorate() {
      var grid = preview.querySelector(".rj-grid"), a = arr();
      hugCard();
      if (!grid) return;
      var old = grid.querySelector(":scope > .jd-ov");
      if (old) old.remove();
      if (grid.dataset.stacked || !a) return;
      var ov = document.createElement("div");
      ov.className = "jd-ov";
      ov.innerHTML = '<div class="jd-guides"></div><div class="jd-ots">' + a.map(otHtml).join("") + "</div>";
      grid.appendChild(ov);
      markSelection();
      if (pendingAlt) {
        var tab = ov.querySelector('[data-alt="' + CSS.escape(pendingAlt) + '"]');
        if (tab) tab.focus({ preventScroll: true });
        pendingAlt = pendingFocus = null;
      }
      if (pendingFocus) {
        var n = ov.querySelector('.jd-ot[data-ref="' + CSS.escape(pendingFocus) + '"]');
        if (n) n.focus({ preventScroll: true });
        pendingFocus = null;
      }
    }

    function place(t) { return "left:" + t.x + "px;top:" + t.y + "px;width:" + t.w + "px;height:" + t.h + "px"; }

    function otHtml(t) {
      var lock = fixedLocked(t.ref), name = tileName(t.ref), b = t.ref[0] === "b" ? item(t.ref) : null, warn = b && D.BlocksUI.unlinked(b, api.library());
      return '<div class="jd-ot' + (lock ? " lock" : "") + (warn ? " warn" : "") + '" data-ref="' + esc(t.ref) + '" style="' + place(t) + '" tabindex="0" role="group" aria-label="'
        + esc(name) + (lock ? ", locked" : "") + ", " + t.x + " px from the left, " + t.y + " px from the top, " + t.w + " by " + t.h + ' px. Arrows move, Shift and arrows resize.">'
        + '<span class="jd-ttag">' + (lock ? "🔒 " : "") + esc(name) + (warn ? " · Not linked" : "") + "</span>"
        + (lock ? "" : '<button type="button" class="jd-rm" data-rm aria-label="Remove ' + esc(name) + ' from this screen">✕</button>')
        + altsHtml(t.ref) + '<i class="jd-rh" data-rh></i></div>';
    }

    function altsHtml(ref) {
      var slot = ref.slice(2), others = ref[0] === "g" ? sharing(slot) : [], on;
      if (!others.length) return "";
      on = shownAlt(slot);
      return '<div class="jd-alts" role="group" aria-label="Groups that share this place">' + [slot].concat(others).map(function (id) {
        return '<button type="button" data-alt="' + esc(id) + '" aria-pressed="' + (id === on) + '">' + esc(nameOf("g:" + id)) + "</button>";
      }).join("") + "</div>";
    }

    function markSelection() {
      var s = api.sel();
      preview.querySelectorAll(".jd-ot").forEach(function (n) { n.classList.toggle("is-selected", !!s && s.t === "tile" && s.id === n.dataset.ref); });
    }

    // The frame's scale on screen (the renderer scales it) and where its tile area starts: read off the grid box.
    function geometry() {
      var grid = preview.querySelector(".rj-grid");
      if (!grid || !grid.offsetWidth) return null;
      var r = grid.getBoundingClientRect();
      return { left: r.left, top: r.top, scale: r.width / grid.offsetWidth };
    }

    // The pointer in reference px inside the tile area; null when it is outside.
    function pointAt(g, x, y) {
      var b = box(), px = (x - g.left) / g.scale, py = (y - g.top) / g.scale;
      return g && px >= 0 && py >= 0 && px <= b.w && py <= b.h ? { x: px, y: py } : null;
    }

    // The alignment guides: one line per edge a dragged tile lines up with.
    function guides(list) {
      var n = preview.querySelector(".jd-guides");
      if (!n) return;
      n.innerHTML = list ? (list.x || []).map(function (v) { return '<i class="jd-gx" style="left:' + v + 'px"></i>'; }).concat((list.y || []).map(function (v) { return '<i class="jd-gy" style="top:' + v + 'px"></i>'; })).join("") : "";
    }

    function lines(on) {
      var ov = preview.querySelector(".jd-ov");
      if (ov) ov.classList.toggle("gl", on);
    }

    // --- changes -----------------------------------------------------------------------------------

    function refuse(text) { error = text; api.say(text); renderInspector(); }

    function limitText(ref, lim) {
      return tileName(ref) + " can be " + lim.min[0] + " to " + lim.max[0] + " px wide and " + lim.min[1] + " to " + lim.max[1] + " px tall.";
    }

    // The tile's element in the preview (what the renderer drew), to re-flow its blocks while its size changes.
    function tileEl(ref) { return preview.querySelector('.rj-grid > .rj-tile[data-ref="' + CSS.escape(ref) + '"]'); }

    // Draw tile `ref` at rectangle `c` now (a group's blocks re-flow at once), before the change is committed.
    function live(ref, c) {
      var n = tileEl(ref);
      if (n) { n.style.left = c.x + "px"; n.style.top = c.y + "px"; n.style.width = c.w + "px"; n.style.height = c.h + "px"; n.style.setProperty("--th", c.h + "px"); }
    }

    // Try a new rectangle for the tile `ref`; true when it was applied.
    function setRect(ref, c, label) {
      var a = arr(), t = a && L.find(a, ref), lim = limitsOf(ref, c.w);
      if (!t || readonly()) { if (readonly()) refuse("This tournament is archived: nothing can be changed."); return false; }
      // a tile only moved may stay as small as it is stored (a content that grew since: the least is for resizing)
      var sized = c.w !== t.w || c.h !== t.h;
      if (sized && (c.w < lim.min[0] || c.w > lim.max[0] || c.h < lim.min[1] || c.h > lim.max[1])) { refuse(limitText(ref, lim)); return false; }
      if (c.x < 0 || c.y < 0 || c.x + c.w > box().w || c.y + c.h > box().h) { refuse("That is outside the tile area."); return false; }
      if (L.blocked(a, c, box(), ref)) { refuse("Another tile is in the way. Nothing changed."); return false; }
      error = "";
      pendingFocus = preview.contains(document.activeElement) ? ref : null; // an inspector field keeps its focus
      live(ref, c);
      return api.commit(label + " " + nameOf(ref), function () { var arr2 = arr(), t2 = L.find(arr2, ref); t2.x = c.x; t2.y = c.y; t2.w = c.w; t2.h = c.h; });
    }

    function nudge(ref, dx, dy, resize) {
      var t = L.find(arr(), ref), c = { x: t.x, y: t.y, w: t.w, h: t.h };
      // narrowing a tile whose content is measured (a group, the clock, Stretches) raises its height as needed
      if (resize) { c.w += dx * SNAP; c.h = Math.max(c.h + dy * SNAP, "gf".indexOf(ref[0]) >= 0 && dx ? limitsOf(ref, c.w).min[1] : 0); } else { c.x += dx * SNAP; c.y += dy * SNAP; }
      if (setRect(ref, c, resize ? "Resize" : "Move")) api.say(tileName(ref) + ", " + c.x + " px from the left, " + c.y + " px from the top, " + c.w + " by " + c.h + " px.");
    }

    function removeTile(ref) {
      if (readonly()) return refuse("This tournament is archived: nothing can be changed.");
      if (fixedLocked(ref)) return refuse("This tile is locked. It can be moved and resized, not removed.");
      var name = tileName(ref), plain = nameOf(ref);
      error = "";
      api.commit("Remove " + plain, function () {
        if (ref[0] === "f") return L.removeRef(api.doc(), ref); // an optional tile leaves every device (no judge is asked about a removed photo)
        var a = arr();
        a.splice(a.indexOf(L.find(a, ref)), 1);
      });
      api.select(null);
      api.say(name + (ref[0] === "f" ? " is no longer on this screen, on any device." : " is no longer on this screen. " + (ref[0] === "g" ? "Its blocks are still in the group." : "It is still a block.")));
    }

    // A new tile of `ref` on the arrangement on show: at `at` ({x, y} in px) or in the first free spot.
    function placeRef(ref, at) {
      var a = arr(), lim = limitsOf(ref), c;
      if (readonly()) return refuse("This tournament is archived: nothing can be changed.");
      if (!a) return refuse("This device has no arrangement yet. Copy from tablet landscape first.");
      var slot = shareAt(ref, at), host = ref[0] === "g" ? hostOf(ref.slice(2)) : null;
      if (host) {
        if (!L.find(a, "g:" + host)) return refuse(nameOf(ref) + " shares the place of " + nameOf("g:" + host) + ": place that group on this arrangement.");
        if (at && slot !== host) return refuse(nameOf(ref) + " takes the place of " + nameOf("g:" + host) + " when the flow switches to it: it needs no tile of its own.");
        showAlt(host, ref.slice(2));
        return api.say(nameOf(ref) + " shares the place of " + nameOf("g:" + host) + ".");
      }
      if (slot) return share(ref.slice(2), slot);
      if (L.find(a, ref)) return refuse(nameOf(ref) + " is on this arrangement already. Remove its tile to place it again.");
      c = at ? dropRect(a, lim, at) : L.spot(a, lim, box());
      if (!c || c.bad) return refuse(at ? "That spot is taken. Drop it on free space." : "There is no free room on this page. Remove or shrink a tile first.");
      error = "";
      var full = [];
      api.commit("Place " + nameOf(ref), function () {
        arr().push({ ref: ref, x: c.x, y: c.y, w: c.w, h: c.h });
        if (ref[0] !== "f") return;
        // an optional tile comes back on the other devices too, where there is room (`full`: where there is none)
        L.DEVICES.forEach(function (d) {
          var other = L.arrangement(api.doc(), page, d), l, spot;
          if (!other || L.find(other, ref)) return;
          l = limitsOf(ref);
          spot = L.spot(other, l, L.area(info().grid, page, d));
          if (spot) other.push({ ref: ref, x: spot.x, y: spot.y, w: spot.w, h: spot.h });
          else full.push(DEVICES[d]);
        });
      });
      pendingFocus = ref;
      api.select({ t: "tile", id: ref });
      api.say(tileName(ref) + " placed on " + PAGES[page] + ", " + DEVICES[device] + "."
        + (full.length ? " No free room on " + full.join(", ") + ": judges there are not asked about it." : ""));
    }

    // Where a dropped palette chip goes: its default size at the point (snapped to 8 px), else its smallest.
    function dropRect(a, lim, at) {
      var b = box(), x = L.snap(at.x), y = L.snap(at.y), c = { x: clamp(x, 0, b.w - lim.def[0]), y: clamp(y, 0, b.h - lim.def[1]), w: lim.def[0], h: lim.def[1] };
      if (!L.blocked(a, c, b)) return c;
      c = { x: clamp(x, 0, b.w - lim.least[0]), y: clamp(y, 0, b.h - lim.least[1]), w: lim.least[0], h: lim.least[1] };
      if (!L.blocked(a, c, b)) return c;
      c.bad = true;
      return c;
    }

    function copyFromLand() {
      var land = L.arrangement(api.doc(), page, "land");
      if (readonly() || device === "land" || !land) return;
      var result = L.reflow(land, box(), limitsOf, device === "phone");
      api.commit("Copy " + PAGES[page] + " from tablet landscape to " + DEVICES[device].toLowerCase(), function () { api.doc().layouts[page][device] = result.tiles; });
      error = "";
      api.say("Copied the tablet landscape arrangement into " + DEVICES[device] + "." + (result.left.length ? " No room for " + result.left.map(nameOf).join(", ") + "." : ""));
    }

    // --- pointer: tiles ----------------------------------------------------------------------------

    function onPointerDown(e) {
      var ot = e.target.closest && e.target.closest(".jd-ot");
      if (!ot || e.target.closest("[data-rm], [data-alt]") || e.button > 0) return;
      var ref = ot.dataset.ref, onHandle = !!e.target.closest("[data-rh]");
      // a value typed in the inspector belongs to the tile it was typed for: apply it before another is selected
      if (insp.contains(document.activeElement)) {
        document.activeElement.blur();
        ot = preview.querySelector('.jd-ot[data-ref="' + CSS.escape(ref) + '"]'); // the change drew the preview again
        if (!ot) return;
      }
      var t = L.find(arr(), ref), g = geometry();
      if (!t || !g || readonly()) { api.select({ t: "tile", id: ref }); return; }
      api.select({ t: "tile", id: ref });
      drag = { ref: ref, rh: onHandle, sx: e.clientX, sy: e.clientY, o: { x: t.x, y: t.y, w: t.w, h: t.h }, g: g, edges: L.edges(arr(), [ref], box()), moved: false, el: ot, cand: null, bad: false, id: e.pointerId };
      ot.setPointerCapture(e.pointerId);
      ot.focus({ preventScroll: true });
      e.preventDefault();
    }

    function onPointerMove(e) {
      if (!drag || e.pointerId !== drag.id) return;
      if (!drag.moved && Math.hypot(e.clientX - drag.sx, e.clientY - drag.sy) < 4) return;
      drag.moved = true;
      lines(true);
      var o = drag.o, lim = limitsOf(drag.ref, o.w), b = box(), free = e.altKey, c, mx, my;
      var dx = Math.round((e.clientX - drag.sx) / drag.g.scale), dy = Math.round((e.clientY - drag.sy) / drag.g.scale), at = free ? Math.round : L.snap;
      if (drag.rh) {
        c = { x: o.x, y: o.y, w: o.w + dx, h: o.h + dy };
        mx = free ? { a: o.x, len: c.w } : L.magnet(o.x, c.w, drag.edges.x, true, TOL);
        my = free ? { a: o.y, len: c.h } : L.magnet(o.y, c.h, drag.edges.y, true, TOL);
        c.w = clamp(mx.guide != null ? mx.len : at(c.w), lim.min[0], Math.min(lim.max[0], b.w - o.x));
        lim = limitsOf(drag.ref, c.w); // a group's least height goes with its width
        c.h = clamp(my.guide != null ? my.len : at(c.h), lim.min[1], Math.min(lim.max[1], b.h - o.y));
      } else {
        c = { x: o.x + dx, y: o.y + dy, w: o.w, h: o.h };
        mx = free ? { a: c.x, guide: null } : L.magnet(c.x, c.w, drag.edges.x, false, TOL);
        my = free ? { a: c.y, guide: null } : L.magnet(c.y, c.h, drag.edges.y, false, TOL);
        c.x = clamp(mx.guide != null ? mx.a : at(c.x), 0, b.w - o.w);
        c.y = clamp(my.guide != null ? my.a : at(c.y), 0, b.h - o.h);
      }
      guides({ x: mx.guide != null ? [mx.guide] : [], y: my.guide != null ? [my.guide] : [] });
      drag.cand = c;
      drag.onto = drag.rh ? null : shareAt(drag.ref, pointAt(drag.g, e.clientX, e.clientY));
      drag.bad = !drag.onto && L.blocked(arr(), c, b, drag.ref);
      drag.el.style.cssText = place(c);
      live(drag.ref, c);
      drag.el.classList.add("drag");
      drag.el.classList.toggle("bad", drag.bad);
    }

    function onPointerEnd(e) {
      if (!drag || e.pointerId !== drag.id) return;
      var d = drag, o = d.o;
      drag = null;
      lines(false);
      guides(null);
      d.el.classList.remove("drag", "bad");
      if (d.onto && e.type === "pointerup") {
        share(d.ref.slice(2), d.onto);
      } else if (d.moved && d.cand && !d.bad && (d.cand.x !== o.x || d.cand.y !== o.y || d.cand.w !== o.w || d.cand.h !== o.h) && e.type === "pointerup") {
        setRect(d.ref, d.cand, d.rh ? "Resize" : "Move");
      } else {
        d.el.style.cssText = place(o);
        live(d.ref, o);
        if (d.moved && d.bad) refuse("That spot is taken. The tile went back. Nothing changed.");
      }
      if (deferred) { deferred = false; render(); }
    }

    // --- pointer: the palette ----------------------------------------------------------------------

    function onPalDown(e) {
      var c = e.target.closest("[data-pal]");
      if (!c || e.button > 0) return;
      pdrag = { ref: c.dataset.pal, sx: e.clientX, sy: e.clientY, moved: false, chip: c, at: null, id: e.pointerId };
      document.addEventListener("pointermove", onPalMove);
      document.addEventListener("pointerup", onPalUp);
      document.addEventListener("pointercancel", onPalUp);
    }

    function ghostTile(c) {
      var ots = preview.querySelector(".jd-ots"), gg = ots && ots.querySelector(".jd-ghost");
      if (!c) { if (gg) gg.remove(); return; }
      if (!gg) { gg = document.createElement("div"); gg.className = "jd-ghost"; ots.appendChild(gg); }
      gg.style.cssText = place(c);
      gg.classList.toggle("bad", !!c.bad);
    }

    function onPalMove(e) {
      if (!pdrag || e.pointerId !== pdrag.id) return;
      if (!pdrag.moved && Math.hypot(e.clientX - pdrag.sx, e.clientY - pdrag.sy) < 5) return;
      if (!pdrag.moved) {
        pdrag.moved = true;
        pdrag.ghost = document.createElement("div");
        pdrag.ghost.className = "btn btn-sm btn-outline-secondary jd-pghost";
        pdrag.ghost.textContent = nameOf(pdrag.ref);
        document.body.appendChild(pdrag.ghost);
        pdrag.chip.classList.add("drag");
      }
      pdrag.ghost.style.left = e.clientX + 10 + "px";
      pdrag.ghost.style.top = e.clientY + 6 + "px";
      lines(true);
      var g = geometry(), at = g && pointAt(g, e.clientX, e.clientY), a = arr();
      pdrag.at = at;
      pdrag.rect = at && a ? dropRect(a, limitsOf(pdrag.ref), at) : null;
      var onto = shareAt(pdrag.ref, at), host = pdrag.ref[0] === "g" ? hostOf(pdrag.ref.slice(2)) : null;
      if (onto) pdrag.rect = L.find(a, "g:" + onto);
      else if (at && a && (host || L.find(a, pdrag.ref))) pdrag.rect = Object.assign({}, pdrag.rect, { bad: true });
      ghostTile(pdrag.rect);
    }

    function onPalUp(e) {
      if (!pdrag || e.pointerId !== pdrag.id) return;
      var d = pdrag;
      pdrag = null;
      document.removeEventListener("pointermove", onPalMove);
      document.removeEventListener("pointerup", onPalUp);
      document.removeEventListener("pointercancel", onPalUp);
      if (d.ghost) d.ghost.remove();
      d.chip.classList.remove("drag");
      ghostTile(null);
      lines(false);
      if (!d.moved) return; // a click: the click handler places it in the first free spot
      swallow = true;
      setTimeout(function () { swallow = false; }, 0);
      if (d.at && e.type === "pointerup") placeRef(d.ref, d.at);
    }

    // --- keyboard and clicks -----------------------------------------------------------------------

    function onKeyDown(e) {
      var ot = e.target.closest && e.target.closest(".jd-ot");
      if (!ot || e.target.closest("[data-rm], [data-alt]")) return;
      var ref = ot.dataset.ref, k = e.key;
      var dx = k === "ArrowRight" ? 1 : k === "ArrowLeft" ? -1 : 0, dy = k === "ArrowDown" ? 1 : k === "ArrowUp" ? -1 : 0;
      if (dx || dy) { e.preventDefault(); lines(true); nudge(ref, dx, dy, e.shiftKey); setTimeout(function () { lines(false); }, 1100); }
      else if (k === "Delete" || k === "Backspace") { e.preventDefault(); removeTile(ref); }
    }

    function onClick(e) {
      var rm = e.target.closest("[data-rm]");
      if (rm) return removeTile(rm.closest(".jd-ot").dataset.ref);
      var alt = e.target.closest("[data-alt]");
      if (!alt) return;
      pendingAlt = alt.dataset.alt;
      showAlt(alt.closest(".jd-ot").dataset.ref.slice(2), alt.dataset.alt);
    }

    function onFocusIn(e) {
      var ot = e.target.closest && e.target.closest(".jd-ot"), s = api.sel();
      // a group tab selects on its click: selecting on the focus would redraw it away under the pointer
      if (ot && !e.target.closest("[data-alt]") && !(s && s.t === "tile" && s.id === ot.dataset.ref)) api.select({ t: "tile", id: ot.dataset.ref });
    }

    function onToolsClick(e) {
      var b = e.target.closest("button");
      if (!b) return;
      if (b.dataset.page) page = b.dataset.page;
      else if (b.dataset.device) device = b.dataset.device;
      else if (b.dataset.zoom) { zoom = b.dataset.zoom; view.setZoom(zoom); }
      else if (b.dataset.act === "copy") return copyFromLand();
      else if (b.dataset.act === "try") return openTry(b);
      else return;
      error = "";
      render();
    }

    function onPalClick(e) {
      var c = e.target.closest("[data-pal]");
      if (!c || swallow) return;
      placeRef(c.dataset.pal, null);
    }

    // --- Try it: the selected page full screen, as the judge sees it ------------------------------

    function openTry(opener) {
      if (tryer) return;
      var bundle = bundleNow(), ov = document.createElement("div"), host = document.createElement("div"), close = document.createElement("button");
      var held = [], inner, choice = loadTryChoice();
      ov.className = "jd-try";
      ov.setAttribute("role", "dialog");
      ov.setAttribute("aria-modal", "true");
      ov.setAttribute("aria-label", "Try " + PAGES[page] + " on " + DEVICES[device]);
      close.type = "button";
      close.className = "btn jd-try-close";
      close.textContent = "Close";
      host.className = "jd-try-host";
      var bar = document.createElement("div"), turn = document.createElement("button"), sizes = sizePick(choice);
      ov.appendChild(host);
      ov.appendChild(close);
      bar.className = "jd-try-bar";
      ov.appendChild(bar);
      if (!api.library() && !readonly()) { // an archived tournament draws no other map
        var pick = mapPick();
        bar.appendChild(pick);
        var list = pick.querySelector("[data-picklist]");
        if (list) {
          window.RCJPickList.init(pick);
          list.addEventListener("picklist:change", function () { api.setMap(list.picklist.values()[0]).then(function () { inner.setBundle(bundleNow()); }); });
        }
      }
      bar.appendChild(sizes);
      window.RCJPickList.init(sizes);
      sizes.querySelector("[data-picklist]").addEventListener("picklist:change", function (e) {
        choice.id = e.currentTarget.picklist.values()[0] || "design";
        saveTryChoice(choice);
        inner.setSize(trySize(choice));
      });
      turn.type = "button";
      turn.className = "btn btn-sm jd-try-turn";
      turn.textContent = "Rotate";
      turn.setAttribute("aria-pressed", String(choice.turned));
      turn.addEventListener("click", function () {
        choice.turned = !choice.turned;
        turn.setAttribute("aria-pressed", String(choice.turned));
        saveTryChoice(choice);
        inner.setSize(trySize(choice));
      });
      bar.appendChild(turn);
      Array.prototype.forEach.call(document.body.children, function (n) {
        if (n.tagName !== "SCRIPT" && !n.inert) { n.inert = true; held.push(n); }
      });
      document.body.appendChild(ov);
      // the frame is laid out at the size picked and scaled down to fit the width and the height of the overlay: nothing in it scrolls
      inner = window.RCJJudge.Renderer.create(host, { bundle: bundle, mode: "try", device: device, size: trySize(choice), library: api.library(), fitHeight: function () { return window.innerHeight - 64; } });
      function shut() {
        document.removeEventListener("keydown", onTryKey, true);
        window.removeEventListener("resize", refit);
        inner.destroy();
        ov.remove();
        held.forEach(function (n) { n.inert = false; });
        tryer = null;
        if (document.contains(opener)) opener.focus();
        else { var again = tools.querySelector('[data-act="try"]'); if (again) again.focus(); }
      }
      function refit() { inner.refit(); }
      function onTryKey(e) {
        if (e.key === "Escape") { e.stopPropagation(); e.preventDefault(); shut(); return; }
        if (e.key !== "Tab") return;
        var items = [].slice.call(ov.querySelectorAll("button, input, select, textarea, a[href], [tabindex]:not([tabindex='-1'])")).filter(function (n) { return !n.disabled && n.offsetParent !== null; });
        var first = items[0], last = items[items.length - 1];
        if (!ov.contains(document.activeElement)) { e.preventDefault(); first.focus(); }
        else if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      }
      close.addEventListener("click", shut);
      document.addEventListener("keydown", onTryKey, true);
      window.addEventListener("resize", refit);
      tryer = { shut: shut };
      close.focus();
    }

    // --- drawing -----------------------------------------------------------------------------------

    function render() {
      if (drag || pdrag || typed) { deferred = true; return; }
      var picked = api.sel(), named = picked && (picked.t === "tile" || picked.t === "pal"), at = named ? picked.id.indexOf("@") : -1, where, ref, own;
      // a Check names the device and page it is about ("f:rv_list@port", "g:sc_last@phone/scoring"): show them, then select
      // the tile itself; a palette chip ("pal:") is only shown by the Check (designer_reveal.js), nothing stays selected
      if (at > 0) {
        where = picked.id.slice(at + 1).split("/");
        ref = picked.id.slice(0, at);
        device = where[0];
        page = where[1] || fixedPage(ref) || page;
        lastPicked = null;
        api.select(picked.t === "tile" ? { t: "tile", id: ref } : null);
        return render(); // select() draws nothing while this tab is still mounting
      }
      if (picked && picked.t === "pal") { api.select(null); return render(); }
      // a Check (or a tile just given up) names a group drawn in another's tile: select that tile, on its tab
      var host = picked && picked.t === "tile" && picked.id[0] === "g" && !placedHere(picked.id) ? hostOf(picked.id.slice(2)) : null;
      if (host && placedHere("g:" + host)) return showAlt(host, picked.id.slice(2));
      // a Check about a locked tile selects it: show the page it is on once per selection (the Review page has tablets only)
      own = picked && picked.t === "tile" && fixedPage(picked.id);
      if (picked !== lastPicked && own && page !== own) { page = own; if (own === "review" && device === "phone") device = "land"; }
      lastPicked = picked;
      renderTools();
      renderPalette();
      syncView();
      markSelection();
      renderInspector();
    }

    skeleton();
    tools.addEventListener("click", onToolsClick);
    pal.addEventListener("pointerdown", onPalDown);
    pal.addEventListener("click", onPalClick);
    preview.addEventListener("pointerdown", onPointerDown);
    preview.addEventListener("pointermove", onPointerMove);
    preview.addEventListener("pointerup", onPointerEnd);
    preview.addEventListener("pointercancel", onPointerEnd);
    preview.addEventListener("keydown", onKeyDown);
    preview.addEventListener("click", onClick);
    preview.addEventListener("focusin", onFocusIn);
    D.Inspector.bind(insp, {
      refresh: function () { error = ""; renderInspector(); },
      rect: function (patch) {
        var s = api.sel(), t = L.find(arr() || [], s && s.id), lim = t && limitsOf(s.id), c;
        if (!t) return;
        c = Object.assign({ x: t.x, y: t.y, w: t.w, h: t.h }, patch);
        c.w = clamp(c.w, lim.min[0], Math.min(lim.max[0], box().w));
        lim = limitsOf(s.id, c.w);
        c.h = clamp(c.h, lim.min[1], Math.min(lim.max[1], box().h));
        c.x = clamp(c.x, 0, box().w - c.w);
        c.y = clamp(c.y, 0, box().h - c.h);
        // the field reports its change as a press elsewhere takes the focus: draw after that click
        typed = true;
        D.BlocksUI.afterClick(function () {
          typed = false;
          if (deferred) { deferred = false; render(); }
        });
        if (!setRect(s.id, c, c.w !== t.w || c.h !== t.h ? "Resize" : "Move")) renderInspector();
      },
      clock: function (id) {
        var inputs = api.data().time_inputs || [], found = inputs.filter(function (i) { return i.id === id; })[0];
        api.commit("Link the clock to " + (found ? found.label : "the rules’ first Time input"), function () {
          if (id) api.doc().clock = { link: { input: id } };
          else delete api.doc().clock;
        });
      },
      remove: function () { var s = api.sel(); if (s) removeTile(s.id); },
      open: function () {
        var s = api.sel();
        if (s) api.select({ t: s.id[0] === "g" ? "grp" : "blk", id: s.id[0] === "g" ? shownAlt(s.id.slice(2)) : s.id.slice(2) });
      },
    });
    window.addEventListener("resize", function () { if (view) { sizePreview(); view.refit(); } });
    render();
    D.Cards.dock();

    return {
      render: render,
      destroy: function () {
        if (tryer) tryer.shut();
        if (stageWatch) stageWatch.disconnect();
        document.removeEventListener("pointermove", onPalMove);
        document.removeEventListener("pointerup", onPalUp);
        document.removeEventListener("pointercancel", onPalUp);
        el.innerHTML = "";
      },
    };
  }

  D.Grid = { mount: mount };
})();
