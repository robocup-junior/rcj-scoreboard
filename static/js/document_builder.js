/**
 * The question builder of a hand-in form (documents/_block_builder.html): each question has a type
 * with fields of its own. It saves `blocks_json`, which the server validates
 * (documents.models.validate_blocks_shape).
 */
(function () {
  "use strict";

  const { mount, bind, wholeNumber, el, uid } = window.BuilderCommon;
  const T = window.TeamImport;

  // Only a document can import teams; a template (no url) can only say "the teams are the options".
  const builder = document.querySelector("[data-block-builder]");
  const importUrl = builder && builder.getAttribute("data-import-teams-url");

  // "pdf, .PNG;jpg" -> ["pdf", "png", "jpg"]: lowercase extensions without a dot, no repeats.
  function parseFormats(text) {
    const extensions = text.split(/[\s,;]+/).map((part) => part.replace(/^\*?\.+/, "").toLowerCase());
    return Array.from(new Set(extensions.filter(Boolean)));
  }

  const atLeastOne = (value, fallback) => (Number.isInteger(value) && value >= 1 ? value : fallback);

  function normalizeQuestion(q) {
    return {
      question_id: q.question_id || uid(),
      // A stored "select" is a choice of one.
      type: q.type === "select" ? "choice" : q.type || "input",
      title: q.title || "",
      description: typeof q.description === "string" ? q.description : "",
      required: !!q.required,
      hint: typeof q.hint === "string" ? q.hint : "",
      max_length: q.max_length ?? null,
      formats: Array.isArray(q.formats) ? parseFormats(q.formats.join(" ")) : [],
      max_file_mb: atLeastOne(q.max_file_mb, null),
      max_files: atLeastOne(q.max_files, 1),
      teams_as_options: !!q.teams_as_options,
      scale: q.scale && typeof q.scale === "object" ? { ...q.scale } : { least: 1, most: 5 },
      options: Array.isArray(q.options) ? q.options.map((o) => ({ ...o })) : [],
      max_choices: q.type === "select" ? 1 : atLeastOne(q.max_choices, 1),
      exclude_own_team: !!q.exclude_own_team, // a missing key is false, as the server reads it
      import: q.import && typeof q.import === "object" ? { ...q.import } : null,
    };
  }

  // ---- The choice question and its "Import teams..." dialog ---------------------------------
  let teams = null; // the tournament's teams, asked for once; a failed request is made again
  function loadTeams() {
    teams = teams || fetch(importUrl, { headers: { Accept: "application/json" } })
      .then((r) => {
        if (!r.ok) throw new Error("The team list could not be loaded.");
        return r.json();
      })
      .catch((e) => {
        teams = null;
        throw e;
      });
    return teams;
  }

  function openImport(question, refresh, start) {
    const filter = start || { leagues: [], region: "", organization: "", name: "" };
    const off = new Set(); // the ids of the unticked teams
    let mode = "replace";
    let data = null;

    const body = el("div", {}, el("div", { class: "muted" }, "Loading the team list…"));
    const dialog = el("dialog", { onclose: () => dialog.remove() },
      el("div", { class: "p-3", style: "min-width:min(40rem,90vw)" },
        el("h2", { class: "h5" }, 'Import teams into "' + (question.title || "this question") + '"'),
        body,
        el("div", { class: "d-flex gap-2 justify-content-end mt-3" },
          el("button", { type: "button", class: "btn btn-outline-secondary", onclick: () => dialog.close() }, "Cancel"),
          el("button", { type: "button", class: "btn btn-primary", onclick: runImport }, "Import teams"))));

    const isOn = (team) => !off.has(team.id);

    function runImport() {
      if (!data) return;
      const matched = T.matchTeams(data.teams, filter);
      const result = T.applyImport(question.options, matched.filter(isOn), mode);
      question.options = result.options;
      question.import = T.makeMeta(filter, matched, new Date(), result.added);
      refresh();
      dialog.close();
    }

    function leagueChip(league) {
      const on = filter.leagues.includes(league.abbrev);
      return el("button", {
        type: "button", class: "pill " + (on ? "accent" : "mute"), "aria-pressed": String(on), title: league.name,
        onclick: () => {
          filter.leagues = on ? filter.leagues.filter((abbrev) => abbrev !== league.abbrev) : [...filter.leagues, league.abbrev];
          draw();
        },
      }, league.abbrev);
    }

    // A single pick list (its blank row is "Any region"); a pick redraws the dialog.
    function regionPick() {
      const rows = [["", "Any region"], ...T.regionList(data.teams).map((r) => [r, r])].map(([value, label], i) =>
        el("div", { class: "form-check pl-row", "data-pl-row": true },
          el("input", { type: "radio", class: "form-check-input", name: "im-region", value, id: "im-region-" + i, checked: value === filter.region }),
          el("label", { class: "form-check-label", for: "im-region-" + i }, label)));
      return el("div", {
        class: "picklist", "data-picklist": true, role: "radiogroup", "aria-label": "Region", style: "--pl-rows:6",
        onchange: (event) => {
          if (event.target.type !== "radio") return;
          filter.region = event.target.value;
          draw();
        },
      }, el("div", { class: "pl-scroll", "data-pl-scroll": true }, ...rows));
    }

    const textFilter = (key, label, width) => el("label", { class: "small" }, label + " ",
      el("input", {
        type: "text", class: "form-control form-control-sm d-inline-block", "data-im": key, style: "width:" + width, value: filter[key],
        oninput: (event) => {
          filter[key] = event.target.value;
          draw();
        },
      }));

    const teamRow = (team) => el("label", { class: "d-block" },
      el("input", {
        type: "checkbox", checked: isOn(team),
        onchange: (event) => {
          if (event.target.checked) off.delete(team.id);
          else off.add(team.id);
          draw();
        },
      }),
      " " + team.name + " ",
      el("span", { class: "muted" }, [team.league, (team.regions || [])[0], (team.organizations || [])[0]].filter(Boolean).join(" · ")));

    const modeRow = (value, label) => el("label", { class: "d-block" },
      el("input", { type: "radio", name: "import-mode", checked: mode === value, onchange: () => { mode = value; } }),
      " " + label);

    function draw() {
      const matched = T.matchTeams(data.teams, filter);
      const current = question.options.length;
      // Keep the typed text's focus and cursor while the list underneath changes.
      const active = document.activeElement;
      const typing = active && active.getAttribute("data-im");
      const cursor = typing && active.selectionStart;
      const region = regionPick();
      body.replaceChildren(
        el("div", { class: "muted" }, "Filter the tournament's teams, untick any you do not want, then import."),
        el("div", { class: "my-2" }, el("b", {}, "League "), ...data.leagues.flatMap((league) => [leagueChip(league), " "])),
        el("div", { class: "d-flex flex-wrap gap-2 align-items-end my-2" },
          el("div", { class: "small" }, "Region ", region),
          textFilter("organization", "Organization contains", "9rem"),
          textFilter("name", "Team name", "8rem")),
        el("div", { class: "border rounded p-2", style: "max-height:16rem;overflow:auto" },
          ...(matched.length ? matched.map(teamRow) : [el("div", { class: "muted" }, "No team matches these filters.")])),
        el("div", { class: "muted my-2" }, el("b", {}, String(matched.filter(isOn).length)), " of " + matched.length + " matching teams will be imported."),
        modeRow("replace", "Replace the current " + current + " option" + (current === 1 ? "" : "s") + " with these teams"),
        modeRow("add", "Add these teams to the current list (teams already in it are skipped)"));
      if (window.RCJPickList) window.RCJPickList.init(region);
      if (typing) {
        const again = body.querySelector('[data-im="' + typing + '"]');
        again.focus();
        again.setSelectionRange(cursor, cursor);
      }
    }

    document.body.appendChild(dialog);
    dialog.showModal();
    loadTeams().then(
      (loaded) => {
        data = loaded;
        if (!start) filter.leagues = data.leagues.filter((l) => l.soccer).map((l) => l.abbrev);
        draw();
      },
      (e) => {
        body.textContent = e.message;
      }
    );
  }

  function renderChoice(node, question) {
    const many = node.querySelector('[data-choice-n="many"]');
    const one = node.querySelector('[data-choice-n="one"]');
    const max = node.querySelector("[data-choice-max]");
    one.name = many.name = "choice-n-" + question.question_id;
    many.checked = question.max_choices > 1;
    one.checked = !many.checked;
    max.value = many.checked ? question.max_choices : 3;
    max.disabled = one.checked;
    [one, many].forEach((radio) => radio.addEventListener("change", () => {
      question.max_choices = many.checked ? Math.max(2, parseInt(max.value, 10) || 3) : 1;
      max.disabled = one.checked;
    }));
    max.addEventListener("input", () => {
      question.max_choices = wholeNumber(question.max_choices, 2)(max.value);
    });

    bind(node.querySelector("[data-choice-own]"), question, "exclude_own_team");

    const importButton = node.querySelector("[data-choice-import]");
    const teamsLabel = node.querySelector("[data-template-only]");
    if (importUrl) {
      teamsLabel.remove();
      importButton.addEventListener("click", () => openImport(question, refresh));
    } else {
      importButton.remove();
      const optionsPart = node.querySelector("[data-choice-options-part]");
      const teamsTick = teamsLabel.querySelector("[data-choice-teams]");
      bind(teamsTick, question, "teams_as_options");
      optionsPart.hidden = teamsTick.checked;
      teamsTick.addEventListener("change", () => { optionsPart.hidden = teamsTick.checked; });
    }

    const reimport = node.querySelector("[data-choice-reimport]");
    reimport.addEventListener("click", () => openImport(question, refresh, T.filterOfMeta(question.import)));

    function optionChip(option, i) {
      const chip = el("span", { class: "pill mute d-inline-flex align-items-center gap-1" });
      if ((option.team_id ?? null) !== null) {
        chip.append(option.label + " ");
        if (option.league) chip.append(el("span", { class: "muted" }, option.league));
      } else {
        const input = el("input", { type: "text", class: "form-control form-control-sm", style: "width:10rem", "aria-label": "Option text" });
        bind(input, option, "label");
        chip.append(input, el("span", { class: "muted" }, "by hand"));
      }
      chip.append(el("button", {
        type: "button", class: "btn btn-sm p-0 px-1", "aria-label": "Remove " + option.label,
        onclick: () => {
          question.options.splice(i, 1);
          refresh();
        },
      }, "✕"));
      return chip;
    }

    // `since`: how many teams the import would find now and did not then.
    function draw(since) {
      node.querySelector("[data-choice-options]").replaceChildren(...question.options.map(optionChip));
      node.querySelector("[data-choice-info]").textContent = !importUrl && !question.options.length
        ? "No options yet. Add them by hand."
        : T.infoLine(question.options.length, question.import, since);
      reimport.style.display = since ? "" : "none";
    }

    function refresh() {
      draw(0);
      if (question.import && importUrl) {
        loadTeams().then((data) => draw(T.addedSince(data.teams, question.import)), () => {});
      }
    }

    node.querySelector("[data-choice-add]").addEventListener("click", () => {
      question.options.push({ key: "o" + uid().slice(0, 12), label: "New option " + (question.options.length + 1) });
      refresh();
    });
    node.querySelector("[data-choice-clear]").addEventListener("click", async () => {
      const n = question.options.length;
      if (!n) return;
      const ok = await rcj.dialog.confirm({
        title: "Remove all " + n + " options?",
        body: "The list becomes empty. The team list itself is not touched; you can import again.",
        action: "Remove all " + n + " options",
        danger: true,
      });
      if (!ok) return;
      question.options = [];
      question.import = null;
      refresh();
    });
    refresh();
  }

  const show = (node, selector) => { node.querySelector(selector).style.display = ""; };

  function renderHint(node, question) {
    show(node, "[data-question-hint-wrap]");
    bind(node.querySelector("[data-question-hint]"), question, "hint");
  }

  // Per type: `render` shows and binds the fields only that type has, `saved` gives what it writes for
  // them (JSON leaves an undefined key out, so a default adds no key that a template lacks).
  const TYPES = {
    input: {
      render(node, question) {
        renderHint(node, question);
        show(node, "[data-type-fields-input]");
        bind(node.querySelector("[data-question-max-length]"), question, "max_length", wholeNumber(null, 1));
      },
      saved: (q) => ({ hint: q.hint || undefined, max_length: q.max_length || undefined }),
    },
    url: { render: renderHint, saved: (q) => ({ hint: q.hint || undefined }) },
    explanationOnly: {
      render(node) {
        node.querySelector("[data-question-required-wrap]").style.display = "none";
      },
      saved: () => ({ required: undefined }),
    },
    scale: {
      render(node, question) {
        show(node, "[data-type-fields-scale]");
        bind(node.querySelector("[data-scale-least]"), question.scale, "least", wholeNumber(null));
        bind(node.querySelector("[data-scale-most]"), question.scale, "most", wholeNumber(null));
      },
      saved: (q) => ({ scale: { least: q.scale.least, most: q.scale.most } }),
    },
    file: {
      render(node, question) {
        show(node, "[data-type-fields-file]");
        const formats = node.querySelector("[data-file-formats]");
        bind(formats, question, "formats", parseFormats);
        formats.value = question.formats.join(", ");
        bind(node.querySelector("[data-file-max-mb]"), question, "max_file_mb", wholeNumber(null, 1));
        bind(node.querySelector("[data-file-max-files]"), question, "max_files", wholeNumber(1, 1));
      },
      saved: (q) => ({
        formats: q.formats,
        max_file_mb: q.max_file_mb || undefined,
        max_files: q.max_files > 1 ? q.max_files : undefined,
      }),
    },
    choice: {
      render(node, question) {
        show(node, "[data-type-fields-choice]");
        renderChoice(node, question);
      },
      saved: (q) => ({
        options: q.options.map((o) => ({ key: o.key, label: o.label, team_id: o.team_id ?? undefined, league: o.league || undefined })),
        max_choices: q.max_choices,
        exclude_own_team: q.exclude_own_team || undefined,
        teams_as_options: q.teams_as_options || undefined,
        import: q.import || undefined,
      }),
    },
  };
  // A type only the server can refuse has no fields of its own.
  const typeOf = (question) => TYPES[question.type] || { render() {}, saved: () => ({}) };

  // The Type is a single pick list: this card's radios get their own name and ids (QCARD in the
  // template), so the cards' lists stay apart.
  function renderType(node, question, render) {
    const pick = node.querySelector("[data-question-type]");
    const card = "q" + uid();
    pick.querySelectorAll("[id], [for], input[name]").forEach((n) => {
      ["id", "htmlFor", "name"].forEach((key) => { if (n[key]) n[key] = n[key].replace("QCARD", card); });
    });
    pick.querySelectorAll("input[type=radio]").forEach((radio) => { radio.checked = radio.value === question.type; });
    if (window.RCJPickList) window.RCJPickList.init(pick);
    pick.addEventListener("change", (event) => {
      if (event.target.type !== "radio") return;
      question.type = event.target.value;
      render();
    });
  }

  mount({
    prefix: "",
    blockKey: "block_id",
    normalizeQuestion,
    renderQuestion(node, question, render) {
      renderType(node, question, render);
      typeOf(question).render(node, question);
    },
    serializeQuestion: (q) => ({
      question_id: q.question_id,
      type: q.type,
      title: q.title,
      description: q.description || undefined,
      required: q.required,
      ...typeOf(q).saved(q),
    }),
    omitsDefaultWeight: true,
    emptyText: 'No blocks yet -- click "+ Add block" to start.',
    removeText: "Remove this block and all its questions?",
    modeInput: "[data-editor-mode]",
  });
})();
