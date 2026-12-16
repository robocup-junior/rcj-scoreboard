/**
 * Block/question builder for documents. The root is [data-block-builder]; it edits
 * a list of blocks of questions and posts it as one JSON string in `name="blocks_json"`, which
 * the server validates (documents.models.validate_blocks_shape).
 *
 * State (`blocks`) is the single source of truth, seeded from the current JSON and mutated in
 * place by input listeners (no re-render per keystroke, so focus stays); structural changes
 * (add/remove/reorder/type-change) re-render in full.
 */
(function () {
  "use strict";

  const root = document.querySelector("[data-block-builder]");
  if (!root) return;

  const blocksListEl = root.querySelector("[data-blocks-list]");
  const addBlockBtn = root.querySelector("[data-add-block]");

  const blockTemplate = document.querySelector("template[data-block-template]");
  const questionTemplate = document.querySelector("template[data-question-template]");

  const importUrl = root.getAttribute("data-import-teams-url");

  const { uid, linkLabels } = window.BuilderCommon;
  const moveItem = (arr, i, delta) => window.BuilderCommon.moveItem(arr, i, delta, render);

  function newQuestion() {
    return { question_id: uid(), type: "input", title: "", description: "", required: false };
  }

  function newBlock() {
    return { block_id: uid(), title: "", weight: 1, questions: [] };
  }

  // "pdf, .PNG;jpg" -> ["pdf", "png", "jpg"]: lowercase extensions without a dot, no repeats.
  function parseFormats(text) {
    const out = [];
    text.split(/[\s,;]+/).forEach((part) => {
      const ext = part.replace(/^\*?\.+/, "").toLowerCase();
      if (ext && out.indexOf(ext) < 0) out.push(ext);
    });
    return out;
  }

  function normalizeQuestion(q) {
    return {
      question_id: q.question_id || uid(),
      // The retired "select" is a choice of one; max_choices below already defaults to 1.
      type: q.type === "select" ? "choice" : q.type || "input",
      title: q.title || "",
      description: typeof q.description === "string" ? q.description : "",
      required: !!q.required,
      hint: typeof q.hint === "string" ? q.hint : "",
      max_length: q.max_length ?? null,
      formats: Array.isArray(q.formats) ? parseFormats(q.formats.join(" ")) : [],
      max_file_mb: Number.isInteger(q.max_file_mb) && q.max_file_mb > 0 ? q.max_file_mb : null,
      max_files: Number.isInteger(q.max_files) && q.max_files >= 1 ? q.max_files : 1,
      teams_as_options: !!q.teams_as_options,
      scale: q.scale && typeof q.scale === "object" ? { ...q.scale } : undefined,
      options: Array.isArray(q.options) ? q.options.map((o) => ({ ...o })) : undefined,
      max_choices: q.type !== "select" && Number.isInteger(q.max_choices) && q.max_choices >= 1 ? q.max_choices : 1,
      exclude_own_team: !!q.exclude_own_team, // a missing key is false, as the server reads it
      import: q.import && typeof q.import === "object" ? { ...q.import } : null,
    };
  }

  function normalizeBlocks(raw) {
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
    const body = el("div");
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
      // Region: a single pick list (its blank row is "Any region"); a pick redraws the dialog.
      const region = el("div", { class: "picklist", "data-picklist": "", role: "radiogroup", "aria-label": "Region", style: "--pl-rows:6" });
      const regionRows = el("div", { class: "pl-scroll", "data-pl-scroll": "" });
      [["", "Any region"]].concat(T.regionList(data.teams).map((r) => [r, r])).forEach(([value, label], i) => {
        const id = "im-region-" + i;
        const box = el("input", { type: "radio", class: "form-check-input", name: "im-region", value: value, id: id, "data-im": "region" });
        box.checked = value === (state.filter.region || "");
        const row = el("div", { class: "form-check pl-row", "data-pl-row": "" });
        row.append(box, el("label", { class: "form-check-label", for: id }, label));
        regionRows.appendChild(row);
      });
      region.appendChild(regionRows);
      region.addEventListener("change", (event) => {
        if (event.target.type !== "radio") return;
        state.filter.region = event.target.value;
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
      const regionWrap = el("div", { class: "small" }, "Region ");
      regionWrap.appendChild(region);
      filters.append(regionWrap, text("organization", "Organization contains", "9rem"), text("name", "Team name", "8rem"));
      body.appendChild(filters);
      if (window.RCJPickList) window.RCJPickList.init(region);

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
    if (!Number.isInteger(question.max_choices) || question.max_choices < 1) question.max_choices = 1;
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

    // A document editor imports teams; a template editor (no import url) can only say "the teams are the options".
    const optionsPart = node.querySelector("[data-choice-options-part]");
    node.querySelectorAll("[data-document-only]").forEach((n) => { if (!importUrl) n.remove(); });
    const teamsLabel = node.querySelector("[data-template-only]");
    if (importUrl) {
      teamsLabel.remove();
    } else {
      const teams = teamsLabel.querySelector("[data-choice-teams]");
      teams.checked = question.teams_as_options;
      optionsPart.hidden = question.teams_as_options;
      teams.addEventListener("change", () => {
        question.teams_as_options = teams.checked;
        optionsPart.hidden = teams.checked;
      });
    }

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
      info.textContent =
        !importUrl && !question.options.length
          ? "No options yet. Add them by hand."
          : T.infoLine(question.options.length, question.import, since || 0);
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

    const importBtn = node.querySelector("[data-choice-import]");
    if (importBtn) importBtn.addEventListener("click", () => openImport(question, refresh));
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

    // The Type is a single pick list: this card's radios get their own name and ids (QCARD in
    // the template), so the cards' lists stay apart.
    const typePick = node.querySelector("[data-question-type]");
    const tag = "q" + uid();
    typePick.querySelectorAll("[id], [for], input[name]").forEach((el) => {
      if (el.id) el.id = el.id.replace("QCARD", tag);
      if (el.htmlFor) el.htmlFor = el.htmlFor.replace("QCARD", tag);
      if (el.name) el.name = el.name.replace("QCARD", tag);
    });
    typePick.querySelectorAll("input[type=radio]").forEach((box) => { box.checked = box.value === question.type; });
    if (window.RCJPickList) window.RCJPickList.init(typePick);
    typePick.addEventListener("change", (event) => {
      if (event.target.type !== "radio") return;
      question.type = event.target.value;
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
    if (question.type === "explanationOnly") requiredWrap.style.display = "none";

    node.querySelector('[data-move-question="-1"]').addEventListener("click", () => moveItem(block.questions, qi, -1));
    node.querySelector('[data-move-question="1"]').addEventListener("click", () => moveItem(block.questions, qi, 1));
    node.querySelector("[data-remove-question]").addEventListener("click", () => {
      block.questions.splice(qi, 1);
      render();
    });

    if (question.type === "input" || question.type === "url") {
      const hintWrap = node.querySelector("[data-question-hint-wrap]");
      hintWrap.style.display = "";
      const hintInput = node.querySelector("[data-question-hint]");
      hintInput.value = question.hint || "";
      hintInput.addEventListener("input", () => {
        question.hint = hintInput.value;
      });
    }

    if (question.type === "input") {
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
    } else if (question.type === "choice") {
      renderChoice(node, question);
    } else if (question.type === "file") {
      node.querySelector("[data-type-fields-file]").style.display = "";
      const formats = node.querySelector("[data-file-formats]");
      const maxMb = node.querySelector("[data-file-max-mb]");
      const maxFiles = node.querySelector("[data-file-max-files]");
      formats.value = question.formats.join(", ");
      maxMb.value = question.max_file_mb ?? "";
      maxFiles.value = question.max_files;
      formats.addEventListener("input", () => {
        question.formats = parseFormats(formats.value);
      });
      maxMb.addEventListener("input", () => {
        const v = parseInt(maxMb.value, 10);
        question.max_file_mb = Number.isFinite(v) && v > 0 ? v : null;
      });
      maxFiles.addEventListener("input", () => {
        const v = parseInt(maxFiles.value, 10);
        question.max_files = Number.isFinite(v) && v >= 1 ? v : 1;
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
      rcj.dialog
        .confirm({ title: "Remove this block?", body: "Remove this block and all its questions?", action: "Remove", danger: true })
        .then((ok) => {
          if (!ok) return;
          blocks.splice(bi, 1);
          render();
        });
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
    window.BuilderCommon.renderBlocks(blocksListEl, blocks, 'No blocks yet -- click "+ Add block" to start.', renderBlock);
  }

  addBlockBtn.addEventListener("click", () => {
    blocks.push(newBlock());
    render();
  });

  function serialize() {
    const questionsOut = (block) =>
      block.questions.map((q) => {
        const qOut = { question_id: q.question_id, type: q.type, title: q.title };
        if (q.description) qOut.description = q.description;
        if (q.type !== "explanationOnly") qOut.required = !!q.required;
        if ((q.type === "input" || q.type === "url") && q.hint) qOut.hint = q.hint;
        if (q.type === "input" && q.max_length) qOut.max_length = q.max_length;
        if (q.type === "scale") qOut.scale = { least: q.scale.least, most: q.scale.most };
        if (q.type === "file") {
          qOut.formats = q.formats;
          if (q.max_file_mb) qOut.max_file_mb = q.max_file_mb;
          // One file is the default the server reads from a missing key; a saved 1 would differ from a template without it.
          if (q.max_files > 1) qOut.max_files = q.max_files;
        }
        if (q.type === "choice") {
          qOut.options = (q.options || []).map((o) => {
            const out = { key: o.key, label: o.label };
            if (o.team_id !== undefined && o.team_id !== null) out.team_id = o.team_id;
            if (o.league) out.league = o.league;
            return out;
          });
          qOut.max_choices = q.max_choices >= 1 ? q.max_choices : 1;
          if (q.exclude_own_team) qOut.exclude_own_team = true;
          if (q.teams_as_options) qOut.teams_as_options = true;
          if (q.import) qOut.import = q.import;
        }
        return qOut;
      });
    return blocks.map((block) => {
      const out = { block_id: block.block_id, title: block.title };
      // Written only when it is not the default of 1, so a plain save adds no key a template lacks.
      if (block.weight !== 1) out.weight = block.weight;
      out.questions = questionsOut(block);
      return out;
    });
  }

  const json = window.BuilderCommon.mountJsonToggle({
    root: root,
    serialize: serialize,
    setBlocks: (parsed) => { blocks = normalizeBlocks(parsed); },
    render: render,
    modeInput: document.querySelector("[data-editor-mode]"),
  });

  render();
  // A failed save of JSON the builder cannot load: the server put the submitted text in the textarea, so open it there for the host to fix.
  if (root.hasAttribute("data-start-json")) json.showJsonMode();
})();
