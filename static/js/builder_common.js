/**
 * What the document builder (document_builder.js) and the rubric builder (review_builder.js)
 * share: ids, label linking, reordering, the block list with its empty state, and the
 * visual/JSON toggle with the editor-mode field. One global, `BuilderCommon`.
 */
(function (root) {
  "use strict";

  function uid() {
    if (root.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "id-" + Math.random().toString(36).slice(2) + Date.now().toString(36);
  }

  // Tie each cloned label to the control next to it: the templates cannot carry a static
  // `for`, the ids must be unique per clone (V4-25). One counter for both builders on a page.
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

  // Swap arr[i] with its neighbour at i + delta (no-op at either end), then render.
  function moveItem(arr, i, delta, render) {
    const j = i + delta;
    if (j < 0 || j >= arr.length) return;
    [arr[i], arr[j]] = [arr[j], arr[i]];
    render();
  }

  // The block list: the empty-state line, then one card per block.
  function renderBlocks(listEl, blocks, emptyText, renderBlock) {
    listEl.innerHTML = "";
    if (!blocks.length) {
      const empty = document.createElement("div");
      empty.className = "panel-empty";
      empty.textContent = emptyText;
      listEl.appendChild(empty);
    }
    blocks.forEach((block, bi) => renderBlock(block, bi));
  }

  /**
   * The "Edit as JSON" switch. `o`: root (the builder element), serialize(), setBlocks(parsed)
   * (normalize and store), render(), modeInput (the hidden `data-*-editor-mode` field). Writes
   * the JSON textarea on the form's submit and tells the server which editor wrote it, so a
   * failed raw-JSON save reopens in the raw editor. Returns { showJsonMode }.
   */
  function mountJsonToggle(o) {
    const blocksListEl = o.root.querySelector("[data-blocks-list]");
    const addBlockBtn = o.root.querySelector("[data-add-block]");
    const toggleBtn = o.root.querySelector("[data-toggle-json]");
    const jsonFallbackEl = o.root.querySelector("[data-json-fallback]");
    const jsonTextarea = o.root.querySelector("[data-json-textarea]");
    let jsonModeActive = false;

    function showJsonMode() {
      blocksListEl.style.display = "none";
      addBlockBtn.style.display = "none";
      jsonFallbackEl.style.display = "";
      toggleBtn.textContent = gettext("Edit visually");
      jsonModeActive = true;
    }

    function refuse(body) {
      rcj.dialog.info({ title: gettext("Cannot switch to the visual editor"), body: body });
    }

    toggleBtn.addEventListener("click", () => {
      if (!jsonModeActive) {
        jsonTextarea.value = JSON.stringify(o.serialize(), null, 2);
        showJsonMode();
        return;
      }
      let parsed;
      try {
        parsed = JSON.parse(jsonTextarea.value || "[]");
      } catch (e) {
        refuse(interpolate(
          gettext("That JSON doesn't parse (%(error)s). Fix it or it will be declined on save."),
          { error: e.message }, true));
        return;
      }
      if (!Array.isArray(parsed)) {
        refuse(gettext("Top level must be a JSON array of blocks."));
        return;
      }
      // The visual editor would crash on a null block or question and drop a missing or
      // non-list `questions`; keep such JSON in the raw editor instead. Same rule as
      // `builder_can_load` in documents/blocks.py.
      const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
      const loadable = parsed.every(
        (b) => isObject(b) && Array.isArray(b.questions) && b.questions.every(isObject)
      );
      if (!loadable) {
        refuse(gettext("Every block and question must be a JSON object, and every block needs a questions list. Fix it in the JSON editor."));
        return;
      }
      o.setBlocks(parsed);
      blocksListEl.style.display = "";
      addBlockBtn.style.display = "";
      jsonFallbackEl.style.display = "none";
      toggleBtn.textContent = gettext("Edit as JSON");
      jsonModeActive = false;
      o.render();
    });

    o.root.closest("form").addEventListener("submit", () => {
      if (!jsonModeActive) jsonTextarea.value = JSON.stringify(o.serialize());
      o.modeInput.value = jsonModeActive ? "json" : "visual";
    });

    return { showJsonMode: showJsonMode };
  }

  function renderBlockCard(o, block, bi) {
    const node = o.blockTemplate.content.firstElementChild.cloneNode(true);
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
    node.querySelector('[data-move-block="-1"]').addEventListener("click", () => moveItem(o.blocks, bi, -1, o.render));
    node.querySelector('[data-move-block="1"]').addEventListener("click", () => moveItem(o.blocks, bi, 1, o.render));
    node.querySelector("[data-remove-block]").addEventListener("click", () => {
      rcj.dialog
        .confirm({ title: gettext("Remove this block?"), body: o.removeBody, action: pgettext("button", "Remove"), danger: true })
        .then((ok) => {
          if (!ok) return;
          o.blocks.splice(bi, 1);
          o.render();
        });
    });
    const questionsListEl = node.querySelector("[data-questions-list]");
    block.questions.forEach((question, qi) => o.renderQuestion(block, question, qi, questionsListEl));
    node.querySelector("[data-add-question]").addEventListener("click", () => {
      block.questions.push(o.newQuestion());
      o.render();
    });
    o.blocksListEl.appendChild(node);
  }

  root.BuilderCommon = { uid: uid, linkLabels: linkLabels, moveItem: moveItem, renderBlocks: renderBlocks, renderBlockCard: renderBlockCard, mountJsonToggle: mountJsonToggle };
})(window);
