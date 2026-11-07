// rcj.js: the one shared front-end helper (FRONTEND-ARCHITECTURE section 2). One global, `rcj`.
// It holds what every interactive screen needs and nothing else: CSRF, the command contract
// (four answers), the store (data / ui / draft), escaping templates, keep-place and toasts.
// Components keep one IIFE per file and call into this; pure logic stays testable under node.
(function (root) {
  "use strict";
  if (root.rcj && root.rcj.ready) return; // idempotent: a second include changes nothing

  var rcj = { ready: true };
  var doc = typeof document !== "undefined" ? document : null;

  // ---- csrf: the meta tag only (templates/base.html) --------------------------------------
  rcj.csrf = function () {
    var meta = doc && doc.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") || "" : "";
  };

  // ---- html: tagged template that escapes every interpolation -----------------------------
  function SafeHtml(text) { this.text = text; }
  SafeHtml.prototype.toString = function () { return this.text; };
  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function part(value) {
    if (value instanceof SafeHtml) return value.text;
    if (Array.isArray(value)) return value.map(part).join("");
    return escapeHtml(value);
  }
  rcj.escape = escapeHtml;
  rcj.html = function (strings) {
    var out = strings[0];
    for (var i = 1; i < arguments.length; i++) out += part(arguments[i]) + strings[i];
    return new SafeHtml(out); // nesting an rcj.html result inside another is not escaped twice
  };
  rcj.raw = function (text) { return new SafeHtml(String(text)); }; // for markup the server already escaped

  // ---- api: JSON GET/POST with sequence numbers; never throws on a status ------------------
  var seqCounter = 0;
  var lastSent = {}; // key -> seq of the newest request with that key

  function classify(status, body) {
    body = body && typeof body === "object" ? body : {};
    var kind;
    if (status === 423 || body.reason === "archived") kind = "archived";
    else if (status === 409 && body.needs_confirm) kind = "needsConfirm";
    else if (status === 409 && body.stale) kind = "stale";
    else if (status >= 200 && status < 300 && body.ok !== false) kind = "ok";
    else kind = "error";
    var errors = Array.isArray(body.errors) ? body.errors.slice() : body.error ? [body.error] : [];
    return {
      kind: kind,
      ok: kind === "ok",
      needsConfirm: kind === "needsConfirm",
      stale: kind === "stale",
      error: kind === "error",
      archived: kind === "archived",
      status: status,
      body: body,
      message: body.message || errors[0] || "",
      errors: errors,
      state: body.state,
      warnings: body.warnings || [],
      token: body.token,
    };
  }
  rcj.api = {
    classify: classify,
    nextSeq: function () { return ++seqCounter; },
    // Is this the newest answer for its key? Answers that arrive out of order are dropped by the caller.
    isLatest: function (answer) { return !answer.key || lastSent[answer.key] === answer.seq; },
  };
  function send(method, url, payload, options) {
    options = options || {};
    var seq = ++seqCounter;
    var key = options.key || null;
    if (key) lastSent[key] = seq;
    var headers = { Accept: "application/json", "X-Requested-With": "fetch" };
    var init = { method: method, credentials: "same-origin", headers: headers };
    if (method !== "GET") {
      headers["X-CSRFToken"] = rcj.csrf();
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(payload || {});
    }
    return Promise.resolve()
      .then(function () { return root.fetch(url, init); })
      .then(function (response) {
        return response.json().then(
          function (body) { return classify(response.status, body); },
          function () { return classify(response.status, { error: "The server answered " + response.status + "." }); }
        );
      }, function () {
        return classify(0, { error: "Could not reach the server. Nothing was changed; try again." });
      })
      .then(function (answer) {
        answer.seq = seq;
        answer.key = key;
        answer.latest = !key || lastSent[key] === seq;
        return answer;
      });
  }
  rcj.api.get = function (url, params, options) {
    if (params && Object.keys(params).length) {
      var query = Object.keys(params).filter(function (k) { return params[k] != null; })
        .map(function (k) { return encodeURIComponent(k) + "=" + encodeURIComponent(params[k]); }).join("&");
      url += (url.indexOf("?") < 0 ? "?" : "&") + query;
    }
    return send("GET", url, null, options);
  };
  rcj.api.post = function (url, body, options) { return send("POST", url, body, options); };

  // ---- command: post, ask on needs_confirm, post again with `confirm` (bounded) ------------
  var CONFIRM_KEYS = ["kinds", "token", "strong", "accepted", "faded", "swap", "referees", "leagues", "overlaps"];
  function confirmFrom(body) {
    if (body.confirm && typeof body.confirm === "object") return body.confirm;
    var out = {};
    CONFIRM_KEYS.forEach(function (k) { if (body[k] !== undefined && body[k] !== null) out[k] = body[k]; });
    return out;
  }
  // options.onWarn(answer) -> Promise<truthy | {ok}>; default: rcj.dialog.warn when it is loaded.
  rcj.command = function (url, body, options) {
    options = options || {};
    var rounds = options.rounds || 6;
    var confirm = {};
    function round(n) {
      if (n >= rounds) {
        return Promise.resolve(classify(409, { error: "That kept asking for confirmation. Nothing was changed." }));
      }
      var payload = Object.assign({}, body);
      if (options.token !== undefined) payload.token = options.token;
      if (n > 0 || Object.keys(confirm).length) payload.confirm = confirm;
      return rcj.api.post(url, payload).then(function (answer) {
        if (!answer.needsConfirm) return answer;
        var ask = options.onWarn || (rcj.dialog && rcj.dialog.onWarn);
        if (!ask) return answer; // nobody to ask: the caller sees needsConfirm
        return Promise.resolve(ask(answer)).then(function (res) {
          var ok = res && typeof res === "object" ? res.ok : !!res;
          if (!ok) {
            var cancelled = classify(0, {});
            cancelled.kind = "cancelled"; cancelled.error = false; cancelled.cancelled = true;
            return cancelled;
          }
          confirm = confirmFrom(answer.body);
          return round(n + 1);
        });
      });
    }
    return round(0);
  };

  // ---- data: the json_script element -------------------------------------------------------
  rcj.data = function (id) {
    var node = doc && doc.getElementById(id);
    if (!node) return null;
    try { return JSON.parse(node.textContent); } catch (e) { return null; }
  };

  // ---- store: data (server's, replaced) / ui (the client's) / draft (typed, unsaved) -------
  function setPath(target, path, value) {
    var keys = String(path).split(".");
    var node = target;
    for (var i = 0; i < keys.length - 1; i++) {
      if (!node[keys[i]] || typeof node[keys[i]] !== "object") node[keys[i]] = {};
      node = node[keys[i]];
    }
    node[keys[keys.length - 1]] = value;
  }
  rcj.store = function (initial) {
    initial = initial || {};
    var subscribers = [];
    var store = {
      data: initial.data || {},
      ui: initial.ui || {},
      draft: initial.draft || {},
      subscribe: function (fn) {
        subscribers.push(fn);
        return function () { subscribers = subscribers.filter(function (f) { return f !== fn; }); };
      },
      notify: function (why) { subscribers.slice().forEach(function (fn) { fn(store, why); }); },
      // A whole new dataset replaces `data`; {items, removed} merges a slice by id. ui and draft are never touched.
      applyState: function (state) {
        if (!state || typeof state !== "object") return;
        var slice = (Array.isArray(state.items) || Array.isArray(state.removed)) && !state.replace;
        if (!slice) {
          store.data = state;
        } else {
          var items = (store.data.items || []).slice();
          var gone = {};
          (state.removed || []).forEach(function (id) { gone[id] = true; });
          items = items.filter(function (it) { return !gone[it.id]; });
          (state.items || []).forEach(function (it) {
            var at = -1;
            items.forEach(function (old, i) { if (old.id === it.id && old.kind === it.kind) at = i; });
            if (at >= 0) items[at] = it; else items.push(it);
          });
          store.data = Object.assign({}, store.data, { items: items });
        }
        store.notify("data");
      },
      // set("ui.filters.league", [...]) changes ui or draft only; "data." is refused (it is the server's).
      set: function (path, value) {
        var head = String(path).split(".")[0];
        if (head !== "ui" && head !== "draft") throw new Error("rcj.store.set changes ui or draft only, not " + head);
        setPath(store, path, value);
        store.notify(head);
      },
    };
    return store;
  };

  // ---- keepPlace: scroll and focus survive a render ----------------------------------------
  rcj.keepPlace = function (rootEl, fn) {
    var saved = [];
    var focusKey = null;
    var winX = root.scrollX || 0, winY = root.scrollY || 0;
    if (rootEl && rootEl.querySelectorAll) {
      var nodes = [rootEl].concat([].slice.call(rootEl.querySelectorAll("*")));
      nodes.forEach(function (n) {
        if (n.scrollTop || n.scrollLeft) {
          saved.push({ id: n.id || n.getAttribute("data-key") || null, index: nodes.indexOf(n), top: n.scrollTop, left: n.scrollLeft });
        }
      });
      var active = doc && doc.activeElement;
      if (active && rootEl.contains(active)) focusKey = active.getAttribute("data-key") || active.id || null;
    }
    function restore() {
      if (rootEl && rootEl.querySelectorAll) {
        var after = [rootEl].concat([].slice.call(rootEl.querySelectorAll("*")));
        saved.forEach(function (s) {
          var n = (s.id && after.filter(function (a) { return a.id === s.id || a.getAttribute("data-key") === s.id; })[0]) || after[s.index];
          if (n) { n.scrollTop = s.top; n.scrollLeft = s.left; }
        });
        if (focusKey) {
          var f = after.filter(function (a) { return a.getAttribute("data-key") === focusKey || a.id === focusKey; })[0];
          if (f && f.focus) f.focus({ preventScroll: true });
        }
      }
      if (root.scrollTo && (root.scrollX !== winX || root.scrollY !== winY)) root.scrollTo(winX, winY);
    }
    var result = fn();
    if (result && typeof result.then === "function") return result.then(function (v) { restore(); return v; });
    restore();
    return result;
  };

  // ---- remember: a widget's values, remembered per key ------------------------------------
  // get() returns the values to keep; set(values) applies them. The first load comes from the
  // json_script `rcj-remember-<key>` the server embedded; saves are debounced PUTs to opts.url
  // (or <meta name="rcj-prefs-base">/<key>/). With neither, saving is a no-op (the endpoint is a later task).
  rcj.remember = function (key, get, set, opts) {
    opts = opts || {};
    var timer = null;
    var embedded = rcj.data("rcj-remember-" + key);
    if (embedded != null && set) set(embedded);
    function target() {
      if (opts.url) return opts.url;
      var meta = doc && doc.querySelector('meta[name="rcj-prefs-base"]');
      return meta ? meta.getAttribute("content").replace(/\/?$/, "/") + encodeURIComponent(key) + "/" : null;
    }
    function put() {
      var url = target();
      if (!url) return Promise.resolve({ skipped: true });
      var init = {
        method: "PUT", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": rcj.csrf(), "X-Requested-With": "fetch" },
        body: JSON.stringify({ value: get() }),
      };
      return root.fetch(url, init).then(function (r) { return { ok: r.ok }; }, function () { return { ok: false }; });
    }
    return {
      save: function () {
        clearTimeout(timer);
        return new Promise(function (resolve) {
          timer = setTimeout(function () { put().then(resolve); }, opts.delay == null ? 400 : opts.delay);
        });
      },
      now: put,
    };
  };

  // ---- toast: success stays until the next click; errors are never toasts -----------------
  var LEVELS = { success: "success", info: "info", warning: "warning", error: "danger", danger: "danger" };
  function toastStack() {
    var node = doc.querySelector(".toast-stack");
    if (!node) {
      node = doc.createElement("div");
      node.className = "toast-stack";
      node.setAttribute("role", "status");
      node.setAttribute("aria-live", "polite");
      doc.body.appendChild(node);
    }
    return node;
  }
  function dismiss(node) {
    node.classList.add("toast-leaving");
    root.setTimeout(function () { node.remove(); }, 200);
  }
  // rcj.toast(message, {level, undo: fn, timeout}). A success toast waits for the next click
  // anywhere (FE-12d). Error levels never become a toast: they open the info dialog.
  rcj.toast = function (message, options) {
    options = options || {};
    var level = LEVELS[options.level] || LEVELS.info;
    if (level === "danger" && rcj.dialog && rcj.dialog.info) {
      rcj.dialog.info({ title: "That did not work", body: String(message), action: "OK" });
      return null;
    }
    var node = doc.createElement("div");
    node.className = "toast-item alert alert-" + level;
    node.appendChild(doc.createTextNode(message));
    if (typeof options.undo === "function") {
      var button = doc.createElement("button");
      button.type = "button";
      button.className = "btn btn-sm btn-link p-0 ms-2 toast-undo";
      button.textContent = "Undo";
      button.addEventListener("click", function (event) {
        event.stopPropagation();
        dismiss(node);
        options.undo();
      });
      node.appendChild(doc.createTextNode(" · "));
      node.appendChild(button);
    }
    node.addEventListener("click", function () { dismiss(node); });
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
  root.rcjToast = rcj.toast; // the name every existing caller uses

  root.rcj = rcj;
  if (typeof module !== "undefined" && module.exports) module.exports = rcj;
})(typeof window !== "undefined" ? window : globalThis);
