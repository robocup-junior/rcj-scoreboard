// The rule graph editor's pop-ups (templates/rescue/rule_set_editor.html). Opens the server's form
// fragment (node_form / link_form) in #rg-dialog when RuleGraph emits "open", posts the typed values
// with "apply" and puts the answer into the draft through RuleGraph.update. A node's pop-up holds its settings
// only. Its Connect pop-up (RuleGraph.open(..., "connect"), the toolbar's Connect button) wires an output port
// to a legal input (and the reverse) without a mouse. The server decides every rule; this reads and shows.
// Hooks it reads are documented in templates/rule_graph/_graph_node_form.html, _graph_connect_form.html and
// _graph_field.html.
(function () {
  "use strict";
  var RG = window.RuleGraph;
  var dialog = document.querySelector("[data-rg-dialog]");
  if (!RG || !dialog) return;

  var body = document.createElement("div");
  var status = document.createElement("p");
  status.className = "visually-hidden";
  status.setAttribute("role", "status");
  dialog.appendChild(status);
  dialog.appendChild(body);

  var ticket = 0;
  var current = null; // {kind, id}: what the open pop-up edits; focus goes back to its element
  var shown = 0; // the ticket of the pop-up on screen; a newer ticket is a pop-up on its way
  var opened = {}; // "node:id" / "link:id" -> the ticket of the latest pop-up opened for it
  var canvas = document.querySelector("[data-rg-canvas]");

  function form() { return body.querySelector("form[data-graph-form]"); }

  function say(text) {
    status.textContent = "";
    window.setTimeout(function () { status.textContent = text; }, 30);
  }

  function initPicklists(root) {
    if (window.RCJPickList) window.RCJPickList.init(root);
  }

  // ---- open and close ------------------------------------------------------------------------
  RG.on("open", function (target) {
    if (target.kind !== "node" && target.kind !== "link") return;
    // the server builds no pop-up for a page that says it is read only (an archived tournament)
    if (canvas && canvas.hasAttribute("data-rg-readonly")) {
      if (RG.say) RG.say("This is read only: nothing can be changed.", true);
      return;
    }
    var mine = ++ticket;
    opened[target.kind + ":" + target.id] = mine;
    var values = target.kind === "node" ? { node: target.id, mode: target.mode || "" } : { link: target.id };
    RG.post(target.kind + "_form", values).then(function (html) {
      if (mine !== ticket) return;
      current = { kind: target.kind, id: target.id };
      shown = mine;
      fill(html, target.field);
    }).catch(function (error) {
      if (mine === ticket && window.rcj && window.rcj.dialog) {
        window.rcj.dialog.info({ title: "That did not work", body: error.message, action: "OK" });
      }
    });
  });

  function fill(html, field) {
    body.innerHTML = html;
    var slot = body.querySelector("[data-rg-help-slot]");
    var tip = slot && RG.helpTip ? RG.helpTip(slot.dataset.rgHelpSlot) : null;
    if (slot && tip) slot.replaceWith(tip);
    if (!dialog.open) dialog.showModal();
    initPicklists(body);
    applyVisibility();
    focusFirst(field);
  }

  // A field marked data-refresh (a page's field that changes what the others offer: the Flow tab's action, source
  // and target) has the server draw the node's form again from what is typed so far.
  dialog.addEventListener("picklist:change", function (event) {
    var wrap = event.target.closest("[data-refresh]");
    var root = form();
    if (!wrap || !root || root.dataset.kind !== "node") return;
    redraw(root, wrap.dataset.field);
  });

  function redraw(root, field) {
    var mine = ticket, sent = readValues(root);
    RG.post("node_form", { node: root.dataset.node, values: sent }).then(function (html) {
      if (mine !== ticket || form() !== root || root.hasAttribute("data-applying")) return;
      // something was chosen while this was on its way: the answer would put it back
      if (JSON.stringify(readValues(root)) !== JSON.stringify(sent)) redraw(root, field);
      else fill(html, field);
    }).catch(function (error) {
      showErrors(root, { "": error.message });
    });
  }

  // Forget the pop-up; focus goes back to its element (``restore``), unless it is wanted elsewhere.
  function release(restore) {
    var back = current && document.getElementById("rg-" + current.kind + "-" + current.id);
    current = null;
    body.textContent = "";
    if (restore) (back || canvas).focus();
  }

  // The ``close`` event comes a frame after the dialog hides (Escape, or close()): by then a newer pop-up
  // may be open or on its way, or focus may have moved. Only then is nothing of the user's to override.
  dialog.addEventListener("close", function () {
    if (dialog.open || current === null) return; // reopened, or closeDialog() already did it
    var active = document.activeElement;
    var free = !active || active === document.body || dialog.contains(active);
    release(shown === ticket && free);
  });

  function closeDialog(restore) {
    if (!dialog.open) return;
    dialog.close();
    release(restore !== false && shown === ticket);
  }

  function focusFirst(fieldKey) {
    var root = form();
    if (!root) return;
    var target = null;
    var bad = root.querySelector("[data-field] [data-field-error]");
    var wanted = fieldKey && root.querySelector('[data-field="' + fieldKey + '"]');
    var wrap = (bad && bad.closest("[data-field]")) || wanted ||
      root.querySelector('[data-field="label"]') || root.querySelector("[data-field]:not([hidden])");
    if (wrap) target = wrap.querySelector("input, button");
    (target || root.querySelector("#rg-popup-title")).focus();
  }

  // ---- reading the form --------------------------------------------------------------------
  function ticked(root) {
    var radio = root.querySelector('input[type="radio"]:checked');
    return radio ? radio.value : "";
  }

  // A rows field or cell: [data-rows] holds its own [data-row]s, each a cell ([data-col]) per column; a cell may
  // hold rows of its own. A hidden cell (data-show-field not met) is not read.
  function readRows(container) {
    var rows = container.querySelector("[data-rows]");
    return Array.prototype.filter.call(rows.children, function (row) { return row.hasAttribute("data-row"); })
      .map(function (row) {
        var out = {};
        Array.prototype.forEach.call(row.children, function (cell) {
          if (cell.hasAttribute("data-col") && !cell.hidden) out[cell.dataset.col] = readCell(cell);
        });
        return out;
      });
  }

  function readCell(cell) {
    if (cell.dataset.kind === "select") return ticked(cell);
    if (cell.dataset.kind === "rows") return readRows(cell);
    return cell.querySelector("input").value;
  }

  function readField(wrap) {
    var kind = wrap.dataset.kind;
    if (kind === "tick") return wrap.querySelector('input[type="checkbox"]').checked;
    if (kind === "select") return ticked(wrap);
    if (kind === "rows") return readRows(wrap);
    return wrap.querySelector("input").value;
  }

  function readValues(root) {
    var out = {};
    Array.prototype.forEach.call(root.querySelectorAll("[data-field]"), function (wrap) {
      out[wrap.dataset.field] = readField(wrap);
    });
    return out;
  }

  // Row cells with data-show-field hide and show with no round trip (the server skips hidden ones). A
  // cell looks at the cell of its own row.
  function applyVisibility() {
    var root = form();
    if (!root) return;
    Array.prototype.forEach.call(root.querySelectorAll("[data-show-field]"), function (wrap) {
      var row = wrap.closest("[data-row]");
      var source = Array.prototype.filter.call(row.children, function (c) { return c.dataset.col === wrap.dataset.showField; })[0];
      if (!source) return;
      var shown = JSON.parse(wrap.dataset.showValues || "[]");
      var value = readCell(source);
      wrap.hidden = !shown.some(function (x) { return String(x) === String(value); });
    });
  }

  dialog.addEventListener("change", applyVisibility);
  dialog.addEventListener("picklist:change", applyVisibility);

  // ---- errors under their fields -----------------------------------------------------------
  function clearErrors(root) {
    // Every note and mark, the server-drawn ones too, so a fixed field shows nothing stale.
    var each = function (selector, fn) { Array.prototype.forEach.call(root.querySelectorAll(selector), fn); };
    each("[data-field-error], .rg-js-alert", function (e) { e.remove(); });
    each("[aria-invalid]", function (e) {
      e.removeAttribute("aria-invalid");
      e.removeAttribute("aria-describedby");
    });
    each(".is-invalid, .rg-invalid", function (e) { e.classList.remove("is-invalid", "rg-invalid"); });
  }

  function showErrors(root, errors) {
    var first = null;
    Object.keys(errors).forEach(function (key) {
      var wrap = root.querySelector('[data-field="' + key + '"]');
      var note = document.createElement("div");
      note.className = "invalid-feedback d-block rg-js-error";
      note.setAttribute("data-field-error", "");
      note.textContent = errors[key];
      if (!wrap) {
        note.className = "alert alert-danger rg-js-alert";
        note.setAttribute("role", "alert");
        root.querySelector("h2").insertAdjacentElement("afterend", note);
        first = first || root.querySelector("#rg-popup-title");
        return;
      }
      note.id = "rg-err-" + key;
      wrap.appendChild(note);
      wrap.classList.add("rg-invalid");
      var input = wrap.querySelector("input, button");
      if (input) {
        input.setAttribute("aria-invalid", "true");
        input.setAttribute("aria-describedby", note.id);
      }
      first = first || input;
    });
    if (first) first.focus();
  }

  // ---- apply -------------------------------------------------------------------------------
  dialog.addEventListener("submit", function (event) {
    var root = event.target.closest("form[data-graph-form]");
    if (!root) return;
    event.preventDefault();
    var isNode = root.dataset.kind === "node";
    var id = isNode ? root.dataset.node : root.dataset.link;
    var values = { values: readValues(root) };
    values[isNode ? "node" : "link"] = id;
    var key = (isNode ? "node:" : "link:") + id;
    root.setAttribute("data-applying", ""); // a redraw of this form still on its way is stale now
    var token = shown; // the pop-up this Apply came from
    RG.post("apply", values).then(function (result) {
      // A pop-up of the same item opened since is editing from the draft: this late answer is stale.
      if ((opened[key] || 0) > token) return;
      var onScreen = root.isConnected; // else the user closed this pop-up
      clearErrors(root);
      if (!result.ok) {
        root.removeAttribute("data-applying");
        showErrors(root, result.errors || {});
        return;
      }
      var gone = result.removed_links || [];
      RG.update(function (graph) {
        var list = isNode ? graph.nodes : graph.links;
        for (var i = 0; i < list.length; i += 1) {
          if (list[i].id === id) list[i] = result.item;
        }
        if (gone.length) graph.links = graph.links.filter(function (l) { return gone.indexOf(l.id) === -1; });
      });
      if (result.notes && result.notes.length) {
        var text = result.notes.join(" ");
        RG.say(text);
        if (window.rcjToast) window.rcjToast(text, { level: "warning" });
      }
      if (onScreen) closeDialog();
    }).catch(function (error) {
      root.removeAttribute("data-applying");
      showErrors(root, { "": error.message });
    });
  });

  // ---- buttons inside the pop-up -------------------------------------------------------------
  function confirmRemove(button, message, label, action) {
    var go = function () { action(); closeDialog(); canvas.focus(); };
    if (window.rcjConfirm) window.rcjConfirm(message, go, label, { danger: true, anchor: button });
    else go();
  }

  function removeNode(id, button) {
    var node = RG.state.graph.nodes.filter(function (n) { return n.id === id; })[0];
    var gone = RG.state.graph.links.filter(function (l) { return l.from.node === id || l.to.node === id; }).length;
    var name = (node && node.label) || id;
    var remove = function () {
      RG.update(function (graph) {
        graph.nodes = graph.nodes.filter(function (n) { return n.id !== id; });
        graph.links = graph.links.filter(function (l) { return l.from.node !== id && l.to.node !== id; });
      });
      RG.select(null);
      current = null;
    };
    if (RG.confirmRemove) { // the page decides what Remove asks (as for Delete on the canvas)
      RG.confirmRemove([id], function () { remove(); closeDialog(); canvas.focus(); });
      return;
    }
    confirmRemove(button, "Remove “" + name + "”" + (gone ? " and its " + gone + " link" + (gone === 1 ? "" : "s") : "") + "?",
      "Remove node", remove);
  }

  function removeLink(id, button) {
    confirmRemove(button, "Remove this link?", "Remove link", function () {
      RG.update(function (graph) {
        graph.links = graph.links.filter(function (l) { return l.id !== id; });
      });
      RG.select(null);
      current = null;
    });
  }

  function addRow(button) {
    var holder = button.parentElement; // the field or cell the Add row button belongs to
    var rows = holder.querySelector(":scope > .table-wrap [data-rows]");
    var next = Number(rows.dataset.next || rows.children.length);
    rows.dataset.next = next + 1;
    var html = holder.querySelector(":scope > template[data-row-template]").innerHTML.split(rows.dataset.token).join(next);
    rows.insertAdjacentHTML("beforeend", html);
    var row = rows.lastElementChild;
    initPicklists(row);
    applyVisibility();
    var input = row.querySelector("input, button");
    if (input) input.focus();
  }

  function portType(nodeId, portId) {
    var ports = RG.state.ports[nodeId] || [];
    for (var i = 0; i < ports.length; i += 1) if (ports[i].id === portId) return ports[i].type;
    return "";
  }

  // Swap in the server's connections section after the draft changed, keeping what is typed above it.
  function refreshConnections(used) {
    var root = form();
    if (!root || root.dataset.kind !== "node") return Promise.resolve();
    var mine = ticket;
    return RG.post("node_form", { node: root.dataset.node, mode: "connect" }).then(function (html) {
      if (mine !== ticket) return;
      var fresh = new DOMParser().parseFromString(html, "text/html").querySelector("[data-connections]");
      var old = root.querySelector("[data-connections]");
      if (!fresh || !old) return;
      var key = function (block) { return block.dataset.direction + "/" + block.dataset.port; };
      var order = Array.prototype.map.call(old.querySelectorAll("[data-connect-block]"), key);
      old.replaceWith(fresh);
      initPicklists(fresh);
      // Focus goes back to the pick list just used, or to the next one still there.
      var later = order.slice(Math.max(0, order.indexOf(used)));
      var again = Array.prototype.filter.call(fresh.querySelectorAll("[data-connect-block]"), function (block) {
        return later.indexOf(key(block)) !== -1;
      })[0] || fresh.querySelector("[data-connect-block]");
      (again ? again.querySelector("button") : root.querySelector("[data-rg-close]")).focus();
    });
  }

  function connect(button, root) {
    var block = button.closest("[data-connect-block]");
    var radio = block.querySelector('input[type="radio"]:checked');
    var message = block.querySelector(".rg-js-reason");
    if (!message) {
      message = document.createElement("div");
      message.className = "invalid-feedback d-block rg-js-reason";
      message.setAttribute("role", "alert");
      block.appendChild(message);
    }
    message.textContent = "";
    if (!radio || !radio.value) {
      message.textContent = "Choose what to connect to first.";
      return;
    }
    var at = radio.value.lastIndexOf("/");
    var other = { node: radio.value.slice(0, at), port: radio.value.slice(at + 1) };
    var mine = { node: root.dataset.node, port: button.dataset.port };
    var from = button.dataset.rgConnect === "to" ? mine : other;
    var to = from === mine ? other : mine;
    RG.post("connect", { from_node: from.node, from_port: from.port, to_node: to.node, to_port: to.port })
      .then(function (result) {
        if (!result.ok) {
          message.textContent = result.reason || "That wire is not allowed.";
          return;
        }
        RG.update(function (graph) {
          graph.links.push({
            id: RG.newId("l"),
            type: portType(from.node, from.port),
            from: from,
            to: to,
          });
        });
        say("Connected.");
        return refreshConnections(button.dataset.rgConnect + "/" + button.dataset.port);
      }).catch(function (error) {
        message.textContent = error.message;
      });
  }

  document.querySelector("[data-rg-editor]").addEventListener("click", function (event) {
    var button = event.target.closest("[data-rg-problems] [data-rg-remove-link]");
    if (button) removeLink(button.dataset.rgRemoveLink, button);
  });

  dialog.addEventListener("click", function (event) {
    var root = form();
    var button = event.target.closest("button");
    if (!root || !button) return;
    var d = button.dataset;
    if (button.hasAttribute("data-rg-close")) closeDialog();
    else if ("rgRemoveNode" in d) removeNode(d.rgRemoveNode, button);
    else if ("rgRemoveLink" in d) removeLink(d.rgRemoveLink, button);
    else if ("rgConnect" in d) connect(button, root);
    else if ("rowsAdd" in d) addRow(button);
    else if ("rowsRemove" in d) {
      var row = button.closest("[data-row]");
      var rows = row.parentElement;
      var add = rows.closest(".table-wrap").parentElement.querySelector(":scope > [data-rows-add]");
      if (!rows.dataset.next) rows.dataset.next = rows.children.length; // new rows never reuse an index
      row.remove();
      add.focus();
    }
  });
})();
