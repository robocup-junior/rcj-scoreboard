/**
 * The visual editor of a list of blocks of questions, with its "Edit as JSON" switch. The document
 * builder (document_builder.js) and the rubric builder (review_builder.js) each mount it with
 * their own kind of question. One global, `BuilderCommon`.
 *
 * The blocks are the single source of truth: typing changes them in place (no re-render, so focus
 * stays), a structural change (add, remove, reorder) draws the list again. The form's submit
 * writes them as JSON into the builder's textarea; the server validates them.
 */
(function (root) {
  "use strict";

  function uid() {
    if (root.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "id-" + Math.random().toString(36).slice(2) + Date.now().toString(36);
  }

  /** A new element: `on…` attributes are listeners, `true` is a bare attribute, `false` leaves it out. */
  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([key, value]) => {
      if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else if (value !== false) node.setAttribute(key, value === true ? "" : value);
    });
    node.append(...children);
    return node;
  }

  /** Show `object[key]` in `input` and keep it up to date with what is typed (`parse(text)`) or ticked. */
  function bind(input, object, key, parse = (text) => text) {
    if (input.type === "checkbox") {
      input.checked = !!object[key];
      input.addEventListener("change", () => { object[key] = input.checked; });
    } else {
      input.value = object[key] ?? "";
      input.addEventListener("input", () => { object[key] = parse(input.value); });
    }
  }

  /** A parser for `bind`: the whole number typed, or `fallback` for no number or one below `min`. */
  const wholeNumber = (fallback, min = -Infinity) => (text) => {
    const number = parseInt(text, 10);
    return number >= min ? number : fallback;
  };

  function parseWeight(text) {
    const weight = parseFloat(text);
    return Number.isFinite(weight) ? weight : 1;
  }

  // Tie each cloned label to the control next to it: the templates cannot carry a static
  // `for`, the ids must be unique per clone. One counter for both builders on a page.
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

  function cloneOf(template) {
    const node = template.content.firstElementChild.cloneNode(true);
    linkLabels(node);
    return node;
  }

  // Whether the visual editor can hold `blocks`: it would crash on a null block or question and drop
  // a missing or non-list `questions`. Same rule as `builder_can_load` in documents/blocks.py.
  function loadable(blocks) {
    const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
    return blocks.every((b) => isObject(b) && Array.isArray(b.questions) && b.questions.every(isObject));
  }

  /**
   * Run the builder in `[data-<prefix>block-builder]`; does nothing on a page without one. Its card
   * templates and its seed JSON carry the same prefix (`data-<prefix>block-template`,
   * `data-<prefix>question-template`, `#<prefix>blocks-data`).
   *   prefix               "" or "review-"
   *   blockKey             the key of a block's id
   *   normalizeQuestion    (raw) -> the question the builder edits; of `{}`, a new question
   *   renderQuestion       (node, question, render) fills the card's own fields: the builder does the
   *                        title, the Required tick and the move and remove buttons
   *   serializeQuestion    (question) -> what is saved; without it, the question as it is
   *   omitsDefaultWeight   a block's weight is written only when it is not 1
   *   emptyText, removeText  the line of an empty builder; the question before a block is removed
   *   modeInput            selector of the form's hidden field that says which editor wrote the JSON,
   *                        so a failed raw-JSON save reopens in the raw editor
   */
  function mount(o) {
    const builder = document.querySelector(`[data-${o.prefix}block-builder]`);
    if (!builder) return;
    const blockTemplate = document.querySelector(`template[data-${o.prefix}block-template]`);
    const questionTemplate = document.querySelector(`template[data-${o.prefix}question-template]`);
    const list = builder.querySelector("[data-blocks-list]");
    const addBlock = builder.querySelector("[data-add-block]");
    const toggle = builder.querySelector("[data-toggle-json]");
    const jsonPanel = builder.querySelector("[data-json-fallback]");
    const textarea = builder.querySelector("[data-json-textarea]");
    const form = builder.closest("form");
    let blocks = [];
    let jsonMode = false;

    const normalizeBlock = (raw) => ({
      id: raw[o.blockKey] || uid(),
      title: raw.title || "",
      weight: raw.weight ?? 1,
      questions: raw.questions.map(o.normalizeQuestion),
    });

    const serialize = () => blocks.map((block) => ({
      [o.blockKey]: block.id,
      title: block.title,
      // JSON leaves an undefined key out.
      weight: o.omitsDefaultWeight && block.weight === 1 ? undefined : block.weight,
      questions: o.serializeQuestion ? block.questions.map(o.serializeQuestion) : block.questions,
    }));

    // The two move buttons (`data-move-<what>`) of the card of items[i].
    function wireMoves(node, what, items, i) {
      [-1, 1].forEach((delta) => {
        node.querySelector(`[data-move-${what}="${delta}"]`).addEventListener("click", () => {
          const j = i + delta;
          if (j < 0 || j >= items.length) return;
          [items[i], items[j]] = [items[j], items[i]];
          render();
        });
      });
    }

    function questionCard(question, i, questions) {
      const node = cloneOf(questionTemplate);
      bind(node.querySelector("[data-question-title]"), question, "title");
      bind(node.querySelector("[data-question-required]"), question, "required");
      wireMoves(node, "question", questions, i);
      node.querySelector("[data-remove-question]").addEventListener("click", () => {
        questions.splice(i, 1);
        render();
      });
      o.renderQuestion(node, question, render);
      return node;
    }

    function blockCard(block, i) {
      const node = cloneOf(blockTemplate);
      bind(node.querySelector("[data-block-title]"), block, "title");
      bind(node.querySelector("[data-block-weight]"), block, "weight", parseWeight);
      wireMoves(node, "block", blocks, i);
      node.querySelector("[data-remove-block]").addEventListener("click", async () => {
        if (!(await rcj.dialog.confirm({ title: "Remove this block?", body: o.removeText, action: "Remove", danger: true }))) return;
        blocks.splice(i, 1);
        render();
      });
      node.querySelector("[data-questions-list]").append(...block.questions.map(questionCard));
      node.querySelector("[data-add-question]").addEventListener("click", () => {
        block.questions.push(o.normalizeQuestion({}));
        render();
      });
      return node;
    }

    function render() {
      list.replaceChildren(...(blocks.length ? blocks.map(blockCard) : [el("div", { class: "panel-empty" }, o.emptyText)]));
    }

    function setMode(json) {
      jsonMode = json;
      list.style.display = json ? "none" : "";
      addBlock.style.display = json ? "none" : "";
      jsonPanel.style.display = json ? "" : "none";
      toggle.textContent = json ? "Edit visually" : "Edit as JSON";
    }

    // Why the visual editor cannot take the JSON in the textarea; "" once it has taken it.
    function loadText() {
      let parsed;
      try {
        parsed = JSON.parse(textarea.value || "[]");
      } catch (e) {
        return "That JSON doesn't parse (" + e.message + "). Fix it or it will be declined on save.";
      }
      if (!Array.isArray(parsed)) return "Top level must be a JSON array of blocks.";
      if (!loadable(parsed)) {
        return "Every block and question must be a JSON object, and every block needs a questions list. Fix it in the JSON editor.";
      }
      blocks = parsed.map(normalizeBlock);
      render();
      return "";
    }

    toggle.addEventListener("click", () => {
      if (!jsonMode) {
        textarea.value = JSON.stringify(serialize(), null, 2);
        setMode(true);
        return;
      }
      const refusal = loadText();
      if (refusal) rcj.dialog.info({ title: "Cannot switch to the visual editor", body: refusal });
      else setMode(false);
    });

    addBlock.addEventListener("click", () => {
      blocks.push(normalizeBlock({ questions: [] }));
      render();
    });

    form.addEventListener("submit", () => {
      if (!jsonMode) textarea.value = JSON.stringify(serialize());
      form.querySelector(o.modeInput).value = jsonMode ? "json" : "visual";
    });

    const seed = JSON.parse(document.getElementById(o.prefix + "blocks-data").textContent);
    if (Array.isArray(seed) && loadable(seed)) blocks = seed.map(normalizeBlock);
    render();
    // JSON the builder cannot load, or a failed save from the raw editor: the server put the text in
    // the textarea, so open it there.
    if (builder.hasAttribute("data-start-json")) setMode(true);
  }

  root.BuilderCommon = { mount, bind, wholeNumber, el, uid };
})(window);
