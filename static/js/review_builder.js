/**
 * The rubric builder (documents/_review_builder.html): every question is a scale with bounds and,
 * optionally, levels. It saves `rubric_json`. A block and a question keep the `client_key` they
 * were given here: `sync_review_blocks` in documents/rubric.py matches the posted tree to the
 * saved rows by it.
 */
(function () {
  "use strict";

  const { mount, bind, wholeNumber, uid } = window.BuilderCommon;
  const el = rcj.el;

  // One level: a range of points (without a "to" it runs up to the next level) and a description,
  // shown to the reviewer above the score bar.
  const LEVEL_ROW = `
    <input type="number" step="1" class="form-control form-control-sm" style="max-width: 5.5rem" aria-label="From" placeholder="From" data-level-from>
    <input type="number" step="1" class="form-control form-control-sm" style="max-width: 5.5rem" aria-label="To" placeholder="To" title="Last number of the range; empty: up to the next level" data-level-to>
    <input type="text" class="form-control form-control-sm flex-grow-1" aria-label="Level description" placeholder="What this range means" data-level-description>
    <button type="button" class="btn btn-sm btn-outline-danger" title="Remove level">×</button>`;
  const LEVELS_HEAD = '<span style="flex:0 0 5.5rem">From</span><span style="flex:0 0 5.5rem">To</span><span class="flex-grow-1">Description</span>';

  function renderLevels(node, question) {
    const list = node.querySelector("[data-levels-list]");

    function levelRow(level, i) {
      const row = el("div", { class: "d-flex gap-2 mb-1 align-items-center" });
      row.innerHTML = LEVEL_ROW;
      bind(row.querySelector("[data-level-from]"), level, "points", wholeNumber(0));
      // Emptied, the key is undefined, so the saved JSON leaves it out.
      bind(row.querySelector("[data-level-to]"), level, "to", wholeNumber(undefined));
      bind(row.querySelector("[data-level-description]"), level, "description", (text) => text || undefined);
      row.querySelector("button").addEventListener("click", () => {
        question.levels.splice(i, 1);
        if (!question.levels.length) question.levels = null;
        draw();
      });
      return row;
    }

    function draw() {
      list.replaceChildren();
      if (!question.levels) return;
      const head = el("div", { class: "d-flex gap-2 mb-1 small muted" });
      head.innerHTML = LEVELS_HEAD;
      list.append(head, ...question.levels.map(levelRow));
    }

    node.querySelector("[data-add-level]").addEventListener("click", () => {
      question.levels = question.levels || [];
      const top = Math.max(-1, ...question.levels.map((l) => Number(l.to ?? l.points) || 0));
      question.levels.push({ points: top + 1 });
      draw();
    });
    node.querySelector("[data-rubric-levels-box]").hidden = false;
    draw();
  }

  mount({
    prefix: "review-",
    blockKey: "client_key",
    normalizeQuestion: (q) => ({
      client_key: q.client_key || uid(),
      title: q.title || "",
      description: q.description || "",
      scale_least: q.scale_least ?? 1,
      scale_most: q.scale_most ?? 6,
      required: q.required === undefined || !!q.required,
      // A level keeps any other keys it carries.
      levels: Array.isArray(q.levels) && q.levels.length ? q.levels.map((l) => ({ ...l })) : null,
    }),
    renderQuestion(node, question) {
      bind(node.querySelector("[data-question-description]"), question, "description");
      bind(node.querySelector("[data-scale-least]"), question, "scale_least", wholeNumber(1));
      bind(node.querySelector("[data-scale-most]"), question, "scale_most", wholeNumber(6));
      renderLevels(node, question);
    },
    emptyText: 'No review blocks yet -- click "+ Add block" to start.',
    removeText: "Remove this block, all its rubric questions and the reviewer assignments for it? Scores already given for it stop counting.",
    modeInput: "[data-rubric-editor-mode]",
  });
})();
