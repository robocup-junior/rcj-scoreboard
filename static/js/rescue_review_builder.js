/**
 * Visual block/rubric-question builder for RescueReviewBlock/
 * RescueReviewQuestion (rescue.review's RescueReviewConfigView),
 * mirroring rescue_document_builder.js's add/remove/reorder pattern --
 * see that file's docstring for the shared conventions (plain text, no
 * i18n, JSON-fallback escape hatch). Simpler than the document builder:
 * every question here is a fixed scale (default 1-6, host-configurable
 * bounds) rubric item -- no per-type fields, no file/select types (this
 * is a review scoring config, not a team-facing submission form).
 *
 * POST contract: a single `name="blocks_json"` field carrying a JSON
 * array of blocks, each `{client_key, title, weight, questions: [
 * {client_key, title, description, scale_least, scale_most, required}
 * ]}`. `client_key` is minted once per block/question by this file
 * (`uid()`) and never regenerated -- it is the stable identity
 * `rescue.review.sync_review_blocks` diffs the posted tree against on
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
    return { client_key: uid(), title: "", description: "", scale_least: 1, scale_most: 6, required: true };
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

  function renderQuestion(block, question, qi, questionsListEl) {
    const node = questionTemplate.content.firstElementChild.cloneNode(true);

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

    questionsListEl.appendChild(node);
  }

  function renderBlock(block, bi) {
    const node = blockTemplate.content.firstElementChild.cloneNode(true);

    const titleInput = node.querySelector("[data-block-title]");
    titleInput.value = block.title;
    titleInput.addEventListener("input", () => { block.title = titleInput.value; });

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
      if (!confirm("Remove this block and all its rubric questions?")) return;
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
        alert("That JSON doesn't parse (" + e.message + "). Fix it or it will be rejected on save.");
        return;
      }
      if (!Array.isArray(parsed)) {
        alert("Top level must be a JSON array of blocks.");
        return;
      }
      // normalizeBlocks would crash on a null block or question and turn a
      // missing or non-list `questions` into [], so the next save would drop
      // those questions; keep such JSON in the raw editor instead. Same rule
      // as `_builder_can_load` in rescue/documents.py.
      const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
      const loadable = parsed.every(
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
      root.querySelector("[data-add-block]").style.display = "";
      jsonFallbackEl.style.display = "none";
      toggleBtn.textContent = "Edit as JSON";
      jsonModeActive = false;
      render();
    }
  });

  const editorModeInput = document.querySelector("[data-editor-mode]");

  document.getElementById("review-config-form").addEventListener("submit", () => {
    if (!jsonModeActive) {
      jsonTextarea.value = JSON.stringify(serialize());
    }
    // Tells the server which editor wrote blocks_json, so a failed raw-JSON
    // save reopens in the raw editor instead of the lossy visual builder.
    editorModeInput.value = jsonModeActive ? "json" : "visual";
  });

  render();
  // A failed save the builder cannot load (or one made in the raw editor):
  // the server put the submitted text in the textarea, so open it there.
  if (root.hasAttribute("data-start-json")) showJsonMode();
})();
