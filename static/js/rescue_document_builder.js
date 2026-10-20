/**
 * Visual block/question builder for RescueDocumentConfig, replacing the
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

  const FILE_TYPES = new Set(["picture", "movie", "pdf", "zip"]);

  function uid() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "id-" + Math.random().toString(36).slice(2) + Date.now().toString(36);
  }

  function newQuestion() {
    return { question_id: uid(), type: "input", title: "", required: false };
  }

  function newBlock() {
    return { block_id: uid(), title: "", weight: 1, questions: [] };
  }

  let blocks = [];
  try {
    const seed = JSON.parse(document.getElementById("blocks-data").textContent);
    if (Array.isArray(seed) && seed.length) {
      blocks = seed.map((b) => ({
        block_id: b.block_id || uid(),
        title: b.title || "",
        weight: b.weight === undefined || b.weight === null ? 1 : b.weight,
        questions: Array.isArray(b.questions)
          ? b.questions.map((q) => ({
              question_id: q.question_id || uid(),
              type: q.type || "input",
              title: q.title || "",
              required: !!q.required,
              max_length: q.max_length ?? null,
              scale: q.scale && typeof q.scale === "object" ? { ...q.scale } : undefined,
              options: Array.isArray(q.options) ? q.options.map((o) => ({ ...o })) : undefined,
            }))
          : [],
      }));
    }
  } catch (e) {
    /* malformed existing JSON -- start from an empty builder rather than crash */
  }

  function renderOptions(question, optionsListEl) {
    optionsListEl.innerHTML = "";
    (question.options || []).forEach((option, oi) => {
      const node = optionTemplate.content.firstElementChild.cloneNode(true);
      const labelInput = node.querySelector("[data-option-label]");
      labelInput.value = option.label || "";
      labelInput.addEventListener("input", () => {
        option.label = labelInput.value;
      });
      node.querySelector('[data-move-option="-1"]').addEventListener("click", () => {
        if (oi === 0) return;
        const arr = question.options;
        [arr[oi - 1], arr[oi]] = [arr[oi], arr[oi - 1]];
        render();
      });
      node.querySelector('[data-move-option="1"]').addEventListener("click", () => {
        const arr = question.options;
        if (oi === arr.length - 1) return;
        [arr[oi], arr[oi + 1]] = [arr[oi + 1], arr[oi]];
        render();
      });
      node.querySelector("[data-remove-option]").addEventListener("click", () => {
        question.options.splice(oi, 1);
        render();
      });
      optionsListEl.appendChild(node);
    });
  }

  function renderQuestion(block, question, qi, questionsListEl) {
    const node = questionTemplate.content.firstElementChild.cloneNode(true);

    const typeSelect = node.querySelector("[data-question-type]");
    typeSelect.value = question.type;
    typeSelect.addEventListener("change", () => {
      question.type = typeSelect.value;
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

    node.querySelector('[data-move-question="-1"]').addEventListener("click", () => {
      if (qi === 0) return;
      const arr = block.questions;
      [arr[qi - 1], arr[qi]] = [arr[qi], arr[qi - 1]];
      render();
    });
    node.querySelector('[data-move-question="1"]').addEventListener("click", () => {
      const arr = block.questions;
      if (qi === arr.length - 1) return;
      [arr[qi], arr[qi + 1]] = [arr[qi + 1], arr[qi]];
      render();
    });
    node.querySelector("[data-remove-question]").addEventListener("click", () => {
      block.questions.splice(qi, 1);
      render();
    });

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

    node.querySelector('[data-move-block="-1"]').addEventListener("click", () => {
      if (bi === 0) return;
      [blocks[bi - 1], blocks[bi]] = [blocks[bi], blocks[bi - 1]];
      render();
    });
    node.querySelector('[data-move-block="1"]').addEventListener("click", () => {
      if (bi === blocks.length - 1) return;
      [blocks[bi], blocks[bi + 1]] = [blocks[bi + 1], blocks[bi]];
      render();
    });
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
    if (!blocks.length) {
      const empty = document.createElement("div");
      empty.className = "panel-empty";
      empty.textContent = 'No blocks yet -- click "+ Add block" to start.';
      blocksListEl.appendChild(empty);
    }
    blocks.forEach((block, bi) => renderBlock(block, bi));
  }

  addBlockBtn.addEventListener("click", () => {
    blocks.push(newBlock());
    render();
  });

  function serialize() {
    return blocks.map((block) => {
      const out = { block_id: block.block_id, title: block.title, weight: block.weight, questions: [] };
      out.questions = block.questions.map((q) => {
        const qOut = { question_id: q.question_id, type: q.type, title: q.title };
        if (q.type !== "explanationOnly") qOut.required = !!q.required;
        if (q.type === "input" && q.max_length) qOut.max_length = q.max_length;
        if (q.type === "scale") qOut.scale = { least: q.scale.least, most: q.scale.most };
        if (q.type === "select") qOut.options = (q.options || []).map((o) => ({ key: o.key, label: o.label }));
        return qOut;
      });
      return out;
    });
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
        alert("Top level must be a JSON array of blocks.");
        return;
      }
      // The visual editor would crash on a null block or question and drop
      // a non-list `questions`; keep such JSON in the raw editor instead.
      const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
      const loadable = parsed.every(
        (b) =>
          isObject(b) &&
          (b.questions === undefined ||
            (Array.isArray(b.questions) && b.questions.every(isObject)))
      );
      if (!loadable) {
        alert(
          "Every block and question must be a JSON object, and questions must be a list. Fix it in the JSON editor."
        );
        return;
      }
      blocks = parsed.map((b) => ({
        block_id: b.block_id || uid(),
        title: b.title || "",
        weight: b.weight === undefined || b.weight === null ? 1 : b.weight,
        questions: Array.isArray(b.questions)
          ? b.questions.map((q) => ({
              question_id: q.question_id || uid(),
              type: q.type || "input",
              title: q.title || "",
              required: !!q.required,
              max_length: q.max_length ?? null,
              scale: q.scale && typeof q.scale === "object" ? { ...q.scale } : undefined,
              options: Array.isArray(q.options) ? q.options.map((o) => ({ ...o })) : undefined,
            }))
          : [],
      }));
      blocksListEl.style.display = "";
      root.querySelector("[data-add-block]").style.display = "";
      jsonFallbackEl.style.display = "none";
      toggleBtn.textContent = "Edit as JSON";
      jsonModeActive = false;
      render();
    }
  });

  const editorModeInput = document.querySelector("[data-editor-mode]");

  document.getElementById("document-config-form").addEventListener("submit", () => {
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
