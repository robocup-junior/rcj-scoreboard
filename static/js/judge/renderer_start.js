/*
 * The Start page: its header and its fixed tiles, "f:st_name" (the team name), "f:st_team_photo" and
 * "f:st_robot_photo" (both removable), "f:st_inspection", "f:st_clock" (the run clock with Start clock)
 * and "f:st_actions" (No show and Advance). Registers RCJJudge.pages.start, RCJJudge.tiles["f:st_*"] and RCJJudge.start (the check
 * names and reasons app.js needs).
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  const U = J.util;
  const { esc, btn, linkBtn, pill, mmss } = U;

  const REASONS = {
    name: ["The name is different from the team's", "The name is misspelled"],
    team: ["The photo shows another team", "The photo is missing or unreadable"],
    robot: ["The robot is not the one in the photo", "The photo is missing or unreadable"],
  };
  const CHECKS = [["name", "Team name"], ["team", "Team photo"], ["robot", "Robot photo"]];
  // The photo checks are asked only where the league inspects and the screen on this device has the photo's tile;
  // a photo that does not exist cannot be confirmed.
  const checksFor = (ctx) => {
    const placed = new Set(J.Model.arrangement(ctx.b, "start", ctx.device).tiles.map((t) => t.ref));
    const inspects = (ctx.run.inspection || {}).state !== "none";
    return CHECKS.filter(([k]) => k === "name" || (inspects && placed.has(`f:st_${k}_photo`)));
  };
  const photoMissing = (run, k) => (k === "team" && !run.team_photo) || (k === "robot" && !run.robot_photo);

  const listed = (names) => (names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}` : names[0]);

  function photo(url, what) {
    return url ? `<img class="rj-photo" src="${esc(url)}" alt="${esc(what)}">` : `<div class="rj-photo rj-photo-none">No ${esc(what.toLowerCase())} yet</div>`;
  }

  function checkBody(ctx, key) {
    const run = ctx.run;
    if (key === "name") return `<div class="rj-bigname">${esc(run.team_name)}</div>`;
    return key === "team" ? photo(run.team_photo, "Team photo") : photo(run.robot_photo, "Robot photo");
  }

  // A card that blocks the run: red head, what is wrong, who fixes it, and Check again.
  function blockedCard(ctx, title, badge, body, lines, again) {
    return `<div class="rj-card is-bad"><h3>${title} ${pill(badge, "danger")}</h3>${body}${lines}${btn(ctx, "Check again", again, "rj-main", { always: true })}</div>`;
  }

  function checkCard(ctx, key, title) {
    const st = (ctx.s.start.checks || {})[key];
    const body = checkBody(ctx, key);
    const act = (a) => ({ a, k: key });
    if (photoMissing(ctx.run, key)) {
      return blockedCard(ctx, title, "✕ No photo", body, `<p><b>The run is blocked.</b> Ask the inspection desk to add the photo, then press Check again.</p>`, { a: "insp-again" });
    }
    if (st === "bad") {
      return blockedCard(ctx, title, "✕ Not correct", body, `<p><b>${esc((ctx.s.start.reasons || {})[key] || "")}</b></p><p><b>The run is blocked.</b> Ask the registration desk to fix it, then press Check again. A judge cannot override this.</p>`, act("check-again"));
    }
    if (ctx.s.ui && ctx.s.ui.asking === key) {
      const reasons = REASONS[key].map((text, i) => btn(ctx, esc(text), { a: "check-bad", k: key, i }, "rj-wide")).join("");
      return `<div class="rj-card"><h3>${title} · what is wrong?</h3>${body}<div class="rj-col">${reasons}${btn(ctx, "Cancel", { a: "check-ask", k: "" }, "rj-link rj-secondary")}</div></div>`;
    }
    const choose = st === "ok"
      ? btn(ctx, "Undo", act("check-undo"), "")
      : `${btn(ctx, "✓ That's correct", act("check-ok"), "rj-main rj-ok")}${btn(ctx, "Not correct…", act("check-ask"), "rj-main")}`;
    return `<div class="rj-card ${st === "ok" ? "is-good" : ""}"><h3>${title} ${st === "ok" ? pill("✓ Confirmed", "ok") : ""}</h3>${body}<div class="rj-row">${choose}</div></div>`;
  }

  function inspectionCard(ctx) {
    const i = ctx.run.inspection || { state: "none" };
    if (i.state === "none") return "";
    const open = i.url ? linkBtn(ctx, "Open the inspection", i.url, "") : "";
    if (i.state === "passed") return `<div class="rj-card is-good"><h3>Inspection ${pill("✓ Passed", "ok")}</h3><p class="rj-note">${esc(i.message || "Set by the inspection desk. You cannot change it.")}</p></div>`;
    const again = btn(ctx, "Check again", { a: "insp-again" }, "rj-main", { always: true });
    const word = i.state === "missing" ? "Not inspected" : "Not passed";
    return `<div class="rj-card${i.blocked ? " is-bad" : ""}"><h3>Inspection ${pill(`${i.blocked ? "✕" : "⚠"} ${word}`, i.blocked ? "danger" : "warn")}</h3><p><b>${esc(i.message || "The inspection desk has not passed this robot.")}</b></p>${i.blocked ? `<p><b>The run is blocked.</b> Send the team to the inspection desk, then press Check again.</p>` : `<p>This does not block the run.</p>`}<div class="rj-row">${again}${open}</div></div>`;
  }

  // Why Advance is off: the first thing the judge has to do, or "" when it is on.
  function advanceBlock(ctx) {
    const checks = ctx.s.start.checks || {};
    const i = ctx.run.inspection || {};
    const mine = checksFor(ctx);
    if (mine.some(([k]) => checks[k] === "bad" || photoMissing(ctx.run, k)) || i.blocked) return "Blocked: fix the red items first.";
    if (!mine.every(([k]) => checks[k] === "ok")) return `Confirm ${listed(mine.map(([, t]) => `the ${t.toLowerCase()}`))} first.`;
    return "";
  }

  J.tiles["f:st_name"] = (ctx) => {
    const checks = ctx.s.start.checks || {};
    const open = checksFor(ctx).map(([k]) => k).filter((k) => checks[k] !== "ok" && checks[k] !== "bad" && !photoMissing(ctx.run, k));
    const confirmAll = open.length ? btn(ctx, "Confirm all", { a: "check-all", k: open.join(",") }, "") : "";
    return `<div class="rj-row rj-between"><h2>Check the team</h2>${confirmAll}</div>${checkCard(ctx, "name", "Team name")}`;
  };

  // A photo's tile: empty (the judge's grid then leaves it out) where the league does not inspect.
  const photoTile = (key, title) => (ctx) => ((ctx.run.inspection || {}).state === "none" ? "" : checkCard(ctx, key, title));
  J.tiles["f:st_team_photo"] = photoTile("team", "Team photo");
  J.tiles["f:st_robot_photo"] = photoTile("robot", "Robot photo");
  J.tiles["f:st_inspection"] = inspectionCard;

  J.tiles["f:st_clock"] = (ctx) => {
    const { run, b, s } = ctx;
    const now = ctx.nowMs();
    const lim = b.limit;
    const over = U.limitReached(b, s, now);
    const sched = run.scheduled_iso ? Date.parse(run.scheduled_iso) : 0;
    return `<div class="rj-card">${over ? `<div class="rj-banner is-bad">✕ The time limit of ${mmss(lim)} is reached. If the team is not here, mark No show.</div>` : ""}<h2>Run clock</h2>
      <div class="rj-kv"><span>Scheduled</span><b>${esc(run.scheduled_label || "")}${sched ? ` · <span data-late>${esc(U.lateText(sched, now))}</span>` : ""}</b></div>
      <div class="rj-kv"><span>Time limit</span><b>${lim == null ? "No limit" : `${mmss(lim)} · from the rules`}</b></div>
      ${U.clockBlock(ctx, true)}
      <p class="rj-note">The clock can run before the team arrives. Once started it cannot be paused or reset.</p></div>`;
  };

  J.tiles["f:st_actions"] = (ctx) => {
    const over = U.limitReached(ctx.b, ctx.s, ctx.nowMs());
    const noShow = btn(ctx, "No show", { a: "no-show" }, `rj-main rj-wide ${over ? "rj-danger" : "rj-danger-o"}`);
    const why = advanceBlock(ctx);
    const adv = btn(ctx, "Team is here · start scoring →", { a: "advance" }, "rj-main rj-fill rj-wide", { disabled: !!why });
    return `<div class="rj-col rj-actions">${noShow}${adv}${why && !ctx.ro ? `<p class="rj-note">${why}</p>` : ""}</div>`;
  };

  J.pages.start = (ctx) => {
    const { run } = ctx;
    const back = !ctx.design && !ctx.frame && run.urls.schedule ? linkBtn(ctx, "← My schedule", run.urls.schedule, "") : "";
    // The committee's confirmed notes on the team.
    const notes = (run.notes || []).length ? `<div class="rj-banner rj-notes"><b>Team notes</b><ul>${run.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul></div>` : "";
    return ctx.screen(`${U.head(ctx, run.team_name, U.runSub(run) + (run.scheduled_label ? ` · scheduled ${run.scheduled_label}` : ""), U.syncPill(ctx), back)}${U.lockedBanner(ctx)}${notes}${ctx.grid(ctx)}`);
  };

  J.start = { REASONS, photoMissing };
})(window);
