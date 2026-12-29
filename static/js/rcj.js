// rcj.js: the one shared front-end helper (FRONTEND-ARCHITECTURE section 2). One global, `rcj`.
// It holds what every interactive screen needs and nothing else: CSRF, the command contract
// (four answers), the store (data / ui / draft), escaping templates, keep-place and toasts.
// Components keep one IIFE per file and call into this; pure logic stays testable under node.
(function (root) {
  "use strict";
  if (root.rcj && root.rcj.ready) return; // idempotent: a second include changes nothing
  if (typeof module !== "undefined" && module.exports) require("./i18n.js");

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

  // ---- el / svg: DOM node builders --------------------------------------------------------
  function appendKids(node, list) {
    for (var i = 0; i < list.length; i++) {
      var c = list[i];
      if (c == null || c === false) continue;
      if (Array.isArray(c)) appendKids(node, c);
      else node.appendChild(c.nodeType ? c : doc.createTextNode(String(c)));
    }
  }
  rcj.el = function (tag, attrs) {
    var node = doc.createElement(tag);
    if (typeof attrs === "string") {
      if (attrs) node.className = attrs;
    } else if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        var v = attrs[k];
        if (v == null || v === false) return;
        if (k === "class") node.className = v;
        else if (k === "style") node.style.cssText = v;
        else if (k === "text") node.textContent = v;
        else if (k.slice(0, 2) === "on" && typeof v === "function") node.addEventListener(k.slice(2), v);
        else node.setAttribute(k, v === true ? "" : String(v));
      });
    }
    appendKids(node, Array.prototype.slice.call(arguments, 2));
    return node;
  };
  var SVG_NS = "http://www.w3.org/2000/svg";
  rcj.svg = function (name, attrs, parent, text) {
    var node = doc.createElementNS(SVG_NS, name);
    Object.keys(attrs || {}).forEach(function (k) {
      var v = attrs[k];
      if (v != null && v !== false) node.setAttribute(k, v === true ? "" : String(v));
    });
    if (text != null) node.textContent = text;
    if (parent) parent.appendChild(node);
    return node;
  };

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
    // A signed-out fetch (401 from core.sign_in): the sign-in page, back to this page afterwards.
    signIn: function (body) {
      root.location.assign(body.login_url + "?next=" + encodeURIComponent(root.location.pathname + root.location.search));
    },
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
          function () {
            return classify(response.status, {
              error: interpolate(
                gettext("The server answered %(status)s."), { status: response.status }, true
              ),
            });
          }
        );
      }, function () {
        return classify(0, {
          error: gettext("Could not reach the server. Nothing was changed; try again."),
        });
      })
      .then(function (answer) {
        answer.seq = seq;
        answer.key = key;
        answer.latest = !key || lastSent[key] === seq;
        // Only a read leaves: a refused write keeps the page and its draft, and says so.
        if (method === "GET" && answer.status === 401 && answer.body.login_url) rcj.api.signIn(answer.body);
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
  // options.onWarn(answer) -> Promise<truthy | {ok}>; default: rcj.dialog.warn when it is loaded.
  // options.token: the token of what the user saw, a value or fn(store.data); options.store: a rcj.store.
  // The four answers are handled here (FRONTEND-ARCHITECTURE 1.3, 1.5, 5) unless options.handle === false:
  //   ok     -> the answer's state goes into the store;
  //   stale  -> the state goes into the store, then an info dialog with the message and a new-tab link;
  //   error / archived -> an info dialog with the message.
  // The caller's form is never reloaded or re-rendered by this, so a draft stays. answer.handled is true
  // when a dialog was shown.
  function settle(answer, options) {
    if (options.handle === false) return answer;
    if (answer.state && options.store && (answer.ok || answer.stale)) options.store.applyState(answer.state);
    if (answer.ok || answer.cancelled || answer.needsConfirm) return answer;
    answer.handled = true;
    if (!rcj.dialog || !rcj.dialog.info) return answer;
    var body = answer.message || (answer.archived
      ? gettext("This tournament has been archived, so nothing can be changed.")
      : gettext("Nothing was changed."));
    return rcj.dialog.info({
      title: answer.stale ? gettext("Changed meanwhile")
        : answer.archived ? pgettext("dialog title", "Archived") : gettext("That did not work"),
      body: body,
      latest: answer.stale,
      action: answer.stale ? pgettext("button", "Close") : gettext("OK"),
    }).then(function () { return answer; });
  }
  rcj.command = function (url, body, options) {
    options = options || {};
    var rounds = options.rounds || 6;
    var confirm = {};
    function round(n) {
      if (n >= rounds) {
        return Promise.resolve(classify(409, {
          error: gettext("That kept asking for confirmation. Nothing was changed."),
        }));
      }
      var payload = Object.assign({}, body);
      var token = typeof options.token === "function" ? options.token(options.store ? options.store.data : undefined) : options.token;
      if (token !== undefined) payload.token = token;
      if (n > 0 || Object.keys(confirm).length) payload.confirm = confirm;
      return rcj.api.post(url, payload).then(function (answer) {
        if (!answer.needsConfirm) return answer;
        var ask = options.onWarn || (rcj.dialog && function (a) { return rcj.dialog.onWarn(a, options.warn); });
        if (!ask) return answer; // nobody to ask: the caller sees needsConfirm
        return Promise.resolve(ask(answer)).then(function (res) {
          var ok = res && typeof res === "object" ? res.ok : !!res;
          if (!ok) {
            var cancelled = classify(0, {});
            cancelled.kind = "cancelled"; cancelled.error = false; cancelled.cancelled = true;
            return cancelled;
          }
          confirm = mergeConfirm(confirm, confirmFrom(answer.body));
          return round(n + 1);
        });
      });
    }
    return round(0).then(function (answer) { return settle(answer, options); });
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
      // A state replaces `data` as a whole dataset (stale keys and deleted items go with it). A slice is
      // explicit: {slice: true, items: [...changed], removed: ["kind:id" | {kind, id}]} merges by kind and
      // id (ids repeat across kinds in one items[]); every other key of a slice is ignored. ui and draft
      // are never touched.
      applyState: function (state) {
        if (!state || typeof state !== "object") return;
        if (state.slice !== true) {
          store.data = state;
        } else {
          var keyOf = function (kind, id) { return (kind == null ? "" : kind) + ":" + id; };
          var gone = {};
          (state.removed || []).forEach(function (r) {
            gone[r && typeof r === "object" ? keyOf(r.kind, r.id) : typeof r === "string" && r.indexOf(":") >= 0 ? r : keyOf(null, r)] = true;
          });
          var items = (store.data.items || []).filter(function (it) { return !gone[keyOf(it.kind, it.id)]; });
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

  // ---- form: swap only the saved block; neighbouring drafts stay in the DOM ------------
  rcj.init = function (scope) {
    ["RCJPickList", "RCJAudienceTree"].forEach(function (key) {
      if (root[key] && root[key].init) root[key].init(scope);
    });
    if (doc) doc.dispatchEvent(new CustomEvent("rcj:fragment", { detail: { root: scope } }));
  };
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
    if (submitter) { submitter.disabled = true; submitter.textContent = gettext("Saving…"); }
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
        var accepted = await rcj.dialog.onWarn({ body: question, warnings: question.warnings || [] },
          {
            title: question.title,
            action: question.action || pgettext("button", "Save"),
            danger: !!question.danger,
          });
        if (!accepted.ok) return;
        data.set("confirm", JSON.stringify(confirmFrom(question)));
        if (round === 5) {
          await rcj.dialog.info({
            body: gettext("That kept asking for confirmation. Nothing was changed."),
          });
          return;
        }
      }
    } catch (e) {
      // Only transport failures fall back to a normal post; parsing/render failures never resubmit.
      delete form.dataset.rcjPending;
      if (submitter) { submitter.disabled = false; submitter.textContent = label; }
      if (root.RCJScrollKeep) root.RCJScrollKeep.save();
      if (submitter && submitter.name) {
        var hidden = doc.createElement("input"); hidden.type = "hidden"; hidden.name = submitter.name; hidden.value = submitter.value; form.appendChild(hidden);
      }
      HTMLFormElement.prototype.submit.call(form);
      return;
    } finally {
      delete form.dataset.rcjPending;
      if (submitter) { submitter.disabled = false; submitter.textContent = label; }
    }
    var location = answer.headers.get("X-Wizard-Location");
    if (answer.status === 204) {
      if (location) { if (root.RCJScrollKeep) root.RCJScrollKeep.save(location); root.location.assign(location); }
      return;
    }
    var destination = new URL(answer.url || root.location.href, root.location.href);
    if (destination.pathname !== root.location.pathname) {
      if (root.RCJScrollKeep) root.RCJScrollKeep.save(destination.href);
      root.location.assign(destination.href); return;
    }
    var parsed = new DOMParser().parseFromString(await answer.text(), "text/html");
    var replacement = selector ? parsed.querySelector(selector) : target.id ? parsed.getElementById(target.id) : null;
    if (!replacement) {
      await rcj.dialog.info({
        body: gettext("The saved page could not be displayed. Reload to see it."),
      });
      return;
    }
    parsed.querySelectorAll(".messages-wrap .alert").forEach(function (message) {
      var classes = message.classList;
      // A warning stays until clicked, like a success; only an error opens a dialog.
      var level = classes.contains("alert-danger") ? "error" : classes.contains("alert-warning") ? "warning" : "success";
      rcj.toast(message.textContent.trim(), { level: level, timeout: level === "warning" ? 0 : undefined });
    });
    target.replaceWith(replacement);
    rcj.init(replacement);
    doc.dispatchEvent(new CustomEvent("rcj:form-saved", { detail: { old: form, root: replacement } }));
    var focus = focusId && doc.getElementById(focusId);
    if (focus) focus.focus({ preventScroll: true });
    root.scrollTo(x, y);
  };
  if (doc && doc.addEventListener) doc.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form.matches("form[data-keep-place]") || event.defaultPrevented) return;
    event.preventDefault(); rcj.form(form, event.submitter);
  });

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

  // ---- local: this browser's memory (localStorage), never throws ----------------------------
  // key(prefix, id) is the one "per page + sport" rule: cards and sorted tables remember their
  // state under the page's path and ?sport=, so the same id on another page or sport is separate.
  rcj.local = {
    key: function (prefix, id) {
      var sport = new URLSearchParams(root.location.search).get("sport") || "";
      return prefix + ":" + root.location.pathname + "?sport=" + sport + ":" + id;
    },
    get: function (key) {
      try { return root.localStorage.getItem(key); } catch (e) { return null; } // storage blocked
    },
    set: function (key, value) {
      try { root.localStorage.setItem(key, String(value)); } catch (e) { /* storage blocked: not remembered */ }
    },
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
      rcj.dialog.info({
        title: gettext("That did not work"), body: String(message), action: gettext("OK"),
      });
      return null;
    }
    var node = doc.createElement("div");
    node.className = "toast-item alert alert-" + level;
    node.appendChild(doc.createTextNode(message));
    if (typeof options.undo === "function") {
      var button = doc.createElement("button");
      button.type = "button";
      button.className = "btn btn-sm btn-link p-0 ms-2 toast-undo";
      button.textContent = pgettext("button", "Undo");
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

  // ---- dialog: the one confirmation and warning dialog (FRONTEND-ARCHITECTURE 3.1) --------
  // Semi-modal: a scrim inside the frame (when there is one), the page behind still scrolls,
  // the dialog sits near the top or next to the clicked button. [Cancel] [Action]; the action
  // names the verb; danger is red and Enter does not run it. One dialog at a time.
  // The markup is the <template id="rcj-dialog-template"> of templates/_dialog.html. Without
  // it (or without a DOM) every question answers "no": nothing is ever done unasked.
  var MUTE_KEY = "rcj-dialog-mute";
  var MUTE_MS = 5 * 60 * 1000;
  function readMutes() {
    try { return JSON.parse(root.sessionStorage.getItem(MUTE_KEY) || "{}") || {}; } catch (e) { return {}; }
  }
  var dialog = { current: null };
  // "Don't warn about this for 5 minutes": per kind of warning, per browser tab (sessionStorage).
  dialog.isSuppressed = function (kind) {
    var until = readMutes()[kind];
    return !!kind && typeof until === "number" && until > Date.now();
  };
  dialog.mute = function (kind, ms) {
    var all = readMutes();
    all[kind] = Date.now() + (ms || MUTE_MS);
    try { root.sessionStorage.setItem(MUTE_KEY, JSON.stringify(all)); } catch (e) { /* private mode: no muting */ }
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

  // opts: title, body (text or array of paragraphs), lines (bullets), tone ("amber"|"red"|"info"),
  // action, cancel, danger, anchor, frame, ticks [{key,label,required}], select {label,options:[[v,t]]},
  // text {label,value,max} (one required line, answered in value),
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
    [].concat(opts.body || []).forEach(function (p) { body.appendChild(el("p", "rcj-dialog-p", p)); });
    if (opts.latest) {
      var latest = el("a", "alert-link", gettext("Open latest version in a new tab"));
      latest.href = window.location.href;
      latest.target = "_blank";
      latest.rel = "noopener";
      body.appendChild(latest);
    }
    body.hidden = !opts.latest && !(opts.body && [].concat(opts.body).length);
    var list = $("lines");
    (opts.lines || []).forEach(function (t) { list.appendChild(el("li", "", t)); });
    list.hidden = !(opts.lines && opts.lines.length);
    var box = $("box");
    if (tone) box.classList.add("rcj-tone-" + tone);
    box.hidden = body.hidden && list.hidden && !warnings.length;

    var muteBoxes = []; // [kind, checkbox]
    if (warnings.length) {
      var head = el("p", "rcj-dialog-head",
        warnings.length + (warnings.length === 1 ? " warning" : " warnings") // not translated
          + " (red: cannot both happen; amber: check it)"); // not translated
      box.insertBefore(head, box.firstChild);
      var wl = $("warnings");
      var seen = {};
      warnings.forEach(function (w) {
        var li = el("li", "rcj-warning rcj-warning-" + (w.level === "red" ? "red" : "amber"));
        li.appendChild(el("span", "rcj-dot", ""));
        li.appendChild(el("span", "rcj-warning-text", w.text));
        // The tick sits on that kind's own line; red kinds never offer it; one tick per kind.
        if (opts.suppressible !== false && w.kind && w.level !== "red" && !seen[w.kind]) {
          seen[w.kind] = true;
          var label = el("label", "rcj-mute");
          var cb = el("input", "form-check-input");
          cb.type = "checkbox";
          label.appendChild(cb);
          var mute = " Don't warn about this for 5 minutes"; // not translated
          label.appendChild(doc.createTextNode(mute));
          li.appendChild(label);
          muteBoxes.push([w.kind, cb]);
        }
        wl.appendChild(li);
      });
      wl.hidden = false;
    }

    var tickBoxes = {};
    var extras = $("extras");
    (opts.ticks || []).forEach(function (t) {
      var label = el("label", "rcj-tick");
      var cb = el("input", "form-check-input");
      cb.type = "checkbox";
      label.appendChild(cb);
      label.appendChild(doc.createTextNode(" " + t.label));
      extras.appendChild(label);
      tickBoxes[t.key] = { cb: cb, label: label, required: !!t.required };
    });
    var pick = null;
    if (opts.select) {
      // The house pick list (radio rows, picklist.js adds the search box); the first row is picked.
      var sl = el("div", "rcj-select");
      sl.appendChild(el("div", "form-label", opts.select.label));
      pick = el("div", "picklist");
      pick.setAttribute("data-picklist", "");
      pick.setAttribute("role", "radiogroup");
      pick.setAttribute("aria-label", opts.select.label);
      pick.style.setProperty("--pl-rows", "8");
      var rows = el("div", "pl-scroll");
      rows.setAttribute("data-pl-scroll", "");
      opts.select.options.forEach(function (o, i) {
        var row = el("div", "form-check pl-row");
        row.setAttribute("data-pl-row", "");
        var box = el("input", "form-check-input");
        box.type = "radio";
        box.name = "rcj-dialog-pick";
        box.value = o[0];
        box.id = "rcj-dialog-pick-" + i;
        box.checked = i === 0;
        var text = el("label", "form-check-label", o[1]);
        text.htmlFor = box.id;
        row.appendChild(box);
        row.appendChild(text);
        rows.appendChild(row);
      });
      pick.appendChild(rows);
      sl.appendChild(pick);
      extras.appendChild(sl);
      if (root.RCJPickList) root.RCJPickList.init(pick);
    }

    var line = null;
    if (opts.text) {
      var field = el("label", "rcj-select");
      field.appendChild(el("div", "form-label", opts.text.label));
      line = el("input", "form-control");
      line.type = "text";
      line.value = opts.text.value || "";
      if (opts.text.max) line.maxLength = opts.text.max;
      field.appendChild(line);
      extras.appendChild(field);
    }

    var action = $("action"), cancel = $("cancel");
    action.textContent = opts.action
      || (opts.single ? gettext("OK") : pgettext("button", "Continue"));
    action.className = "btn " + (danger ? "btn-danger" : "btn-primary");
    cancel.textContent = opts.cancel || pgettext("button", "Cancel");
    if (opts.single) cancel.hidden = true;
    if (opts.actionDisabled) action.disabled = true; // set before focus; accept() refuses it
    node.classList.toggle("rcj-danger", danger);

    // Where it goes: next to the clicked button, else near the top. The scrim covers the frame only.
    var frame = opts.frame || (opts.anchor && opts.anchor.closest ? opts.anchor.closest("[data-dialog-frame]") : null);
    var scrim = null;
    if (frame) {
      if (root.getComputedStyle && root.getComputedStyle(frame).position === "static") frame.style.position = "relative";
      scrim = el("div", "rcj-scrim");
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
        if (line && !line.value.trim()) { line.focus(); return; }
        if (missing) { // refused without the required tick
          missing.label.classList.add("rcj-need");
          missing.cb.focus();
          return;
        }
        var suppress = [];
        muteBoxes.forEach(function (m) { if (m[1].checked) { suppress.push(m[0]); dialog.mute(m[0]); } });
        var picked = pick && pick.querySelector("input:checked");
        finish({ ok: true, ticks: ticks, value: line ? line.value.trim() : picked ? picked.value : null, suppress: suppress });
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
      (line || (danger || action.disabled ? cancel : action)).focus({ preventScroll: true });
    });
  };
  dialog.confirm = function (opts) {
    return dialog.ask(opts).then(function (r) { return r.ok; });
  };
  // One list of warnings; resolves {ok, suppress}. The action text comes from the caller.
  dialog.warn = function (opts) {
    opts = Object.assign({ action: "Schedule it anyway" }, opts); // not translated
    if (!opts.title) {
      var n = (opts.warnings || []).length;
      opts.title = n + (n === 1 ? " warning" : " warnings"); // not translated
    }
    return dialog.ask(opts).then(function (r) { return { ok: r.ok, suppress: r.suppress, ticks: r.ticks }; });
  };
  // For a 400/403 message, a stale answer or an error: one button, never a toast.
  dialog.info = function (opts) {
    return dialog.ask(Object.assign({ single: true, tone: "info" }, opts)).then(function () {});
  };
  // The default asker of rcj.command: confirm at once when every kind is muted amber, else ask.
  dialog.onWarn = function (answer, options) {
    if (dialog.allSuppressed(answer.warnings)) return Promise.resolve({ ok: true, suppress: [] });
    return dialog.warn(Object.assign({ warnings: answer.warnings }, options));
  };
  rcj.dialog = dialog;

  root.rcj = rcj;
  if (typeof module !== "undefined" && module.exports) module.exports = rcj;
})(typeof window !== "undefined" ? window : globalThis);
