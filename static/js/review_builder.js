/**
 * Visual block/rubric-question builder for ReviewBlock/
 * ReviewQuestion (the Rubric tab of the document and template editors),
 * mirroring document_builder.js's add/remove/reorder pattern --
 * see that file's docstring for the shared conventions (plain text, no
 * i18n, JSON-fallback escape hatch). Simpler than the document builder:
 * every question here is a fixed scale (default 1-6, host-configurable
 * bounds) rubric item -- no per-type fields, no file/select types (this
 * is a review scoring config, not a team-facing submission form).
 *
 * POST contract: a single `name="rubric_json"` field, written on the editor
 * form's submit (the form also carries the other tabs), carrying a JSON
 * array of blocks, each `{client_key, title, weight, questions: [
 * {client_key, title, description, scale_least, scale_most, required, levels}
 * ]}`. `client_key` is minted once per block/question by this file
 * (`uid()`) and never regenerated -- it is the stable identity
 * `documents.review.sync_review_blocks` diffs the posted tree against on
 * the server (see that function's docstring for why: a block the user
 * just added client-side has no Django PK yet).
 */
(function () {
  const root = document.querySelector("[data-review-block-builder]");
  if (!root) return;

  const blocksListEl = root.querySelector("[data-blocks-list]");
  const addBlockBtn = root.querySelector("[data-add-block]");
  const toggleBtn = root.querySelector("[data-toggle-json]");
  const jsonFallbackEl = root.querySelector("[data-json-fallback]");
  const jsonTextarea = root.querySelector("[data-json-textarea]");
  const blockTemplate = document.querySelector("[data-review-block-template]");
  const questionTemplate = document.querySelector("[data-review-question-template]");

  function uid() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "id-" + Math.random().toString(36).slice(2) + Date.now().toString(36);
  }

  function newQuestion() {
    return {
      client_key: uid(), title: "", description: "", scale_least: 1, scale_most: 6,
      required: true, levels: null,
    };
  }

  function newBlock() {
    return { client_key: uid(), title: "", weight: 1, questions: [] };
  }

  function normalizeBlocks(raw) {
    return raw.map((b) => ({
      client_key: b.client_key || uid(),
      title: b.title || "",
      weight: b.weight === undefined || b.weight === null ? 1 : b.weight,
      questions: Array.isArray(b.questions)
        ? b.questions.map((q) => ({
            client_key: q.client_key || uid(),
            title: q.title || "",
            description: q.description || "",
            scale_least: q.scale_least === undefined || q.scale_least === null ? 1 : q.scale_least,
            scale_most: q.scale_most === undefined || q.scale_most === null ? 6 : q.scale_most,
            required: q.required === undefined ? true : !!q.required,
            levels: Array.isArray(q.levels) ? q.levels.map((l) => Object.assign({}, l)) : null,
          }))
        : [],
    }));
  }

  let blocks = [];
  try {
    const seed = JSON.parse(document.getElementById("review-blocks-data").textContent);
    if (Array.isArray(seed) && seed.length) blocks = normalizeBlocks(seed);
  } catch (e) {
    /* malformed existing JSON -- start from an empty builder rather than crash */
  }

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

  // Rubric levels (rubric leagues only): each level is a range of points (from, and an optional
  // "to"; without one it runs up to the next level) with a description shown to the reviewer
  // above the score bar. Levels keep any other keys they carry.
  function renderLevels(node, question) {
    node.querySelector("[data-rubric-levels-box]").hidden = false;
    const list = node.querySelector("[data-levels-list]");
    function numberInput(value, label, onValue) {
      const input = document.createElement("input");
      input.type = "number";
      input.step = "1";
      input.className = "form-control form-control-sm";
      input.style.maxWidth = "5.5rem";
      input.setAttribute("aria-label", label);
      input.placeholder = label;
      input.value = value === undefined || value === null ? "" : value;
      input.addEventListener("input", () => {
        const v = parseInt(input.value, 10);
        onValue(Number.isFinite(v) ? v : null);
      });
      return input;
    }
    function drawRows() {
      list.innerHTML = "";
      if ((question.levels || []).length) {
        const head = document.createElement("div");
        head.className = "d-flex gap-2 mb-1 small muted";
        head.innerHTML = '<span style="flex:0 0 5.5rem">From</span>' +
          '<span style="flex:0 0 5.5rem">To</span><span class="flex-grow-1">Description</span>';
        list.appendChild(head);
      }
      (question.levels || []).forEach((level, li) => {
        const row = document.createElement("div");
        row.className = "d-flex gap-2 mb-1 align-items-center";
        const from = numberInput(level.points, "From", (v) => { level.points = v === null ? 0 : v; });
        const to = numberInput(level.to, "To", (v) => {
          if (v === null) delete level.to; else level.to = v;
        });
        to.title = "Last number of the range; empty: up to the next level";
        const description = document.createElement("input");
        description.type = "text";
        description.className = "form-control form-control-sm flex-grow-1";
        description.placeholder = "What this range means";
        description.setAttribute("aria-label", "Level description");
        description.value = level.description || "";
        description.addEventListener("input", () => {
          if (description.value) level.description = description.value; else delete level.description;
        });
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "btn btn-sm btn-outline-danger";
        remove.textContent = "\u00d7";
        remove.title = "Remove level";
        remove.addEventListener("click", () => {
          question.levels.splice(li, 1);
          if (!question.levels.length) question.levels = null;
          drawRows();
        });
        row.append(from, to, description, remove);
        list.appendChild(row);
      });
    }
    node.querySelector("[data-add-level]").addEventListener("click", () => {
      question.levels = question.levels || [];
      const top = question.levels.reduce(
        (m, l) => Math.max(m, Number(l.to ?? l.points) || 0), -1);
      question.levels.push({ points: top + 1 });
      drawRows();
    });
    drawRows();
  }

  function renderQuestion(block, question, qi, questionsListEl) {
    const node = questionTemplate.content.firstElementChild.cloneNode(true);
    linkLabels(node);

    const titleInput = node.querySelector("[data-question-title]");
    titleInput.value = question.title;
    titleInput.addEventListener("input", () => { question.title = titleInput.value; });

    const descInput = node.querySelector("[data-question-description]");
    descInput.value = question.description;
    descInput.addEventListener("input", () => { question.description = descInput.value; });

    const leastInput = node.querySelector("[data-scale-least]");
    const mostInput = node.querySelector("[data-scale-most]");
    leastInput.value = question.scale_least;
    mostInput.value = question.scale_most;
    leastInput.addEventListener("input", () => {
      const v = parseInt(leastInput.value, 10);
      question.scale_least = Number.isFinite(v) ? v : 1;
    });
    mostInput.addEventListener("input", () => {
      const v = parseInt(mostInput.value, 10);
      question.scale_most = Number.isFinite(v) ? v : 6;
    });

    const requiredInput = node.querySelector("[data-question-required]");
    requiredInput.checked = !!question.required;
    requiredInput.addEventListener("change", () => { question.required = requiredInput.checked; });

    renderLevels(node, question);

    node.querySelector('[data-move-question="-1"]').addEventListener("click", () => moveItem(block.questions, qi, -1));
    node.querySelector('[data-move-question="1"]').addEventListener("click", () => moveItem(block.questions, qi, 1));
    node.querySelector("[data-remove-question]").addEventListener("click", () => {
      block.questions.splice(qi, 1);
      render();
    });

    questionsListEl.appendChild(node);
  }

  function renderBlock(block, bi) {
    const node = blockTemplate.content.firstElementChild.cloneNode(true);
    linkLabels(node);

    const titleInput = node.querySelector("[data-block-title]");
    titleInput.value = block.title;
    titleInput.addEventListener("input", () => { block.title = titleInput.value; });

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
        .confirm({ title: "Remove this block?", body: "Remove this block, all its rubric questions and the reviewer assignments for it? Scores already given for it stop counting.", action: "Remove", danger: true })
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
    blocksListEl.innerHTML = "";
    if (!blocks.length) {
      const empty = document.createElement("div");
      empty.className = "panel-empty";
      empty.textContent = 'No review blocks yet -- click "+ Add block" to start.';
      blocksListEl.appendChild(empty);
    }
    blocks.forEach((block, bi) => renderBlock(block, bi));
  }

  addBlockBtn.addEventListener("click", () => {
    blocks.push(newBlock());
    render();
  });

  function serialize() {
    return blocks.map((block) => ({
      client_key: block.client_key,
      title: block.title,
      weight: block.weight,
      questions: block.questions.map((q) => ({
        client_key: q.client_key,
        title: q.title,
        description: q.description,
        scale_least: q.scale_least,
        scale_most: q.scale_most,
        required: !!q.required,
        levels: q.levels && q.levels.length ? q.levels : null,
      })),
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
        rcj.dialog.info({ title: "Cannot switch to the visual editor", body: "That JSON doesn't parse (" + e.message + "). Fix it or it will be declined on save." });
        return;
      }
      if (!Array.isArray(parsed)) {
        rcj.dialog.info({ title: "Cannot switch to the visual editor", body: "Top level must be a JSON array of blocks." });
        return;
      }
      // normalizeBlocks would crash on a null block or question and turn a
      // missing or non-list `questions` into [], so the next save would drop
      // those questions; keep such JSON in the raw editor instead. Same rule
      // as `_builder_can_load` in documents/submit.py.
      const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
      const loadable = parsed.every(
        (b) => isObject(b) && Array.isArray(b.questions) && b.questions.every(isObject)
      );
      if (!loadable) {
        rcj.dialog.info({ title: "Cannot switch to the visual editor", body:
          "Every block and question must be a JSON object, and every block needs a questions list. Fix it in the JSON editor." });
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

  const editorModeInput = root.querySelector("[data-rubric-editor-mode]");

  root.closest("form").addEventListener("submit", () => {
    if (!jsonModeActive) {
      jsonTextarea.value = JSON.stringify(serialize());
    }
    // Tells the server which editor wrote rubric_json, so a failed raw-JSON
    // save reopens in the raw editor instead of the lossy visual builder.
    editorModeInput.value = jsonModeActive ? "json" : "visual";
  });

  render();
  // A failed save the builder cannot load (or one made in the raw editor):
  // the server put the submitted text in the textarea, so open it there.
  if (root.hasAttribute("data-start-json")) showJsonMode();
})();
