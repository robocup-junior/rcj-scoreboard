// The rule graph editor's pop-ups (templates/rescue/rule_set_editor.html). Opens the server's form
// fragment (node_form / link_form) in #rg-dialog when RuleGraph emits "open", posts the typed values
// with "apply" and puts the answer into the draft through RuleGraph.update. In a node pop-up,
// "Connect to…" wires an output port to a legal input (and the reverse) without a mouse, and each
// wire can be opened or disconnected. The server decides every rule; this reads and shows.
// Hooks it reads are documented in templates/rescue/_graph_node_form.html and _graph_field.html.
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
    var mine = ++ticket;
    var values = target.kind === "node" ? { node: target.id } : { link: target.id };
    RG.post(target.kind + "_form", values).then(function (html) {
      if (mine !== ticket) return;
      current = { kind: target.kind, id: target.id };
      body.innerHTML = html;
      if (!dialog.open) dialog.showModal();
      initPicklists(body);
      applyVisibility();
      focusFirst(target.field);
    }).catch(function (error) {
      if (mine === ticket && window.rcj && window.rcj.dialog) {
        window.rcj.dialog.info({ title: "That did not work", body: error.message, action: "OK" });
      }
    });
  });

  dialog.addEventListener("close", function () {
    var back = current && document.getElementById("rg-" + current.kind + "-" + current.id);
    current = null;
    body.textContent = "";
    (back || canvas).focus();
  });

  function closeDialog() { if (dialog.open) dialog.close(); }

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

  function readCell(cell) {
    if (cell.dataset.kind === "select") return ticked(cell);
    return cell.querySelector("input").value;
  }

  function readField(wrap) {
    var kind = wrap.dataset.kind;
    if (kind === "tick") return wrap.querySelector('input[type="checkbox"]').checked;
    if (kind === "select") return ticked(wrap);
    if (kind === "rows") {
      return Array.prototype.map.call(wrap.querySelectorAll("[data-row]"), function (row) {
        var out = {};
        Array.prototype.forEach.call(row.querySelectorAll("[data-col]"), function (cell) {
          out[cell.dataset.col] = readCell(cell);
        });
        return out;
      });
    }
    return wrap.querySelector("input").value;
  }

  function readValues(root) {
    var out = {};
    Array.prototype.forEach.call(root.querySelectorAll("[data-field]"), function (wrap) {
      out[wrap.dataset.field] = readField(wrap);
    });
    return out;
  }

  // Fields with data-show-field hide and show with no round trip (the server skips hidden ones).
  function applyVisibility() {
    var root = form();
    if (!root) return;
    Array.prototype.forEach.call(root.querySelectorAll("[data-show-field]"), function (wrap) {
      var source = root.querySelector('[data-field="' + wrap.dataset.showField + '"]');
      if (!source) return;
      var shown = JSON.parse(wrap.dataset.showValues || "[]");
      var value = readField(source);
      wrap.hidden = !shown.some(function (x) { return String(x) === String(value); });
    });
  }

  dialog.addEventListener("change", applyVisibility);
  dialog.addEventListener("picklist:change", applyVisibility);

  // ---- errors under their fields -----------------------------------------------------------
  function clearErrors(root) {
    Array.prototype.forEach.call(root.querySelectorAll("[data-field-error].rg-js-error"), function (e) { e.remove(); });
    Array.prototype.forEach.call(root.querySelectorAll(".rg-js-alert"), function (e) { e.remove(); });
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
    RG.post("apply", values).then(function (result) {
      clearErrors(root);
      Array.prototype.forEach.call(root.querySelectorAll(".rg-invalid"), function (e) { e.classList.remove("rg-invalid"); });
      if (!result.ok) {
        showErrors(root, result.errors || {});
        return;
      }
      RG.update(function (graph) {
        var list = isNode ? graph.nodes : graph.links;
        for (var i = 0; i < list.length; i += 1) {
          if (list[i].id === id) list[i] = result.item;
        }
      });
      closeDialog();
    }).catch(function (error) {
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
    confirmRemove(button, "Remove “" + name + "”" + (gone ? " and its " + gone + " link" + (gone === 1 ? "" : "s") : "") + "?",
      "Remove node", function () {
        RG.update(function (graph) {
          graph.nodes = graph.nodes.filter(function (n) { return n.id !== id; });
          graph.links = graph.links.filter(function (l) { return l.from.node !== id && l.to.node !== id; });
        });
        RG.select(null);
        current = null;
      });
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

  function addRow(wrap) {
    var rows = wrap.querySelector("[data-rows]");
    var next = Number(rows.dataset.next || rows.querySelectorAll("[data-row]").length);
    rows.dataset.next = next + 1;
    var html = wrap.querySelector("template[data-row-template]").innerHTML.replace(/__i__/g, next);
    rows.insertAdjacentHTML("beforeend", html);
    var row = rows.lastElementChild;
    initPicklists(row);
    var input = row.querySelector("input, button");
    if (input) input.focus();
  }

  function portType(nodeId, portId) {
    var ports = RG.state.ports[nodeId] || [];
    for (var i = 0; i < ports.length; i += 1) if (ports[i].id === portId) return ports[i].type;
    return "";
  }

  // Swap in the server's connections section after the draft changed, keeping what is typed above it.
  function refreshConnections(focusHeading) {
    var root = form();
    if (!root || root.dataset.kind !== "node") return Promise.resolve();
    var mine = ticket;
    return RG.post("node_form", { node: root.dataset.node }).then(function (html) {
      if (mine !== ticket) return;
      var fresh = new DOMParser().parseFromString(html, "text/html").querySelector("[data-connections]");
      var old = root.querySelector("[data-connections]");
      if (!fresh || !old) return;
      old.replaceWith(fresh);
      initPicklists(fresh);
      var heading = fresh.querySelector("h3");
      if (focusHeading && heading) {
        heading.tabIndex = -1;
        heading.focus();
      }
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
        return refreshConnections(true);
      }).catch(function (error) {
        message.textContent = error.message;
      });
  }

  dialog.addEventListener("click", function (event) {
    var root = form();
    var button = event.target.closest("button");
    if (!root || !button) return;
    var d = button.dataset;
    if (button.hasAttribute("data-rg-close")) closeDialog();
    else if ("rgRemoveNode" in d) removeNode(d.rgRemoveNode, button);
    else if ("rgRemoveLink" in d) removeLink(d.rgRemoveLink, button);
    else if ("rgConnect" in d) connect(button, root);
    else if ("rgUnlink" in d) {
      RG.update(function (graph) {
        graph.links = graph.links.filter(function (l) { return l.id !== d.rgUnlink; });
      });
      say("Disconnected.");
      refreshConnections(true);
    } else if ("rgOpenLink" in d) {
      var id = d.rgOpenLink;
      closeDialog();
      RG.open("link", id);
    } else if ("rowsAdd" in d) addRow(button.closest("[data-field]"));
    else if ("rowsRemove" in d) {
      var row = button.closest("[data-row]");
      var wrap = row.closest("[data-field]");
      row.remove();
      wrap.querySelector("[data-rows-add]").focus();
    }
  });
})();
