// The rule graph editor's client state (templates/rescue/rule_set_editor.html). Rule logic stays on
// the server: this keeps the draft graph in the hidden field, asks the server to check it after each
// change, and draws the problem list. Later scripts (canvas, pop-ups) build on window.RuleGraph:
//   RuleGraph.state            {graph, selection: {kind, id}, selected: [{kind, id}], problems, ports, rowNodes, summaries, typeLines}
//                              (selection is the last of selected: the item Enter opens)
//   RuleGraph.update(fn)       fn(graph) edits state.graph in place (or returns a new graph)
//   RuleGraph.on(name, fn)     events: "change" (graph), "problems" (state), "select" (selection),
//                              "open" ({kind, id, field, mode}: open the pop-up of that node or link; mode "connect": a node's Connect pop-up)
//   RuleGraph.select(kind, id, add, mode)  select a node or link (kind null clears), focus its element and pan it
//                              into view; add true toggles it in the selection instead of replacing it
//   RuleGraph.setSelection(items, mode)  select exactly these [{kind, id}] and focus the last. mode "quiet" leaves
//                              the view where it is, "page" also scrolls the page to the canvas, "nofocus" moves
//                              neither the focus nor the view
//   RuleGraph.open(kind, id, field, mode)  select it, then emit "open" (the pop-up opens on that event)
//   RuleGraph.post(action, data)  POST to the editor URL; resolves with the JSON or the HTML text
//   RuleGraph.findNode(graph, id)  the node with that id, or null;  RuleGraph.plural(n, word)  "3 nodes";  RuleGraph.DRAG_AFTER
//   RuleGraph.newId(prefix)    a fresh id, never one the draft or an earlier call has used; a page may set
//                              RuleGraph.makeId(prefix) to choose the id (it is used unless taken)
//   RuleGraph.load(graph)      show another graph on the same editor (a page that edits several): it is no edit,
//                              the selection is cleared, ports show at once from the palette and the server checks it;
//                              emits "load" (graph). RuleGraph.extra(), when set, returns more values
//                              (an object) that every RuleGraph.post sends
// DOM it finds: #rule-editor-form[data-rg-editor], #rg-graph, #rg-data, [data-rg-problems],
// #rg-problem-count, [data-rg-changes], and canvas elements #rg-node-<id> / #rg-link-<id>.
(function () {
  "use strict";
  var form = document.querySelector("form[data-rg-editor]");
  var field = document.getElementById("rg-graph");
  var dataEl = document.getElementById("rg-data");
  if (!form || !field || !dataEl) return;

  var CHECK_DELAY = 200;
  var CHANGE_LINES = 12;
  var data = JSON.parse(dataEl.textContent);
  var listeners = { change: [], problems: [], select: [], open: [], load: [] };
  var used = {};
  var timer = null;
  var sequence = 0;
  var submitting = false;
  var template = document.querySelector("[data-rg-problems-template]");
  var count = document.getElementById("rg-problem-count");
  var jump = document.querySelector("[data-rg-problems-jump]");
  var arrow = document.querySelector("[data-rg-jump-arrow]");
  var banner = form.querySelector("[data-rg-changes]");
  var bannerList = form.querySelector("[data-rg-changes-list]");

  var RG = {
    state: {
      graph: parse(field.value),
      selection: { kind: null, id: "" },
      selected: [],
      problems: data.problems || [],
      ports: data.ports || {},
      rowNodes: data.rowNodes || [], // the nodes whose output is a value per row: their links are Rows
      summaries: data.summaries || {},
      typeLines: data.typeLines || {},
    },
    palette: data.palette || { groups: [], types: {}, linkTypes: {} },
    hint: data.hint || "", // the line under the canvas until something is said: a page that has no Connect pop-up says so
    DRAG_AFTER: 4, // px a pointer moves before a press becomes a drag
    findNode: function (graph, id) {
      for (var i = 0; i < graph.nodes.length; i += 1) if (graph.nodes[i].id === id) return graph.nodes[i];
      return null;
    },
    plural: function (n, word) {
      return n + " " + word + (n === 1 ? "" : "s");
    },
  };
  window.RuleGraph = RG;

  function parse(text) {
    try {
      var graph = JSON.parse(text);
      if (graph && Array.isArray(graph.nodes) && Array.isArray(graph.links)) return graph;
    } catch (e) { /* the server renders the field, so this only guards a hand-edited page */ }
    return { nodes: [], links: [] };
  }

  function emit(name, payload) {
    listeners[name].forEach(function (fn) { fn(payload); });
  }

  RG.on = function (name, fn) {
    if (!listeners[name]) throw new Error("Unknown RuleGraph listener key: " + name);
    listeners[name].push(fn);
  };

  function remember(graph) {
    graph.nodes.concat(graph.links).forEach(function (item) { used[item.id] = true; });
  }
  remember(RG.state.graph);

  RG.newId = function (prefix) {
    var made = RG.makeId && RG.makeId(prefix);
    if (made && !used[made]) {
      used[made] = true;
      return made;
    }
    var n = 1;
    while (used[prefix + n]) n += 1;
    used[prefix + n] = true;
    return prefix + n;
  };

  function writeField() {
    field.value = JSON.stringify(RG.state.graph);
  }

  RG.update = function (mutator) {
    var result = mutator(RG.state.graph);
    if (result && typeof result === "object") RG.state.graph = result;
    remember(RG.state.graph);
    writeField();
    form.dataset.unsaved = "";
    emit("change", RG.state.graph);
    clearTimeout(timer);
    timer = setTimeout(check, CHECK_DELAY);
  };

  RG.load = function (graph) {
    var types = RG.palette.types || {};
    RG.state.graph = graph;
    remember(graph);
    writeField();
    RG.state.problems = [];
    RG.state.summaries = {};
    RG.state.typeLines = {};
    RG.state.ports = {};
    graph.nodes.forEach(function (n) {
      if (types[n.type] && types[n.type].ports) RG.state.ports[n.id] = JSON.parse(JSON.stringify(types[n.type].ports));
    });
    RG.state.selected = [];
    RG.state.selection = { kind: null, id: "" };
    emit("load", graph);
    emit("select", RG.state.selection);
    clearTimeout(timer);
    timer = setTimeout(check, 0);
  };

  RG.post = function (action, values) {
    var body = new URLSearchParams();
    body.set("action", action);
    body.set("graph", field.value);
    values = Object.assign({}, RG.extra ? RG.extra() : {}, values);
    Object.keys(values).forEach(function (key) {
      var value = values[key];
      body.set(key, typeof value === "object" ? JSON.stringify(value) : String(value));
    });
    var token = form.querySelector("[name=csrfmiddlewaretoken]");
    return fetch(form.dataset.rgEndpoint, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "X-CSRFToken": token ? token.value : "",
        "X-Requested-With": "XMLHttpRequest",
        Accept: "application/json, text/html",
      },
      body: body,
    }).then(function (response) {
      var json = (response.headers.get("Content-Type") || "").indexOf("json") !== -1;
      return (json ? response.json() : response.text()).then(function (payload) {
        if (response.ok) return payload;
        var error = new Error((payload && payload.error) || "The editor could not do that. Try again.");
        error.payload = payload;
        throw error;
      });
    });
  };

  // ---- live check -------------------------------------------------------------------------
  function check() {
    var mine = ++sequence;
    RG.post("check", {}).then(function (result) {
      if (mine !== sequence) return; // a newer edit is already being checked
      RG.state.problems = result.problems || [];
      RG.state.ports = result.ports || {};
      RG.state.rowNodes = result.row_nodes || [];
      RG.state.summaries = result.summaries || {};
      RG.state.typeLines = result.type_lines || {};
      renderProblems();
      renderChanges(result.changes || []);
      emit("problems", RG.state);
    }).catch(function (error) {
      if (mine === sequence) announce(error.message);
    });
  }

  function announce(text) {
    if (count) count.textContent = text;
  }

  // The Problems card exists only while there is a problem: the page renders it then, the script clones it from the
  // <template> when the first one appears, and hides it again when the last is fixed.
  function problemList(wanted) {
    var found = document.querySelector("[data-rg-problems]");
    if (!found && wanted && template) {
      template.parentNode.insertBefore(document.importNode(template.content, true), template);
      found = document.querySelector("[data-rg-problems]");
    }
    var card = document.getElementById("rg-problems-card");
    if (card) card.hidden = !wanted;
    return found;
  }

  function renderProblems() {
    var problems = RG.state.problems.slice().sort(function (a, b) {
      return (a.level !== "error") - (b.level !== "error");
    });
    var list = problemList(problems.length > 0);
    if (list) {
      list.textContent = "";
      problems.forEach(function (problem) {
        var item = document.createElement("li");
        item.className = "rg-problem is-" + problem.level;
        item.dataset.level = problem.level;
        if (problem.nodes && problem.nodes.length) {
          var button = document.createElement("button");
          button.type = "button";
          button.className = "btn btn-sm btn-link text-start";
          button.dataset.rgProblem = "";
          button.dataset.node = problem.nodes[0];
          if (problem.links && problem.links.length) button.dataset.link = problem.links[0];
          if (problem.field) button.dataset.field = problem.field;
          button.textContent = problem.message;
          item.appendChild(button);
        } else {
          item.textContent = problem.message;
        }
        // A missing port leaves no wire on the canvas to select and remove.
        if (problem.code === "port-missing") {
          var remove = document.createElement("button");
          remove.type = "button";
          remove.className = "btn btn-sm btn-outline-danger ms-2";
          remove.dataset.rgRemoveLink = problem.links[0];
          remove.textContent = "Remove link";
          item.appendChild(remove);
        }
        list.appendChild(item);
      });
    }
    announce(problems.length ? problems.length + " problem" + (problems.length === 1 ? "" : "s") : "No problems");
    if (jump) jump.disabled = !problems.length;
    if (arrow) arrow.hidden = !problems.length;
  }

  function renderChanges(changes) {
    if (!banner || !bannerList) return;
    bannerList.textContent = "";
    changes.slice(0, CHANGE_LINES).forEach(function (text) {
      var item = document.createElement("li");
      item.textContent = text;
      bannerList.appendChild(item);
    });
    if (changes.length > CHANGE_LINES) {
      var more = document.createElement("li");
      more.textContent = "and " + (changes.length - CHANGE_LINES) + " more.";
      bannerList.appendChild(more);
    }
    banner.hidden = !changes.length;
    // Moving a node is not a change: the guard follows what the server counts.
    if (changes.length) form.dataset.unsaved = "";
    else delete form.dataset.unsaved;
  }

  // ---- selection and the problem list ------------------------------------------------------
  RG.setSelection = function (items, mode) {
    RG.state.selected = items;
    var last = items[items.length - 1];
    RG.state.selection = last ? { kind: last.kind, id: last.id } : { kind: null, id: "" };
    emit("select", RG.state.selection);
    if (!last) return;
    var element = document.getElementById("rg-" + last.kind + "-" + last.id);
    if (!element) return;
    if (mode === "nofocus") return; // focus is on its way elsewhere
    element.focus({ preventScroll: true }); // the canvas never scrolls: the view pans instead
    if (mode !== "quiet" && RG.view) RG.view.reveal(element, mode === "page");
  };

  RG.select = function (kind, id, add, mode) {
    var chosen = RG.state.selected;
    if (!kind) chosen = [];
    else if (add) {
      var rest = chosen.filter(function (item) { return item.kind !== kind || item.id !== id; });
      chosen = rest.length === chosen.length ? chosen.concat({ kind: kind, id: id }) : rest;
    } else chosen = [{ kind: kind, id: id }];
    RG.setSelection(chosen, mode);
  };

  RG.open = function (kind, id, field, mode) {
    RG.select(kind, id);
    emit("open", { kind: kind, id: id, field: field || "", mode: mode || "" });
  };

  function pick(button, byKeyboard) {
    var link = button.dataset.link || button.dataset.rgLink || "";
    var node = button.dataset.node || button.dataset.rgNode || "";
    var kind = node ? "node" : "link";
    var id = node || link;
    // Enter on a button clicks it with detail 0: that is the "open its pop-up" path.
    if (byKeyboard) RG.open(kind, id, button.dataset.field || button.dataset.rgField || "");
    else RG.select(kind, id, false, "page");
  }

  // Any [data-rg-problem] button in the form selects its node: the Problems list's, the League parts card's.
  form.addEventListener("click", function (event) {
    var button = event.target.closest("[data-rg-problem]");
    if (button) pick(button, event.detail === 0);
  });
  var summary = document.getElementById("rg-not-saved");
  if (summary) {
    summary.addEventListener("click", function (event) {
      var link = event.target.closest("a[data-rg-node], a[data-rg-link]");
      if (!link) return;
      event.preventDefault();
      pick(link, true);
    });
  }

  // The toolbar's "N problems" button takes the keyboard to the Problems card under the canvas (when there is one).
  if (jump) {
    jump.addEventListener("click", function () {
      var list = document.querySelector("[data-rg-problems]");
      if (!list) return;
      list.focus({ preventScroll: true });
      list.scrollIntoView({ block: "nearest", behavior: "instant" });
    });
  }

  // ---- leaving with unsaved changes --------------------------------------------------------
  form.addEventListener("submit", function () { submitting = true; });
  // A form beside the graph's ([data-rg-aside], a library rule set's year): Save does not post it.
  var aside = document.querySelector("[data-rg-aside]");
  var asideSent = false;
  if (aside) aside.addEventListener("submit", function () { asideSent = true; });
  window.addEventListener("beforeunload", function (event) {
    // a page that keeps its own draft and Save ([data-rg-host-undo]) guards leaving itself
    var typed = aside && !asideSent && Array.from(aside.elements).some(function (el) {
      return el.type === "number" && el.value !== el.defaultValue;
    });
    if (!typed && (submitting || !("unsaved" in form.dataset) || form.querySelector("[data-rg-host-undo]"))) return;
    submitting = asideSent = false; // "Stay" keeps the page: the next submit is judged afresh
    event.preventDefault();
    event.returnValue = "";
  });
})();
