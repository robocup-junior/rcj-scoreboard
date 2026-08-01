/**
 * Rescue Simulation judge UI.
 *
 * Ported behaviour from the source CMS's
 * public/javascripts/judge/simulation_2026.js ddController, scoped down
 * to what that controller actually does (it has no tile/event log --
 * see rescue/judging_simulation.py's module docstring for the full
 * finding):
 *
 *  - A running stopwatch (tick()/toggleTime(), simulation_2026.js:129-166)
 *    that fills the minutes/seconds inputs while running and can be
 *    stopped/reset. This port omits the source's audio cues
 *    (window.AudioContext/playSound) and its 10-minute auto-stop --
 *    the clamp on save is enforced server-side in
 *    rescue.judging.calculate_simulation_score instead, and the
 *    live preview below mirrors that same clamp so the judge sees it
 *    coming.
 *  - A live score display (simulation_2026.pug:30, `{{score}}`). The
 *    source recomputes nothing (score is whatever the judge typed) --
 *    this port adds a real "live preview" that mirrors
 *    calculate_simulation_score's two clamps (score floor at -1000,
 *    time capped at the map's duration) so the number the judge sees
 *    while typing matches what "Finish & Save" will actually persist.
 *
 * Deliberately out of scope (see the task's assignment): audio
 * feedback, the pre-start checkTeam/checkRound/checkMember checklist
 * gate, cookie-persisted state, multi-run batch queue, websocket sync.
 */
(function () {
  "use strict";

  const root = document.querySelector("[data-simulation-judge]");
  if (!root) {
    return;
  }

  const form = root.querySelector("[data-simulation-judge-form]");
  const scoreInput = form.querySelector("[name=score]");
  const minutesInput = form.querySelector("[name=minutes]");
  const secondsInput = form.querySelector("[name=seconds]");
  const clockDisplay = root.querySelector("[data-clock-display]");
  const clockToggle = root.querySelector("[data-clock-toggle]");
  const clockReset = root.querySelector("[data-clock-reset]");
  const livePreview = root.querySelector("[data-live-preview]");

  const maxTimeRaw = root.dataset.maxTimeSeconds;
  const maxTimeSeconds = maxTimeRaw && maxTimeRaw.length ? parseInt(maxTimeRaw, 10) : null;

  const pad2 = (n) => String(n).padStart(2, "0");

  // ---- Stopwatch -----------------------------------------------------
  // Mirrors simulation_2026.js's prevTime/startUnixTime/tick pattern:
  // elapsed time accumulates across start/stop cycles rather than
  // resetting, so a judge who pauses briefly doesn't lose progress.

  let running = false;
  let intervalId = null;
  let elapsedMsAtStart = 0;
  let startWallClock = 0;

  function currentElapsedMs() {
    if (!running) {
      return elapsedMsAtStart;
    }
    return elapsedMsAtStart + (Date.now() - startWallClock);
  }

  function syncInputsFromElapsed() {
    const totalSeconds = Math.floor(currentElapsedMs() / 1000);
    const minutes = Math.floor(totalSeconds / 60);
    const seconds = totalSeconds % 60;
    minutesInput.value = minutes;
    secondsInput.value = seconds;
    clockDisplay.textContent = pad2(minutes) + ":" + pad2(seconds);
    updateLivePreview();
  }

  function tick() {
    if (!running) {
      return;
    }
    syncInputsFromElapsed();
    intervalId = window.setTimeout(tick, 1000);
  }

  clockToggle.addEventListener("click", function () {
    if (running) {
      // Stop: fold elapsed time into the accumulator, matching
      // simulation_2026.js:159-165 (`prevTime = time` on stop).
      elapsedMsAtStart = currentElapsedMs();
      running = false;
      window.clearTimeout(intervalId);
      clockToggle.textContent = "Start";
      clockToggle.classList.remove("btn-danger");
      clockToggle.classList.add("btn-success");
    } else {
      startWallClock = Date.now();
      running = true;
      clockToggle.textContent = "Stop";
      clockToggle.classList.remove("btn-success");
      clockToggle.classList.add("btn-danger");
      tick();
    }
  });

  clockReset.addEventListener("click", function () {
    running = false;
    window.clearTimeout(intervalId);
    elapsedMsAtStart = 0;
    clockToggle.textContent = "Start";
    clockToggle.classList.remove("btn-danger");
    clockToggle.classList.add("btn-success");
    syncInputsFromElapsed();
  });

  // ---- Live preview ----------------------------------------------------
  // Client-side mirror of rescue.judging.calculate_simulation_score, kept
  // deliberately tiny (two clamps) and re-verified server-side on every
  // save -- this is a *display* convenience only, never trusted as the
  // authoritative score.

  function calculateSimulationScorePreview(score, minutes, seconds, maxSeconds) {
    const clampedScore = Math.max(Math.trunc(score) || 0, -1000);
    let totalSeconds = Math.max((Math.trunc(minutes) || 0) * 60 + (Math.trunc(seconds) || 0), 0);
    if (maxSeconds !== null && maxSeconds !== undefined) {
      totalSeconds = Math.min(totalSeconds, Math.max(maxSeconds, 0));
    }
    return { rawScore: clampedScore, score: clampedScore, timeSeconds: totalSeconds };
  }

  function updateLivePreview() {
    const result = calculateSimulationScorePreview(
      scoreInput.value === "" ? 0 : Number(scoreInput.value),
      minutesInput.value === "" ? 0 : Number(minutesInput.value),
      secondsInput.value === "" ? 0 : Number(secondsInput.value),
      maxTimeSeconds
    );
    const minutesOut = Math.floor(result.timeSeconds / 60);
    const secondsOut = result.timeSeconds % 60;
    livePreview.textContent =
      "score " + result.score + " \u00b7 time " + pad2(minutesOut) + ":" + pad2(secondsOut);
  }

  [scoreInput, minutesInput, secondsInput].forEach(function (input) {
    input.addEventListener("input", updateLivePreview);
  });

  // Seed the stopwatch/preview from whatever the form was initialised
  // with (GET's initial= from the run's stored score/time).
  elapsedMsAtStart =
    ((parseInt(minutesInput.value, 10) || 0) * 60 + (parseInt(secondsInput.value, 10) || 0)) * 1000;
  clockDisplay.textContent = pad2(minutesInput.value || 0) + ":" + pad2(secondsInput.value || 0);
  updateLivePreview();
})();
