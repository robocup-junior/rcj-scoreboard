// rcj.js: the one shared front-end helper, loaded first on every page (templates/base.html). One
// global, `rcj`: calling the server and the command contract (four answers), the page's embedded
// data, saving a block in place, this browser's memory, toasts and the one dialog.
(function (root) {
  "use strict";

  var rcj = {};
  var doc = typeof document !== "undefined" ? document : null;

  // ---- csrf: the meta tag only (templates/base.html) --------------------------------------
  rcj.csrf = function () {
    var meta = doc && doc.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") || "" : "";
  };

  // ---- el, svg: the one way to build DOM nodes ----------------------------------------------
  // An attribute that is null, undefined or false is left out, true is written empty, and a function
  // under "on<event>" listens for that event.
  function setAttributes(node, attrs) {
    Object.keys(attrs || {}).forEach(function (name) {
      var value = attrs[name];
      if (value == null || value === false) return;
      if (typeof value === "function") node.addEventListener(name.slice(2), value);
      else node.setAttribute(name, value === true ? "" : value);
    });
    return node;
  }
  // rcj.el("p", { class: "muted" }, "Text", node, [more, nodes]): a null, undefined or false child is skipped.
  rcj.el = function (tag, attrs, ...children) {
    var node = setAttributes(doc.createElement(tag), attrs);
    node.append(...children.flat().filter(function (child) { return child != null && child !== false; }));
    return node;
  };
  // The value of the radio picked inside `node`, "" when none is.
  rcj.picked = function (node) {
    var radio = node.querySelector('input[type="radio"]:checked');
    return radio ? radio.value : "";
  };
  // The two letters that stand for a name: "Red Ball" is "RB", "Ramp" is "RA".
  rcj.initials = function (name) {
    var words = String(name || "?").trim().split(/\s+/);
    return (words.length > 1 ? words[0][0] + words[1][0] : words[0].slice(0, 2)).toUpperCase();
  };
  // An SVG node, added to `parent` when there is one.
  rcj.svg = function (tag, attrs, parent, text) {
    var node = setAttributes(doc.createElementNS("http://www.w3.org/2000/svg", tag), attrs);
    if (text != null) node.textContent = text;
    if (parent) parent.appendChild(node);
    return node;
  };

  // ---- api: calling the server --------------------------------------------------------------
  // Every call resolves (never rejects) with one answer:
  //   {status, kind, ok, body, message}
  // status: the HTTP status, 0 without an answer (offline); 401 also when the call ended on
  //   the sign-in page. kind: ok | needsConfirm | stale | archived | error.
  // body: the server's JSON, {} when it sent none. message: what the server said (every one of a list of
  //   errors), else a general sentence; a page with its own sentence reads `answer.body.error || "Its sentence."`.
  function classify(status, json, otherwise) {
    var body = json || {};
    var kind = status === 423 || body.reason === "archived" ? "archived"
      : status === 409 && body.needs_confirm ? "needsConfirm"
      : status === 409 && body.stale ? "stale"
      : status >= 200 && status < 300 && body.ok !== false && (json || status === 204) ? "ok" : "error";
    if (kind === "archived") otherwise = "This tournament has been archived, so nothing can be changed.";
    return {
      status: status, kind: kind, ok: kind === "ok", body: body,
      message: body.message || (Array.isArray(body.errors) ? body.errors.join(" ") : "") || body.error || otherwise || "The server answered " + status + ".",
    };
  }
  // The answer of a fetch that wants JSON or, with `html`, a fragment (answer.html); either may get JSON.
  async function read(response, html) {
    // A fragment may come after a redirect; JSON never does, so there it is a page.
    if (response.redirected && (!html || /\/login\//.test(response.url))) {
      return classify(401, null, "Your session ended. Sign in again.");
    }
    if (html && !/json/.test(response.headers.get("Content-Type"))) {
      return Object.assign(classify(response.status, {}), { html: await response.text() });
    }
    return classify(response.status, await response.json().catch(function () { return null; }));
  }
  // payload: nothing for a GET; FormData and URLSearchParams go as a form, anything else as JSON.
  function send(url, payload, options) {
    var init = {
      method: payload ? "POST" : "GET", credentials: "same-origin", keepalive: !!options.keepalive,
      headers: { Accept: options.html ? "text/html, application/json" : "application/json", "X-Requested-With": "fetch" },
    };
    if (payload) {
      var form = payload instanceof FormData || payload instanceof URLSearchParams;
      if (!form) init.headers["Content-Type"] = "application/json";
      init.headers["X-CSRFToken"] = rcj.csrf();
      init.body = form ? payload : JSON.stringify(payload);
    }
    return root.fetch(url, init).then(function (response) { return read(response, options.html); }, function () {
      return classify(0, null, "Could not reach the server. Nothing was changed; try again.");
    });
  }
  rcj.api = {
    // params: anything URLSearchParams takes.
    get: function (url, params) { return send(params ? url + "?" + new URLSearchParams(params) : url, null, {}); },
    // options.keepalive: the request may outlive the page.
    post: function (url, body, options) { return send(url, body, options || {}); },
    // A fragment of a page (answer.html), posted for when there is a body.
    html: function (url, body) { return send(url, body, { html: true }); },
    // The sign-in page, back to this page afterwards.
    signIn: function (body) {
      root.location.assign(body.login_url + "?next=" + encodeURIComponent(root.location.pathname + root.location.search));
    },
  };

  // ---- command: post, ask on needs_confirm, post again with `confirm` (bounded) ------------
  var CONFIRM_ROUNDS = 6;
  var CONFIRM_KEYS = ["kinds", "token", "strong", "accepted", "faded", "swap", "referees", "leagues", "overlaps"];
  function confirmFrom(body) {
    if (body.confirm && typeof body.confirm === "object") return body.confirm;
    var out = {};
    CONFIRM_KEYS.forEach(function (k) { if (body[k] !== undefined && body[k] !== null) out[k] = body[k]; });
    return out;
  }
  // Earlier confirmations stay given: flags are OR-ed, lists are united, a newer value replaces a plain one.
  function mergeConfirm(prev, next) {
    var out = Object.assign({}, prev);
    Object.keys(next).forEach(function (k) {
      var a = out[k], b = next[k];
      if (Array.isArray(a) && Array.isArray(b)) out[k] = a.concat(b.filter(function (x) { return a.indexOf(x) < 0; }));
      else if (typeof b === "boolean" && typeof a === "boolean") out[k] = a || b;
      else if (b === false && a === true) out[k] = a;
      else out[k] = b;
    });
    return out;
  }
  // Answers that are not "ok" are said in the info dialog; a stale one links the latest version in a
  // new tab. The caller's form is never reloaded or re-rendered by this, so a draft stays.
  // onState(state): the state an "ok" or a "stale" answer carries, before anything is said about it.
  // Resolves with the last answer; its kind is "cancelled" when the person said no.
  rcj.command = async function (url, body, onState) {
    var confirm = null;
    var answer;
    for (var round = 0; round < CONFIRM_ROUNDS; round++) {
      answer = await rcj.api.post(url, confirm ? Object.assign({}, body, { confirm: confirm }) : body);
      if (answer.kind !== "needsConfirm") break;
      var said = await rcj.dialog.onWarn(answer.body.warnings || []);
      if (!said.ok) return Object.assign(answer, { kind: "cancelled" });
      confirm = mergeConfirm(confirm, confirmFrom(answer.body));
    }
    if (answer.kind === "needsConfirm") answer = classify(409, null, "That kept asking for confirmation. Nothing was changed.");
    var stale = answer.kind === "stale";
    if (answer.body.state && onState && (answer.ok || stale)) onState(answer.body.state);
    if (answer.ok) return answer;
    await rcj.dialog.info({
      title: stale ? "Changed meanwhile" : answer.kind === "archived" ? "Archived" : "That did not work",
      body: answer.message,
      latest: stale,
      action: stale ? "Close" : "OK",
    });
    return answer;
  };

  // ---- data: the json_script element -------------------------------------------------------
  rcj.data = function (id) {
    var node = doc && doc.getElementById(id);
    if (!node) return null;
    try { return JSON.parse(node.textContent); } catch (e) { return null; }
  };

  // ---- swap: replace a part of the page in place -------------------------------------------
  // A script made by the parser of a fetched page does not run: put a fresh copy in its place.
  function runScripts(node) {
    node.querySelectorAll("script").forEach(function (old) {
      var script = doc.createElement("script");
      for (var i = 0; i < old.attributes.length; i++) {
        script.setAttribute(old.attributes[i].name, old.attributes[i].value);
      }
      script.async = false; // keep the order of the page's own scripts
      script.textContent = old.textContent;
      old.replaceWith(script);
    });
  }

  // What the user is on in the region about to go: the focused field with its caret, and the
  // pick list popovers that are open (by their position, which a swap of the same page keeps).
  function snapshot(current) {
    var snap = { field: null, open: [] };
    var el = doc.activeElement;
    if (el && el !== doc.body && current.contains(el) && el.matches("input, select, textarea, button")) {
      snap.field = { el: el, id: el.id, name: el.name, type: el.type, value: el.value };
      try {
        snap.field.start = el.selectionStart;
        snap.field.end = el.selectionEnd;
      } catch (e) { /* not a text field */ }
    }
    current.querySelectorAll("[data-pl-popover]").forEach(function (pop, i) {
      var panel = pop.querySelector("[data-pl-pop-panel]");
      if (panel && !panel.hidden) snap.open.push(i);
    });
    return snap;
  }

  function find(node, field) {
    if (field.id) {
      var byId = node.querySelector("#" + CSS.escape(field.id));
      if (byId) return byId;
    }
    if (!field.name) return null;
    var matches = node.querySelectorAll('[name="' + CSS.escape(field.name) + '"]');
    var valued = field.type === "checkbox" || field.type === "radio";
    for (var i = 0; i < matches.length; i++) {
      if (matches[i].type === field.type && (!valued || matches[i].value === field.value)) return matches[i];
    }
    return null;
  }

  function restore(node, snap, sent) {
    node.querySelectorAll("[data-pl-popover]").forEach(function (pop, i) {
      if (snap.open.indexOf(i) !== -1 && typeof pop.plOpen === "function") pop.plOpen();
    });
    var field = snap.field;
    if (!field) return;
    var next = find(node, field);
    if (!next) return;
    var textual = /^(text|search|email|tel|url)$/.test(field.type);
    // Keys typed while the request was out are not in the answer: keep them and send them next.
    var typedSince = textual && sent && sent.el === field.el && field.value !== sent.value;
    if (typedSince) next.value = field.value;
    next.focus({ preventScroll: true });
    if (field.start != null && typeof next.setSelectionRange === "function") {
      try {
        var end = Math.min(field.end, next.value.length);
        next.setSelectionRange(Math.min(field.start, end), end);
      } catch (e) { /* a type without a caret */ }
    }
    if (typedSince) next.dispatchEvent(new Event("input", { bubbles: true }));
  }

  // Puts `fetched` (a node of a parsed page) where `current` is and returns the new node. Its scripts
  // run, `content:swapped` goes out on the document (detail.root: the new node), and the focused
  // field, its caret and an open pick list are kept. sent: {el, value} of the focused field when the
  // page was asked for, so what was typed since is kept.
  rcj.swap = function (current, fetched, sent) {
    var snap = snapshot(current);
    var node = doc.importNode(fetched, true);
    current.replaceWith(node);
    runScripts(node);
    doc.dispatchEvent(new CustomEvent("content:swapped", { detail: { root: node } }));
    restore(node, snap, sent);
    return node;
  };
  // fn(root) now, for the document, and after every swap, for the new part. For the scripts of
  // base.html: a script inside the swapped part runs again by itself.
  rcj.onContent = function (fn) {
    doc.addEventListener("content:swapped", function (event) { fn(event.detail.root); });
    fn(doc);
  };
  // fn() once every script of the page has run (at once in a part that is swapped in).
  rcj.ready = function (fn) {
    if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", fn);
    else fn();
  };

  // ---- form: swap only the saved block; neighbouring drafts stay in the DOM ------------
  rcj.form = async function (form, submitter) {
    if (form.dataset.rcjPending) return;
    form.dataset.rcjPending = "1";
    var x = root.scrollX, y = root.scrollY;
    var active = doc.activeElement;
    var focusId = active && active.id;
    var selector = form.dataset.swap;
    var target = selector ? doc.querySelector(selector) : form.closest("[data-swap-root]") || form;
    var data = new FormData(form);
    if (submitter && submitter.name) data.append(submitter.name, submitter.value);
    var label = submitter && submitter.textContent;
    if (submitter) { submitter.disabled = true; submitter.textContent = "Saving…"; }
    var answer;
    try {
      var init = { method: (form.method || "post").toUpperCase(), credentials: "same-origin",
        redirect: "follow", headers: { "X-Requested-With": "fetch", Accept: "text/html", "X-CSRFToken": rcj.csrf() } };
      var url = new URL(form.action || root.location.href, root.location.href);
      if (init.method === "GET") url.search = new URLSearchParams(data).toString(); else init.body = data;
      // A confirmation repeats exactly this block's submitted values, never neighbouring drafts.
      for (var round = 0; round < 6; round++) {
        answer = await root.fetch(url.href, init);
        if (answer.status !== 409 || !(answer.headers.get("Content-Type") || "").includes("application/json")) break;
        var question = await answer.json();
        if (!question.needs_confirm) { await rcj.dialog.info({ body: question.message || question.error }); return; }
        var accepted = await rcj.dialog.onWarn(question.warnings || [],
          { title: question.title, action: question.action || "Save", danger: !!question.danger });
        if (!accepted.ok) return;
        data.set("confirm", JSON.stringify(confirmFrom(question)));
        if (round === 5) { await rcj.dialog.info({ body: "That kept asking for confirmation. Nothing was changed." }); return; }
      }
    } catch (e) {
      // Only transport failures fall back to a normal post; parsing/render failures never resubmit.
      delete form.dataset.rcjPending;
      if (submitter) { submitter.disabled = false; submitter.textContent = label; }
      rcj.keepScroll();
      if (submitter && submitter.name) {
        form.appendChild(rcj.el("input", { type: "hidden", name: submitter.name, value: submitter.value }));
      }
      HTMLFormElement.prototype.submit.call(form);
      return;
    } finally {
      delete form.dataset.rcjPending;
      if (submitter) { submitter.disabled = false; submitter.textContent = label; }
    }
    var location = answer.headers.get("X-Wizard-Location");
    if (answer.status === 204) {
      if (location) { rcj.keepScroll(location); root.location.assign(location); }
      return;
    }
    var destination = new URL(answer.url || root.location.href, root.location.href);
    if (destination.pathname !== root.location.pathname) {
      rcj.keepScroll(destination.href);
      root.location.assign(destination.href); return;
    }
    var parsed = new DOMParser().parseFromString(await answer.text(), "text/html");
    var replacement = selector ? parsed.querySelector(selector) : target.id ? parsed.getElementById(target.id) : null;
    if (!replacement) { await rcj.dialog.info({ body: "The saved page could not be displayed. Reload to see it." }); return; }
    parsed.querySelectorAll(".messages-wrap .alert").forEach(function (message) {
      var classes = message.classList;
      // A warning stays until clicked, like a success; only an error opens a dialog.
      var level = classes.contains("alert-danger") ? "error" : classes.contains("alert-warning") ? "warning" : "success";
      rcj.toast(message.textContent.trim(), { level: level, timeout: level === "warning" ? 0 : undefined });
    });
    rcj.swap(target, replacement);
    var focus = focusId && doc.getElementById(focusId);
    if (focus) focus.focus({ preventScroll: true });
    root.scrollTo(x, y);
  };
  if (doc && doc.addEventListener) doc.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form.matches("form[data-keep-place]") || event.defaultPrevented) return;
    event.preventDefault(); rcj.form(form, event.submitter);
  });

  // ---- local, session: the memory of this browser and of this tab, never throws -------------
  // get and set hold a text, read and write any JSON value.
  function memory(name) {
    return {
      get: function (key) {
        try { return root[name].getItem(key); } catch (e) { return null; } // storage blocked
      },
      // null forgets the key. Returns whether the browser did it: storage can be full or blocked.
      set: function (key, value) {
        try {
          if (value === null) root[name].removeItem(key); else root[name].setItem(key, String(value));
          return true;
        } catch (e) { return false; }
      },
      // null for a missing or broken value.
      read: function (key) {
        try { return JSON.parse(this.get(key)); } catch (e) { return null; }
      },
      write: function (key, value) { return this.set(key, value === null ? null : JSON.stringify(value)); },
    };
  }
  rcj.local = memory("localStorage");
  rcj.session = memory("sessionStorage");
  // The one "per page + sport" rule: cards and sorted tables remember their state under the page's
  // path and ?sport=, so the same id on another page or sport is separate.
  rcj.local.key = function (prefix, id) {
    var sport = new URLSearchParams(root.location.search).get("sport") || "";
    return prefix + ":" + root.location.pathname + "?sport=" + sport + ":" + id;
  };

  // ---- toast: success stays until the next click; errors are never toasts -----------------
  var LEVELS = { success: "success", info: "info", warning: "warning", error: "danger", danger: "danger" };
  function toastStack() {
    var node = doc.querySelector(".toast-stack");
    if (!node) {
      node = rcj.el("div", { class: "toast-stack", role: "status", "aria-live": "polite" });
      doc.body.appendChild(node);
    }
    return node;
  }
  function dismiss(node) {
    node.classList.add("toast-leaving");
    root.setTimeout(function () { node.remove(); }, 200);
  }
  // rcj.toast(message, {level, undo: fn, timeout}). A success toast waits for the next click
  // anywhere. Error levels never become a toast: they open the info dialog.
  rcj.toast = function (message, options) {
    options = options || {};
    var level = LEVELS[options.level] || LEVELS.info;
    if (level === "danger" && rcj.dialog && rcj.dialog.info) {
      rcj.dialog.info({ title: "That did not work", body: String(message), action: "OK" });
      return null;
    }
    var node = rcj.el("div", { class: "toast-item alert alert-" + level, onclick: function () { dismiss(node); } }, String(message));
    if (options.undo) {
      node.append(" · ", rcj.el("button", {
        type: "button", class: "btn btn-sm btn-link p-0 ms-2 toast-undo",
        onclick: function (event) {
          event.stopPropagation();
          dismiss(node);
          options.undo();
        },
      }, "Undo"));
    }
    toastStack().appendChild(node);
    var timeout = options.timeout;
    if (timeout === undefined) timeout = level === "success" && !options.undo ? 0 : options.undo ? 15000 : 4000;
    if (timeout > 0) root.setTimeout(function () { dismiss(node); }, timeout);
    if (level === "success" && timeout === 0) {
      // The next click after this one. Deferred so the click that caused the toast does not clear it.
      root.setTimeout(function () {
        var onClick = function () { doc.removeEventListener("click", onClick, true); dismiss(node); };
        doc.addEventListener("click", onClick, true);
      }, 0);
    }
    return node;
  };

  // ---- dialog: the one confirmation and warning dialog -----------------------------------
  // Semi-modal: a scrim inside the frame (when there is one), the page behind still scrolls,
  // the dialog sits near the top or next to the clicked button. [Cancel] [Action]; the action
  // names the verb; danger is red and Enter does not run it. One dialog at a time.
  // The markup is the <template id="rcj-dialog-template"> of templates/_dialog.html. Without
  // it (or without a DOM) every question answers "no": nothing is ever done unasked.
  var MUTE_KEY = "rcj-dialog-mute";
  var MUTE_MS = 5 * 60 * 1000;
  function readMutes() { return rcj.session.read(MUTE_KEY) || {}; }
  var dialog = { current: null };
  // "Don't warn about this for 5 minutes": per kind of warning, per browser tab (sessionStorage).
  dialog.isSuppressed = function (kind) {
    var until = readMutes()[kind];
    return !!kind && typeof until === "number" && until > Date.now();
  };
  dialog.mute = function (kind, ms) {
    var all = readMutes();
    all[kind] = Date.now() + (ms || MUTE_MS);
    rcj.session.write(MUTE_KEY, all);
  };
  // True when the warnings can be confirmed without asking: every one is amber, has a kind, and
  // that kind is muted. A red kind is never auto-confirmed, and muting one kind never mutes another.
  dialog.allSuppressed = function (warnings) {
    return !!warnings && warnings.length > 0 && warnings.every(function (w) {
      return w.level !== "red" && !!w.kind && dialog.isSuppressed(w.kind);
    });
  };

  var el = rcj.el;
  function closeCurrent(result) { if (dialog.current) dialog.current.finish(result); }

  // opts: title, body (text or array of paragraphs), lines (bullets: text, or
  // {text, go}: a link that closes the dialog and calls go), tone ("amber"|"red"|"info"),
  // action, cancel, danger, anchor, frame, ticks [{key,label,required,checked}], select {label,options:[[v,t]]},
  // warnings [{kind,level,text}] with suppressible, single (one button: info),
  // modal (blocks the page, Tab stays inside), requiredAnswer (Escape does not dismiss it).
  // -> Promise<{ok, ticks:{key:bool}, value, suppress:[kind]}>
  dialog.ask = function (opts) {
    opts = opts || {};
    var none = { ok: false, ticks: {}, value: null, suppress: [] };
    var tpl = doc && doc.getElementById("rcj-dialog-template");
    if (!tpl || !tpl.content) return Promise.resolve(none);
    closeCurrent(none);

    var node = tpl.content.firstElementChild.cloneNode(true);
    var $ = function (name) { return node.querySelector('[data-rcj="' + name + '"]'); };
    var opener = doc.activeElement && doc.activeElement !== doc.body ? doc.activeElement : opts.anchor || null;
    var warnings = opts.warnings || [];
    var danger = !!opts.danger || warnings.some(function (w) { return w.level === "red"; });
    var tone = opts.tone || (danger ? "red" : warnings.length ? "amber" : "");

    $("title").textContent = opts.title || "";
    $("title").hidden = !opts.title;
    var body = $("body");
    [].concat(opts.body || []).forEach(function (p) { body.appendChild(el("p", { class: "rcj-dialog-p" }, p)); });
    if (opts.latest) {
      body.appendChild(el("a", { class: "alert-link", href: root.location.href, target: "_blank", rel: "noopener" }, "Open latest version in a new tab"));
    }
    body.hidden = !opts.latest && !(opts.body && [].concat(opts.body).length);
    var list = $("lines");
    (opts.lines || []).forEach(function (line) {
      list.appendChild(el("li", null, !line.go ? line : el("a", { href: "#", onclick: function (event) {
        event.preventDefault();
        closeCurrent(none);
        line.go();
      } }, line.text)));
    });
    list.hidden = !(opts.lines && opts.lines.length);
    var box = $("box");
    if (tone) box.classList.add("rcj-tone-" + tone);
    box.hidden = body.hidden && list.hidden && !warnings.length;

    var muteBoxes = []; // [kind, checkbox]
    if (warnings.length) {
      var head = el("p", { class: "rcj-dialog-head" },
        warnings.length + (warnings.length === 1 ? " warning" : " warnings") + " (red: cannot both happen; amber: check it)");
      box.insertBefore(head, box.firstChild);
      var wl = $("warnings");
      var seen = {};
      warnings.forEach(function (w) {
        var li = el("li", { class: "rcj-warning rcj-warning-" + (w.level === "red" ? "red" : "amber") },
          el("span", { class: "rcj-dot" }), el("span", { class: "rcj-warning-text" }, w.text));
        // The tick sits on that kind's own line; red kinds never offer it; one tick per kind.
        if (opts.suppressible !== false && w.kind && w.level !== "red" && !seen[w.kind]) {
          seen[w.kind] = true;
          var cb = el("input", { type: "checkbox", class: "form-check-input" });
          li.appendChild(el("label", { class: "rcj-mute" }, cb, " Don't warn about this for 5 minutes"));
          muteBoxes.push([w.kind, cb]);
        }
        wl.appendChild(li);
      });
      wl.hidden = false;
    }

    var tickBoxes = {};
    var extras = $("extras");
    (opts.ticks || []).forEach(function (t) {
      var cb = el("input", { type: "checkbox", class: "form-check-input", checked: t.checked });
      var label = el("label", { class: "rcj-tick" }, cb, " " + t.label);
      extras.appendChild(label);
      tickBoxes[t.key] = { cb: cb, label: label, required: !!t.required };
    });
    var pick = null;
    if (opts.select) {
      pick = root.RCJPickList.build("rcj-dialog-pick", opts.select.label, opts.select.options, 8);
      extras.appendChild(el("div", { class: "rcj-select" }, el("div", { class: "form-label" }, opts.select.label), pick));
      root.RCJPickList.init(pick);
    }

    var action = $("action"), cancel = $("cancel");
    action.textContent = opts.action || (opts.single ? "OK" : "Continue");
    action.className = "btn " + (danger ? "btn-danger" : "btn-primary");
    cancel.textContent = opts.cancel || "Cancel";
    if (opts.single) cancel.hidden = true;
    if (opts.actionDisabled) action.disabled = true; // set before focus; accept() refuses it
    node.classList.toggle("rcj-danger", danger);

    // Where it goes: next to the clicked button, else near the top. The scrim covers the frame only.
    var frame = opts.frame || (opts.anchor && opts.anchor.closest ? opts.anchor.closest("[data-dialog-frame]") : null);
    var scrim = null;
    if (frame) {
      if (root.getComputedStyle && root.getComputedStyle(frame).position === "static") frame.style.position = "relative";
      scrim = el("div", { class: "rcj-scrim" });
      frame.appendChild(scrim);
    }
    doc.body.appendChild(node);
    if (opts.anchor && opts.anchor.getBoundingClientRect) {
      var r = opts.anchor.getBoundingClientRect();
      node.classList.add("rcj-anchored");
      node.style.top = Math.round(r.bottom + (root.scrollY || 0) + 6) + "px";
      node.style.left = Math.max(8, Math.min(Math.round(r.left + (root.scrollX || 0)), doc.documentElement.clientWidth - 440)) + "px";
    }
    // Over an open modal dialog the rest of the page is inert: the question must be modal too to sit on top.
    var overModal = false;
    try { overModal = !!doc.querySelector("dialog:modal"); } catch (e) { /* no :modal support */ }
    var modal = (opts.modal || overModal) && !!node.showModal;
    if (modal) node.showModal(); else node.show();
    node.addEventListener("cancel", function (e) {
      if (opts.requiredAnswer) e.preventDefault();
    });

    return new Promise(function (resolve) {
      var done = false;
      function finish(result) {
        if (done) return;
        done = true;
        doc.removeEventListener("keydown", onKey, true);
        if (dialog.current && dialog.current.node === node) dialog.current = null;
        node.close();
        node.remove();
        if (scrim) scrim.remove();
        if (opener && opener.isConnected && opener.focus) opener.focus({ preventScroll: true });
        resolve(result);
      }
      function accept() {
        if (action.disabled) return;
        var ticks = {};
        var missing = null;
        Object.keys(tickBoxes).forEach(function (k) {
          ticks[k] = tickBoxes[k].cb.checked;
          if (tickBoxes[k].required && !ticks[k] && !missing) missing = tickBoxes[k];
        });
        if (missing) { // refused without the required tick
          missing.label.classList.add("rcj-need");
          missing.cb.focus();
          return;
        }
        var suppress = [];
        muteBoxes.forEach(function (m) { if (m[1].checked) { suppress.push(m[0]); dialog.mute(m[0]); } });
        var picked = pick && pick.querySelector("input:checked");
        finish({ ok: true, ticks: ticks, value: picked ? picked.value : null, suppress: suppress });
      }
      function onKey(e) {
        if (modal && e.key === "Tab") {
          var focusable = Array.from(node.querySelectorAll("button, input, select, textarea, a[href], [tabindex]"))
            .filter(function (n) { return !n.disabled && n.tabIndex >= 0 && n.getClientRects().length; });
          var first = focusable[0], last = focusable[focusable.length - 1];
          var active = doc.activeElement;
          if (!first) { e.preventDefault(); return; }
          if (!node.contains(active) || (e.shiftKey ? active === first : active === last)) {
            e.preventDefault();
            (e.shiftKey ? last : first).focus();
          }
          return;
        }
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); if (!opts.requiredAnswer) finish(none); return; }
        if (e.key !== "Enter" || e.defaultPrevented) return;
        var t = e.target;
        var tag = t && t.tagName;
        if (danger && t === action) { e.preventDefault(); return; } // red needs a click, even when focused
        if (tag === "BUTTON" || tag === "SELECT" || tag === "TEXTAREA" || tag === "A") return; // a focused button does its own thing
        if (t && t.closest && t.closest(".rcj-select, [data-pl-popover]")) return; // Enter in a pick list's search or rows is the list's
        if (danger) { e.preventDefault(); return; } // red: Enter never runs it
        e.preventDefault();
        accept();
      }
      dialog.current = { node: node, finish: finish };
      action.addEventListener("click", accept);
      cancel.addEventListener("click", function () { finish(none); });
      doc.addEventListener("keydown", onKey, true);
      (danger || action.disabled ? cancel : action).focus({ preventScroll: true });
    });
  };
  dialog.confirm = function (opts) {
    return dialog.ask(opts).then(function (r) { return r.ok; });
  };
  // One list of warnings; resolves {ok, suppress}. The action text comes from the caller.
  dialog.warn = function (opts) {
    opts = Object.assign({ action: "Schedule it anyway" }, opts);
    if (!opts.title) opts.title = opts.warnings && opts.warnings.length === 1 ? "1 warning" : (opts.warnings || []).length + " warnings";
    return dialog.ask(opts).then(function (r) { return { ok: r.ok, suppress: r.suppress, ticks: r.ticks }; });
  };
  // For a 400/403 message, a stale answer or an error: one button, never a toast.
  dialog.info = function (opts) {
    return dialog.ask(Object.assign({ single: true, action: "OK", tone: "info" }, opts)).then(function () {});
  };
  // The default asker of rcj.command: confirm at once when every kind is muted amber, else ask.
  dialog.onWarn = function (warnings, options) {
    if (dialog.allSuppressed(warnings)) return Promise.resolve({ ok: true, suppress: [] });
    return dialog.warn(Object.assign({ warnings: warnings }, options));
  };
  rcj.dialog = dialog;

  root.rcj = rcj;
  if (typeof module !== "undefined" && module.exports) module.exports = rcj;
})(typeof window !== "undefined" ? window : globalThis);
