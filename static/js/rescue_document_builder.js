/**
 * Visual block/question builder for DocumentConfig, replacing the
 * v1 raw-JSON textarea with add/remove/reorder controls and per-type
 * fields -- mirrors the source CMS's Angular block/question editor
 * (rcj-rescue-cms-1/views/document/form_editor.pug) minus the pieces
 * that don't fit this codebase's established conventions: no i18n
 * (scoreboard is single-language everywhere), no rich-text Quill editor
 * (plain text, matching every other form in this app), no color picker/
 * notifications/template-library sections (decorative, not structural).
 *
 * Keeps the exact same POST contract as before: a single
 * `name="blocks_json"` field carrying a JSON string, validated
 * server-side by rescue.documents.validate_blocks_shape via
 * RescueDocumentConfigForm.clean_blocks_json -- this file only changes
 * *how* that string gets authored, not what the server accepts.
 *
 * The survey editor (`templates/rescue/survey_builder.html`) reuses this
 * file: with `data-flat` on the builder root the page edits one flat list of
 * questions (the stored `Survey.questions` shape) as a single implicit block,
 * with no block cards, weights or "required" flag, and the posted JSON is
 * that flat list.
 *
 * State (`blocks`) is the single source of truth, seeded from the
 * config's current JSON, mutated in place by input listeners (no
 * re-render on every keystroke -- avoids focus loss) and re-rendered in
 * full only on structural changes (add/remove/reorder/type-change).
 */
(function () {
  "use strict";

  const root = document.querySelector("[data-block-builder]");
  if (!root) return;

  const blocksListEl = root.querySelector("[data-blocks-list]");
  const jsonFallbackEl = root.querySelector("[data-json-fallback]");
  const jsonTextarea = root.querySelector("[data-json-textarea]");
  const toggleBtn = root.querySelector("[data-toggle-json]");
  const addBlockBtn = root.querySelector("[data-add-block]");

  const blockTemplate = document.querySelector("template[data-block-template]");
  const questionTemplate = document.querySelector("template[data-question-template]");
  const optionTemplate = document.querySelector("template[data-option-template]");

  const flat = root.hasAttribute("data-flat");
  const noRequired = root.hasAttribute("data-no-required");
  const showDescriptions = root.hasAttribute("data-descriptions");
  let leagueOptions = [];
  const leagueEl = document.getElementById("league-options");
  if (leagueEl) {
    try {
      leagueOptions = JSON.parse(leagueEl.textContent);
    } catch (e) {
      leagueOptions = [];
    }
  }

  const FILE_TYPES = new Set(["picture", "movie", "pdf", "zip", "file"]);
  const importUrl = root.getAttribute("data-import-teams-url");

  function uid() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "id-" + Math.random().toString(36).slice(2) + Date.now().toString(36);
  }

  function newQuestion() {
    return { question_id: uid(), type: "input", title: "", description: "", required: false, teamvote_leagues: [] };
  }

  function newBlock() {
    return { block_id: uid(), title: "", weight: 1, questions: [] };
  }

  function normalizeQuestion(q) {
    return {
      question_id: q.question_id || uid(),
      type: q.type || "input",
      title: q.title || "",
      description: typeof q.description === "string" ? q.description : "",
      required: !!q.required,
      max_length: q.max_length ?? null,
      scale: q.scale && typeof q.scale === "object" ? { ...q.scale } : undefined,
      options: Array.isArray(q.options) ? q.options.map((o) => ({ ...o })) : undefined,
      max_choices: Number.isInteger(q.max_choices) && q.max_choices >= 1 ? q.max_choices : 1,
      exclude_own_team: q.exclude_own_team === undefined ? true : !!q.exclude_own_team,
      import: q.import && typeof q.import === "object" ? { ...q.import } : null,
      teamvote_leagues: Array.isArray(q.teamvote_leagues) ? q.teamvote_leagues.slice() : [],
    };
  }

  function normalizeBlocks(raw) {
    if (flat) {
      // The survey's flat question list is one implicit block.
      return [{ block_id: "main", title: "", weight: 1, questions: raw.map(normalizeQuestion) }];
    }
    return raw.map((b) => ({
      block_id: b.block_id || uid(),
      title: b.title || "",
      weight: b.weight === undefined || b.weight === null ? 1 : b.weight,
      questions: Array.isArray(b.questions) ? b.questions.map(normalizeQuestion) : [],
    }));
  }

  let blocks = [];
  try {
    const seed = JSON.parse(document.getElementById("blocks-data").textContent);
    if (Array.isArray(seed) && seed.length) {
      blocks = normalizeBlocks(seed);
    }
  } catch (e) {
    /* malformed existing JSON -- start from an empty builder rather than crash */
  }
  // Flat mode always has its one implicit block, also when the seed could not be read (V4-23).
  if (flat && !blocks.length) blocks = normalizeBlocks([]);

  // Tie each cloned label to the control next to it: the templates cannot carry a static
  // `for`, the ids must be unique per clone (V4-25).
  let labelSeq = 0;
  function linkLabels(node) {
    node.querySelectorAll("label").forEach((label) => {
      if (label.htmlFor || label.querySelector("input,select,textarea")) return;
      const next = label.nextElementSibling;
      const prev = label.previousElementSibling;
      const control = next && next.matches("input,select,textarea")
        ? next
        : prev && prev.matches("input[type=checkbox]") ? prev : null;
      if (!control) return;
      if (!control.id) control.id = "bld-" + (++labelSeq);
      label.htmlFor = control.id;
    });
  }

  // Swap arr[i] with its neighbour at i + delta (no-op at either end).
  function moveItem(arr, i, delta) {
    const j = i + delta;
    if (j < 0 || j >= arr.length) return;
    [arr[i], arr[j]] = [arr[j], arr[i]];
    render();
  }

  function renderOptions(question, optionsListEl) {
    optionsListEl.innerHTML = "";
    (question.options || []).forEach((option, oi) => {
      const node = optionTemplate.content.firstElementChild.cloneNode(true);
    linkLabels(node);
      const labelInput = node.querySelector("[data-option-label]");
      labelInput.value = option.label || "";
      labelInput.addEventListener("input", () => {
        option.label = labelInput.value;
      });
      node.querySelector('[data-move-option="-1"]').addEventListener("click", () => moveItem(question.options, oi, -1));
      node.querySelector('[data-move-option="1"]').addEventListener("click", () => moveItem(question.options, oi, 1));
      node.querySelector("[data-remove-option]").addEventListener("click", () => {
        question.options.splice(oi, 1);
        render();
      });
      optionsListEl.appendChild(node);
    });
  }

  // ---- The choice question and its "Import teams..." dialog (P-M12) -------------------------
  let teamsPromise = null;
  function loadTeams() {
    if (!importUrl) return Promise.reject(new Error("no import url"));
    if (!teamsPromise) {
      teamsPromise = fetch(importUrl, { headers: { Accept: "application/json" } })
        .then((r) => {
          if (!r.ok) throw new Error("The team list could not be loaded.");
          return r.json();
        })
        .catch((e) => {
          teamsPromise = null;
          throw e;
        });
    }
    return teamsPromise;
  }

  function el(tag, attrs, text) {
    const node = document.createElement(tag);
    Object.keys(attrs || {}).forEach((k) => {
      if (k === "class") node.className = attrs[k];
      else node.setAttribute(k, attrs[k]);
    });
    if (text !== undefined) node.textContent = text;
    return node;
  }

  /** A modal with a body and buttons; ``buttons`` are ``{label, cls, onClick(dialog)}``. */
  function openDialog(titleText, buttons, danger) {
    const dialog = el("dialog", { class: "team-import-dialog" + (danger ? " danger" : "") });
    const form = el("div", { class: "p-3", style: "min-width:min(40rem,90vw)" });
    form.appendChild(el("h2", { class: "h5" }, titleText));
    const body = el("div", { "data-dialog-body": "" });
    form.appendChild(body);
    const actions = el("div", { class: "d-flex gap-2 justify-content-end mt-3" });
    buttons.forEach((b) => {
      const button = el("button", { type: "button", class: "btn " + (b.cls || "btn-outline-secondary") }, b.label);
      button.addEventListener("click", () => {
        if (b.onClick && b.onClick(dialog) === false) return;
        dialog.close();
      });
      actions.appendChild(button);
    });
    form.appendChild(actions);
    dialog.appendChild(form);
    dialog.addEventListener("close", () => dialog.remove());
    document.body.appendChild(dialog);
    dialog.showModal();
    return { dialog, body };
  }

  function openImport(question, refresh, start) {
    const T = window.TeamImport;
    const state = {
      filter: start || { leagues: [], region: "", organization: "", name: "" },
      off: {},
      mode: "replace",
      data: null,
    };
    const ui = openDialog('Import teams into "' + (question.title || "this question") + '"', [
      { label: "Cancel" },
      {
        label: "Import teams",
        cls: "btn-primary",
        onClick: () => {
          if (!state.data) return false;
          const matched = T.matchTeams(state.data.teams, state.filter);
          const picked = matched.filter((t) => !state.off[t.id]);
          const result = T.applyImport(question.options || [], picked, state.mode);
          question.options = result.options;
          question.import = T.makeMeta(state.filter, matched, new Date(), result.added);
          refresh();
        },
      },
    ]);

    function draw() {
      const data = state.data;
      const matched = T.matchTeams(data.teams, state.filter);
      const on = matched.filter((t) => !state.off[t.id]);
      const body = ui.body;
      // Keep the typed text and focus while the list underneath changes.
      const focused = document.activeElement && document.activeElement.getAttribute("data-im");
      const pos = document.activeElement && document.activeElement.selectionStart;
      body.innerHTML = "";
      body.appendChild(el("div", { class: "muted" }, "Filter the tournament's teams, untick any you do not want, then import."));

      const leagueRow = el("div", { class: "my-2" });
      leagueRow.appendChild(el("b", {}, "League "));
      data.leagues.forEach((league) => {
        const on = state.filter.leagues.indexOf(league.abbrev) >= 0;
        const chip = el("button", { type: "button", class: "pill " + (on ? "accent" : "mute"), "aria-pressed": String(on), "data-im": "league" }, league.abbrev);
        chip.title = league.name;
        chip.addEventListener("click", () => {
          const set = new Set(state.filter.leagues);
          if (set.has(league.abbrev)) set.delete(league.abbrev);
          else set.add(league.abbrev);
          state.filter.leagues = Array.from(set);
          draw();
        });
        leagueRow.appendChild(chip);
        leagueRow.appendChild(document.createTextNode(" "));
      });
      body.appendChild(leagueRow);

      const filters = el("div", { class: "d-flex flex-wrap gap-2 align-items-end my-2" });
      const region = el("select", { class: "form-select form-select-sm", "data-im": "region", style: "width:auto" });
      region.appendChild(el("option", { value: "" }, "Any region"));
      T.regionList(data.teams).forEach((r) => {
        const o = el("option", { value: r }, r);
        if (r === state.filter.region) o.selected = true;
        region.appendChild(o);
      });
      region.addEventListener("change", () => {
        state.filter.region = region.value;
        draw();
      });
      const text = (key, label, width) => {
        const wrap = el("label", { class: "small" }, label + " ");
        const input = el("input", { type: "text", class: "form-control form-control-sm d-inline-block", "data-im": key, style: "width:" + width });
        input.value = state.filter[key] || "";
        input.addEventListener("input", () => {
          state.filter[key] = input.value;
          draw();
        });
        wrap.appendChild(input);
        return wrap;
      };
      const regionWrap = el("label", { class: "small" }, "Region ");
      regionWrap.appendChild(region);
      filters.append(regionWrap, text("organization", "Organization contains", "9rem"), text("name", "Team name", "8rem"));
      body.appendChild(filters);

      const list = el("div", { class: "border rounded p-2", style: "max-height:16rem;overflow:auto" });
      if (!matched.length) list.appendChild(el("div", { class: "muted" }, "No team matches these filters."));
      matched.forEach((t) => {
        const row = el("label", { class: "d-block" });
        const box = el("input", { type: "checkbox", "data-im": "team" });
        box.checked = !state.off[t.id];
        box.addEventListener("change", () => {
          state.off[t.id] = !box.checked;
          draw();
        });
        row.append(box, document.createTextNode(" " + t.name + " "));
        row.appendChild(el("span", { class: "muted" }, [t.league, (t.regions || [])[0], (t.organizations || [])[0]].filter(Boolean).join(" · ")));
        list.appendChild(row);
      });
      body.appendChild(list);

      const count = el("div", { class: "muted my-2" });
      count.appendChild(el("b", {}, String(on.length)));
      count.appendChild(document.createTextNode(" of " + matched.length + " matching teams will be imported."));
      body.appendChild(count);

      const current = (question.options || []).length;
      [
        ["replace", "Replace the current " + current + " option" + (current === 1 ? "" : "s") + " with these teams"],
        ["add", "Add these teams to the current list (teams already in it are skipped)"],
      ].forEach(([value, label]) => {
        const row = el("label", { class: "d-block" });
        const radio = el("input", { type: "radio", name: "import-mode", "data-im": "mode" });
        radio.checked = state.mode === value;
        radio.addEventListener("change", () => {
          state.mode = value;
        });
        row.append(radio, document.createTextNode(" " + label));
        body.appendChild(row);
      });

      if (focused) {
        const again = body.querySelector('[data-im="' + focused + '"]');
        if (again && again.matches("input[type=text]")) {
          again.focus();
          try {
            again.setSelectionRange(pos, pos);
          } catch (e) {
            /* not a text field */
          }
        }
      }
    }

    ui.body.appendChild(el("div", { class: "muted" }, "Loading the team list…"));
    loadTeams().then(
      (data) => {
        state.data = data;
        if (!start) state.filter.leagues = data.leagues.filter((l) => l.soccer).map((l) => l.abbrev);
        draw();
      },
      (e) => {
        ui.body.textContent = e.message;
      }
    );
  }

  function renderChoice(node, question) {
    const T = window.TeamImport;
    node.querySelector("[data-type-fields-choice]").style.display = "";
    question.options = question.options || [];
    const many = node.querySelector('[data-choice-n="many"]');
    const one = node.querySelector('[data-choice-n="one"]');
    const max = node.querySelector("[data-choice-max]");
    const radioName = "choice-n-" + question.question_id;
    one.name = many.name = radioName;
    one.checked = question.max_choices <= 1;
    many.checked = question.max_choices > 1;
    max.value = question.max_choices > 1 ? question.max_choices : 3;
    max.disabled = question.max_choices <= 1;
    one.addEventListener("change", () => {
      question.max_choices = 1;
      max.disabled = true;
    });
    many.addEventListener("change", () => {
      question.max_choices = Math.max(2, parseInt(max.value, 10) || 3);
      max.disabled = false;
    });
    max.addEventListener("input", () => {
      const v = parseInt(max.value, 10);
      if (many.checked && Number.isFinite(v) && v >= 2) question.max_choices = v;
    });

    const own = node.querySelector("[data-choice-own]");
    own.checked = !!question.exclude_own_team;
    own.addEventListener("change", () => {
      question.exclude_own_team = own.checked;
    });

    const info = node.querySelector("[data-choice-info]");
    const optionsEl = node.querySelector("[data-choice-options]");
    const reimport = node.querySelector("[data-choice-reimport]");

    function drawOptions(since) {
      optionsEl.innerHTML = "";
      question.options.forEach((option, i) => {
        const chip = el("span", { class: "pill mute d-inline-flex align-items-center gap-1" });
        if (option.team_id !== undefined && option.team_id !== null) {
          chip.appendChild(document.createTextNode(option.label + " "));
          if (option.league) chip.appendChild(el("span", { class: "muted" }, option.league));
        } else {
          const input = el("input", { type: "text", class: "form-control form-control-sm", style: "width:10rem", "aria-label": "Option text" });
          input.value = option.label || "";
          input.addEventListener("input", () => {
            option.label = input.value;
          });
          chip.appendChild(input);
          chip.appendChild(el("span", { class: "muted" }, "by hand"));
        }
        const remove = el("button", { type: "button", class: "btn btn-sm p-0 px-1", "aria-label": "Remove " + option.label }, "✕");
        remove.addEventListener("click", () => {
          question.options.splice(i, 1);
          refresh();
        });
        chip.appendChild(remove);
        optionsEl.appendChild(chip);
      });
      const meta = question.import;
      info.textContent = T.infoLine(question.options.length, question.import, since || 0);
      reimport.style.display = meta && since ? "" : "none";
    }

    function refresh() {
      drawOptions(0);
      if (question.import && importUrl) {
        loadTeams().then(
          (data) => drawOptions(T.addedSince(data.teams, question.import)),
          () => {}
        );
      }
    }

    node.querySelector("[data-choice-import]").addEventListener("click", () => openImport(question, refresh));
    reimport.addEventListener("click", () => openImport(question, refresh, T.filterOfMeta(question.import)));
    node.querySelector("[data-choice-add]").addEventListener("click", () => {
      question.options.push({ key: "o" + uid().slice(0, 12), label: "New option " + (question.options.length + 1) });
      refresh();
    });
    node.querySelector("[data-choice-clear]").addEventListener("click", () => {
      const n = question.options.length;
      if (!n) return;
      const ui = openDialog(
        "Remove all " + n + " options?",
        [
          { label: "Cancel" },
          {
            label: "Remove all " + n + " options",
            cls: "btn-danger",
            onClick: () => {
              question.options = [];
              question.import = null;
              refresh();
            },
          },
        ],
        true
      );
      ui.body.appendChild(el("p", {}, "The list becomes empty. The team list itself is not touched; you can import again."));
    });
    refresh();
  }

  function renderQuestion(block, question, qi, questionsListEl) {
    const node = questionTemplate.content.firstElementChild.cloneNode(true);
    linkLabels(node);

    const typeSelect = node.querySelector("[data-question-type]");
    typeSelect.value = question.type;
    typeSelect.addEventListener("change", () => {
      question.type = typeSelect.value;
      if (question.type === "choice" && !Array.isArray(question.options)) question.options = [];
      render();
    });

    const titleInput = node.querySelector("[data-question-title]");
    titleInput.value = question.title;
    titleInput.addEventListener("input", () => {
      question.title = titleInput.value;
    });

    const requiredWrap = node.querySelector("[data-question-required-wrap]");
    const requiredInput = node.querySelector("[data-question-required]");
    requiredInput.checked = !!question.required;
    requiredInput.addEventListener("change", () => {
      question.required = requiredInput.checked;
    });
    if (question.type === "explanationOnly" || noRequired) requiredWrap.style.display = "none";

    if (showDescriptions) {
      const descWrap = node.querySelector("[data-description-wrap]");
      descWrap.style.display = "";
      const descInput = node.querySelector("[data-question-description]");
      descInput.value = question.description || "";
      descInput.addEventListener("input", () => {
        question.description = descInput.value;
      });
    }

    node.querySelector('[data-move-question="-1"]').addEventListener("click", () => moveItem(block.questions, qi, -1));
    node.querySelector('[data-move-question="1"]').addEventListener("click", () => moveItem(block.questions, qi, 1));
    node.querySelector("[data-remove-question]").addEventListener("click", () => {
      block.questions.splice(qi, 1);
      render();
    });

    if (question.type === "input" && !flat) {
      const wrap = node.querySelector("[data-type-fields-input]");
      wrap.style.display = "";
      const maxLenInput = node.querySelector("[data-question-max-length]");
      maxLenInput.value = question.max_length ?? "";
      maxLenInput.addEventListener("input", () => {
        const v = parseInt(maxLenInput.value, 10);
        question.max_length = Number.isFinite(v) && v > 0 ? v : null;
      });
    } else if (question.type === "scale") {
      const wrap = node.querySelector("[data-type-fields-scale]");
      wrap.style.display = "";
      question.scale = question.scale || { least: 1, most: 5 };
      const leastInput = node.querySelector("[data-scale-least]");
      const mostInput = node.querySelector("[data-scale-most]");
      leastInput.value = question.scale.least;
      mostInput.value = question.scale.most;
      leastInput.addEventListener("input", () => {
        question.scale.least = parseInt(leastInput.value, 10);
      });
      mostInput.addEventListener("input", () => {
        question.scale.most = parseInt(mostInput.value, 10);
      });
    } else if (question.type === "teamVote") {
      node.querySelector("[data-type-fields-teamvote]").style.display = "";
      const listEl = node.querySelector("[data-teamvote-leagues]");
      leagueOptions.forEach((league) => {
        const label = document.createElement("label");
        label.className = "form-check form-check-inline";
        const box = document.createElement("input");
        box.type = "checkbox";
        box.className = "form-check-input";
        box.checked = question.teamvote_leagues.includes(league.id);
        box.addEventListener("change", () => {
          const ids = new Set(question.teamvote_leagues);
          if (box.checked) ids.add(league.id);
          else ids.delete(league.id);
          question.teamvote_leagues = Array.from(ids);
        });
        const text = document.createElement("span");
        text.className = "form-check-label";
        text.textContent = league.label;
        label.append(box, text);
        listEl.appendChild(label);
      });
    } else if (question.type === "choice") {
      renderChoice(node, question);
    } else if (question.type === "select") {
      const wrap = node.querySelector("[data-type-fields-select]");
      wrap.style.display = "";
      question.options = question.options && question.options.length
        ? question.options
        : [{ key: uid(), label: "" }];
      const optionsListEl = node.querySelector("[data-options-list]");
      renderOptions(question, optionsListEl);
      node.querySelector("[data-add-option]").addEventListener("click", () => {
        question.options.push({ key: uid(), label: "" });
        render();
      });
    }

    questionsListEl.appendChild(node);
  }

  function renderBlock(block, bi) {
    const node = blockTemplate.content.firstElementChild.cloneNode(true);
    linkLabels(node);

    const titleInput = node.querySelector("[data-block-title]");
    titleInput.value = block.title;
    titleInput.addEventListener("input", () => {
      block.title = titleInput.value;
    });

    const weightInput = node.querySelector("[data-block-weight]");
    weightInput.value = block.weight;
    weightInput.addEventListener("input", () => {
      const v = parseFloat(weightInput.value);
      block.weight = Number.isFinite(v) ? v : 1;
    });

    node.querySelector('[data-move-block="-1"]').addEventListener("click", () => moveItem(blocks, bi, -1));
    node.querySelector('[data-move-block="1"]').addEventListener("click", () => moveItem(blocks, bi, 1));
    node.querySelector("[data-remove-block]").addEventListener("click", () => {
      if (!confirm("Remove this block and all its questions?")) return;
      blocks.splice(bi, 1);
      render();
    });

    const questionsListEl = node.querySelector("[data-questions-list]");
    block.questions.forEach((question, qi) => renderQuestion(block, question, qi, questionsListEl));

    node.querySelector("[data-add-question]").addEventListener("click", () => {
      block.questions.push(newQuestion());
      render();
    });

    blocksListEl.appendChild(node);
  }

  function render() {
    blocksListEl.innerHTML = "";
    if (flat) {
      if (!blocks[0].questions.length) {
        const empty = document.createElement("div");
        empty.className = "panel-empty";
        empty.textContent = 'No questions yet -- click "+ Add question" to start.';
        blocksListEl.appendChild(empty);
      }
      blocks[0].questions.forEach((question, qi) =>
        renderQuestion(blocks[0], question, qi, blocksListEl)
      );
      return;
    }
    if (!blocks.length) {
      const empty = document.createElement("div");
      empty.className = "panel-empty";
      empty.textContent = 'No blocks yet -- click "+ Add block" to start.';
      blocksListEl.appendChild(empty);
    }
    blocks.forEach((block, bi) => renderBlock(block, bi));
  }

  addBlockBtn.addEventListener("click", () => {
    if (flat) blocks[0].questions.push(newQuestion());
    else blocks.push(newBlock());
    render();
  });

  function serialize() {
    const questionsOut = (block) =>
      block.questions.map((q) => {
        const qOut = { question_id: q.question_id, type: q.type, title: q.title };
        if (q.description) qOut.description = q.description;
        if (q.type !== "explanationOnly" && !noRequired) qOut.required = !!q.required;
        if (q.type === "input" && q.max_length) qOut.max_length = q.max_length;
        if (q.type === "scale") qOut.scale = { least: q.scale.least, most: q.scale.most };
        if (q.type === "select") qOut.options = (q.options || []).map((o) => ({ key: o.key, label: o.label }));
        if (q.type === "choice") {
          qOut.options = (q.options || []).map((o) => {
            const out = { key: o.key, label: o.label };
            if (o.team_id !== undefined && o.team_id !== null) out.team_id = o.team_id;
            if (o.league) out.league = o.league;
            return out;
          });
          qOut.max_choices = q.max_choices >= 1 ? q.max_choices : 1;
          qOut.exclude_own_team = !!q.exclude_own_team;
          if (q.import) qOut.import = q.import;
        }
        if (q.type === "teamVote" && q.teamvote_leagues.length) qOut.teamvote_leagues = q.teamvote_leagues;
        return qOut;
      });
    if (flat) return questionsOut(blocks[0]);
    return blocks.map((block) => ({
      block_id: block.block_id,
      title: block.title,
      weight: block.weight,
      questions: questionsOut(block),
    }));
  }

  let jsonModeActive = false;

  function showJsonMode() {
    blocksListEl.style.display = "none";
    root.querySelector("[data-add-block]").style.display = "none";
    jsonFallbackEl.style.display = "";
    toggleBtn.textContent = "Edit visually";
    jsonModeActive = true;
  }

  toggleBtn.addEventListener("click", () => {
    if (!jsonModeActive) {
      jsonTextarea.value = JSON.stringify(serialize(), null, 2);
      showJsonMode();
    } else {
      let parsed;
      try {
        parsed = JSON.parse(jsonTextarea.value || "[]");
      } catch (e) {
        alert("That JSON doesn't parse (" + e.message + "). Fix it or it will be rejected on save.");
        return;
      }
      if (!Array.isArray(parsed)) {
        alert(flat ? "Top level must be a JSON array of questions." : "Top level must be a JSON array of blocks.");
        return;
      }
      // The visual editor would crash on a null block or question and drop
      // a missing or non-list `questions`; keep such JSON in the raw editor
      // instead. Same rule as `_builder_can_load` in rescue/documents.py.
      const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
      const loadable = flat
        ? parsed.every(isObject)
        : parsed.every(
            (b) => isObject(b) && Array.isArray(b.questions) && b.questions.every(isObject)
          );
      if (!loadable) {
        alert(
          "Every block and question must be a JSON object, and every block needs a questions list. Fix it in the JSON editor."
        );
        return;
      }
      blocks = normalizeBlocks(parsed);
      blocksListEl.style.display = "";
      addBlockBtn.style.display = "";
      jsonFallbackEl.style.display = "none";
      toggleBtn.textContent = "Edit as JSON";
      jsonModeActive = false;
      render();
    }
  });

  const editorModeInput = document.querySelector("[data-editor-mode]");

  root.closest("form").addEventListener("submit", () => {
    if (!jsonModeActive) {
      jsonTextarea.value = JSON.stringify(serialize());
    }
    // Tells the server which editor wrote blocks_json, so a failed raw-JSON
    // save reopens in the raw editor instead of the lossy visual builder.
    editorModeInput.value = jsonModeActive ? "json" : "visual";
  });

  render();
  // A failed save of JSON the builder cannot load: the server put the
  // submitted text in the textarea, so open it there for the host to fix.
  if (root.hasAttribute("data-start-json")) showJsonMode();
})();
