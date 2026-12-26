/*
 * The Checks card: after each change the page asks the server for the cards of the map on screen (the
 * same preview POST for Maze and Line; nothing is stored) and puts them in place. Every problem row
 * carries its code, the element and the tiles it is about:
 *
 *   - a bad element is MARKED on the map (a dashed ring with a "!"), a problem's tiles are outlined;
 *   - a button selects the problem on the map and highlights its tiles;
 *   - an obvious problem has a Fix button, and the card a Fix all: remove a victim with no wall (or turn
 *     it to a wall that exists), clear a link the rule set doesn't have, snap a cognitive target's
 *     state to its rings. A fix is one undoable step. A value a type update reset has "Keep value"
 *     instead, which only drops the note (Fix all leaves it: a person looks at each).
 *
 * Browser: window.RCJEditor.checks.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;
  const P = E.place;
  const L = E.line;
  const DELAY = 400;
  const FIXABLE = ["victim-no-wall", "victim-forbidden", "cognitive-rings", "design-unavailable", "input-removed", "entry-refused"];

  function el(tag, attrs, text) {
    const node = document.createElement(tag);
    Object.keys(attrs || {}).forEach((k) => { if (attrs[k] !== false && attrs[k] !== undefined) node.setAttribute(k, attrs[k] === true ? "" : attrs[k]); });
    if (text !== undefined) node.textContent = text;
    return node;
  }

  // What each fixable problem does to a document; returns whether it did something.
  const FIXES = {
    "victim-no-wall": (doc, p) => {
      const e = doc.elements.find((x) => x.id === p.element);
      if (!e) return false;
      const spot = (side) => D.isBorder(doc, e.tile[0], e.tile[1], e.tile[2], side) || P.hasWall(doc, e.tile[0], e.tile[1], e.tile[2], side);
      const free = D.SIDES.find((s) => spot(s) && !D.elementsOn(doc, e.tile).some((o) => o !== e && o.wall === s));
      if (free) e.wall = free;
      else doc.elements.splice(doc.elements.indexOf(e), 1);
      return true;
    },
    "victim-forbidden": removeElement,
    "entry-refused": removeElement,
    "cognitive-rings": (doc, p) => {
      const e = doc.elements.find((x) => x.id === p.element);
      const type = e && D.typesOf(doc)[e.type];
      const field = type && E.draw.ringsField(type);
      if (!field) return false;
      const rule = field.rings;
      const key = field.decides || "state";
      const read = root.RCJRings.state(e.attrs[field.key], rule);
      if (read === null) {
        e.attrs[field.key] = root.RCJRings.blank(rule);
        delete e.attrs[key];
        return true;
      }
      if (e.attrs[key] !== undefined && e.attrs[key] !== read) {
        delete e.attrs[key];
        return true;
      }
      return false;
    },
    "design-unavailable": (doc, p, env) => {
      let did = false;
      const have = new Set(env.ruleInputs || []);
      p.tiles.forEach((k) => {
        const t = L.tileAt(doc, D.parseKey(k));
        const design = t && doc.tile_set.designs[t.design];
        if (!design) return;
        const kept = design.links.filter((l) => have.has(l.input));
        if (kept.length !== design.links.length) { design.links = kept; did = true; }
      });
      return did;
    },
    "value-reset": (doc, p) => {
      const e = doc.elements.find((x) => x.id === p.element);
      if (!e || !e.reset) return false;
      delete e.reset;
      return true;
    },
    "input-removed": (doc, p) => {
      const e = doc.elements.find((x) => x.id === p.element);
      const t = e && doc.types.find((x) => x.id === e.type);
      if (!t || !t.link) return false;
      t.link = null;
      return true;
    },
  };

  function removeElement(doc, p) {
    const i = doc.elements.findIndex((x) => x.id === p.element);
    if (i < 0) return false;
    doc.elements.splice(i, 1);
    return true;
  }

  function mount(ed, page) {
    const cards = page.querySelector("[data-elements-cards]");
    const form = page.querySelector("[data-builder-form]");
    const summary = page.querySelector("[data-checks-summary]");
    let timer = null;
    let serial = 0;
    let problems = [];

    function read(li) {
      return {
        code: li.dataset.code, level: li.dataset.level, element: li.dataset.element || "",
        tiles: (li.dataset.tiles || "").split(" ").filter(Boolean), tile: li.dataset.tile || "", li,
      };
    }

    function select(p) {
      if (!p.tile) return;
      const [x, y, z] = D.parseKey(p.tile);
      ed.setFloor(z);
      if (p.element && ed.element(p.element)) ed.select({ kind: "element", id: p.element });
      else ed.select({ kind: "region", z, x0: x, y0: y, x1: x, y1: y });
      ed.highlight = new Set(p.tiles.length ? p.tiles : [p.tile]);
      ed.emit("marks");
    }

    function fixOne(p) {
      ed.edit("fix", (d) => { if (!FIXES[p.code](d, p, ed.env)) throw new D.PlacementError("There is nothing to fix there."); });
    }

    function fixAll() {
      const list = problems.filter((p) => FIXABLE.includes(p.code));
      let n = 0;
      ed.edit("fix all", (d) => {
        list.forEach((p) => { if (FIXES[p.code](d, p, ed.env)) n += 1; });
      });
      ed.say(n ? "Fixed " + n + (n === 1 ? " problem." : " problems.") : "Nothing could be fixed by itself.");
    }

    function wire() {
      problems = Array.from(cards.querySelectorAll("[data-problem]")).map(read);
      const marks = { elements: new Set(), tiles: new Set(), problems };
      problems.forEach((p) => {
        if (p.element) marks.elements.add(p.element);
        if (p.level === "must") p.tiles.forEach((t) => marks.tiles.add(t));
        const select$ = p.li.querySelector("[data-select-tile]");
        if (select$) select$.addEventListener("click", () => select(p));
        if (FIXES[p.code] && !ed.locked) {
          const b = el("button", { type: "button", class: "btn btn-sm", "data-fix": p.code }, p.code === "value-reset" ? "Keep value" : "Fix");
          b.addEventListener("click", () => fixOne(p));
          p.li.appendChild(b);
        }
      });
      const fixable = problems.filter((p) => FIXABLE.includes(p.code) && !ed.locked);
      const head = cards.querySelector("#map-checks-title");
      if (head && fixable.length > 1) {
        const all = el("button", { type: "button", class: "btn btn-sm ms-3", "data-fix-all": "" }, "Fix all (" + fixable.length + ")");
        all.addEventListener("click", fixAll);
        head.appendChild(all);
      }
      cards.querySelectorAll("[data-select-tile]:not([data-problem] *)").forEach((b) => {
        b.addEventListener("click", () => {
          const [x, y, z] = D.parseKey(b.dataset.selectTile);
          ed.setFloor(z);
          ed.select({ kind: "region", z, x0: x, y0: y, x1: x, y1: y });
        });
      });
      ed.highlight = new Set();
      ed.setMarks(marks);
      const text = cards.querySelector("[data-cards-summary]");
      if (summary && text) summary.textContent = text.dataset.cardsSummary;
    }

    function ask() {
      const mine = ++serial;
      const body = new FormData();
      body.append("csrfmiddlewaretoken", form.querySelector("[name=csrfmiddlewaretoken]").value);
      body.append("action", "elements_preview");
      body.append("definition_json", JSON.stringify(ed.doc));
      fetch(form.getAttribute("action") || root.location.href, { method: "POST", body, credentials: "same-origin" })
        .then((r) => r.text().then((text) => ({ ok: r.ok, text })))
        .then((res) => {
          if (mine !== serial) return;
          if (!res.ok) {
            cards.replaceChildren(el("p", { class: "muted", role: "status" }, "The checks can't be worked out: " + res.text));
            problems = [];
            ed.setMarks({ elements: new Set(), tiles: new Set(), problems });
            return;
          }
          cards.innerHTML = res.text;
          wire();
        })
        .catch(() => {
          if (mine === serial) cards.setAttribute("data-stale", "");
        });
    }

    function later() {
      cards.removeAttribute("data-stale");
      clearTimeout(timer);
      timer = setTimeout(ask, DELAY);
    }

    ed.on("change", later);
    wire();
    return { ask, problems: () => problems, fixAll };
  }

  E.checks = { mount, FIXABLE, FIXES };
})(this);
