// Live scores and game clocks. Fills every [data-live="<match id>"] and the page's
// [data-live-feed] indicator (soccer/templatetags/live_scores.py) from the WebSocket of
// soccer/services/live_socket.py, or by asking every 20 seconds while no WebSocket connects.
(() => {
  "use strict";

  const feed = document.querySelector("[data-live-feed]");
  if (!feed) return;

  const QUIET = 5000; // without news for this long, say how old the last is
  const DEAD = 7000; // the server sends something every 2 s; a socket this silent is gone
  const POLL = 20000;
  const PASS_EXPIRED = 4401;

  const places = new Map(); // match id -> its elements on this page
  const states = new Map(); // match id -> the newest state, as soccer/services/live_push.py sends it
  let offset = 0; // the server's clock minus performance.now()
  let ahead = 0; // the same without the time that messages travel, so a little too small
  let trip = 150; // that time: half of the quickest question and answer, in ms
  let heardFeed = 0; // performance.now() of the last message
  let failures = 0;
  let connected = false; // a socket has brought scores to this page
  let polling = 0;
  let started = false;
  let expired = false; // the pass: the next answer to poll() has a new one

  const random = (from, to) => from + Math.random() * (to - from);

  function el(name, className) {
    const element = document.createElement(name);
    element.className = className;
    return element;
  }

  function setText(element, text) {
    if (element.textContent !== text) element.textContent = text;
  }

  const calm = matchMedia("(prefers-reduced-motion: reduce)");
  function pulse(dot) {
    dot.getAnimations().forEach((animation) => animation.cancel());
    dot.animate(
      calm.matches
        ? [{ opacity: 0.4 }, { opacity: 1 }]
        : [
            { boxShadow: "0 0 0 0 currentColor", opacity: 1 },
            { boxShadow: "0 0 0 .45em transparent", opacity: 0.7 },
            { boxShadow: "0 0 0 0 transparent", opacity: 1 },
          ],
      { duration: 900, easing: "ease-out" },
    );
  }

  function ago(ms) {
    const seconds = Math.floor(ms / 1000);
    const minutes = Math.floor(seconds / 60);
    const hours = Math.floor(minutes / 60);
    const [n, text] = hours
      ? [hours, ngettext("last update %(n)s hour ago", "last update %(n)s hours ago", hours)]
      : minutes
        ? [minutes, ngettext("last update %(n)s minute ago", "last update %(n)s minutes ago", minutes)]
        : [seconds, ngettext("last update %(n)s second ago", "last update %(n)s seconds ago", seconds)];
    return interpolate(text, { n }, true);
  }

  // --- One match

  function build(place) {
    const dot = el("span", "live-dot");
    dot.setAttribute("aria-hidden", "true");
    place.append(dot, el("strong", "live-score"), el("span", "live-clock"));
    place.append(el("span", "live-tag"), el("span", "live-note"));
  }

  function clockText(state, now) {
    if (state.stage === "half_time") return gettext("half-time");
    if (state.stage === "full_time") return gettext("full time");
    if (state.stage === "pre") return gettext("not started");
    if (state.stage === "shootout") return gettext("shoot-out");
    // A game controller may not know the time left (MSL): then the clock runs uncapped.
    const cap = state.left === null ? Infinity : state.left;
    const passed = state.running ? Math.min(Math.max(now - state.as_of, 0), cap) : 0;
    const seconds = state.down
      ? Math.ceil((state.left - passed) / 1000)
      : Math.floor((state.ms + passed) / 1000);
    const time = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`; // not translated
    const extra = state.stage === "extra_time";
    const text = state.down
      ? extra ? gettext("%(time)s left extra time") : gettext("%(time)s left")
      : extra ? gettext("%(time)s extra time") : "%(time)s"; // not translated
    return interpolate(text, { time }, true);
  }

  // Other teams may play than planned. A [data-live-row] shows them where it has the planned ones
  // ([data-live-names]: "home", "away" or "both"); elsewhere they stand in the score itself.
  const planned = new WeakMap(); // the element of the names -> what the page had in it
  function drawNames(place, teams) {
    const lines = place.closest("[data-live-row]")?.querySelectorAll("[data-live-names]") ?? [];
    let changed = false;
    for (const line of lines) {
      const text = teams && { home: teams[0], away: teams[1], both: teams.join(" - ") }[line.dataset.liveNames];
      if (line.dataset.shown === (text ?? undefined)) continue;
      if (!planned.has(line)) planned.set(line, [...line.childNodes]);
      if (text) line.dataset.shown = text;
      else delete line.dataset.shown;
      line.replaceChildren(...(text ? [text] : planned.get(line)));
      changed = true;
    }
    if (changed) place.dispatchEvent(new CustomEvent("live:resized", { bubbles: true }));
    return lines.length > 0;
  }

  function draw(id) {
    const state = states.get(id);
    const now = performance.now() + offset;
    for (const place of places.get(id) ?? []) {
      if (!place.firstChild) build(place);
      const [, score, clock, tag, note] = place.children;
      const final = Boolean(state && state.final);
      if (state) {
        const quiet = now - state.seen;
        const goals = `${state.home}\u2013${state.away}`;
        const named = drawNames(place, state.teams);
        const [home, away] = state.teams || [];
        const all = state.teams && !named ? `${home} ${goals} ${away}` : goals;
        setText(score, final ? state.final : all);
        setText(clock, final ? "" : clockText(state, now));
        setText(tag, final ? gettext("final") : gettext("live, not final"));
        setText(note, final || quiet < QUIET ? "" : ago(quiet));
        place.classList.toggle("is-final", final);
        place.classList.toggle("is-quiet", Boolean(note.textContent));
      }
      if (place.hidden === Boolean(state)) {
        place.hidden = !state;
        place.parentElement.classList.toggle("has-live", Boolean(state));
        // A long team name next to it now has less room (static/js/venue_marquee.js).
        place.dispatchEvent(new CustomEvent("live:resized", { bubbles: true }));
      }
    }
  }

  function pulseMatch(id) {
    for (const place of places.get(id) ?? []) pulse(place.firstChild);
  }

  // --- The page's own indicator

  const feedDot = el("span", "live-dot");
  feedDot.setAttribute("aria-hidden", "true");
  const feedText = el("span", "live-feed-text");
  feed.append(feedDot, feedText);

  function drawFeed() {
    const quiet = performance.now() - heardFeed;
    const old = quiet >= QUIET;
    setText(feedText, old
      ? interpolate(gettext("Live scores: %(age)s"), { age: ago(quiet) }, true)
      : gettext("Live scores are not final"));
    feed.classList.toggle("is-quiet", old);
  }

  function tick() {
    if (heardFeed) {
      drawFeed();
      for (const id of states.keys()) draw(id);
    }
    // Wakes up right when a clock reaches its next second.
    const now = performance.now() + offset;
    let next = 250;
    for (const state of states.values()) {
      const shown = (state.down ? -state.left : state.ms) + now - state.as_of;
      if (state.running) next = Math.min(next, 1000 - (((shown % 1000) + 1000) % 1000));
    }
    setTimeout(tick, next + 1);
  }

  // --- What arrives

  function take(message, asked) {
    const at = performance.now();
    // Delays on the way only ever make the server's clock look behind. An old message counts
    // less with time, as the two clocks drift apart.
    const known = ahead - (at - heardFeed) / 5000;
    ahead = heardFeed ? Math.max(known, message.now - at) : message.now - at;
    if (asked) trip = Math.min(trip, (at - asked) / 2);
    offset = ahead + trip;
    heardFeed = at;
    feed.hidden = false;
    pulse(feedDot);
    drawFeed();
    if (message.all) {
      const named = new Set(message.states.map((state) => state.id));
      for (const id of [...states.keys()]) if (!named.has(id)) forget(id);
    }
    for (const state of message.states || []) {
      const old = states.get(state.id);
      states.set(state.id, state);
      draw(state.id);
      if (!old || old.seen !== state.seen) pulseMatch(state.id);
    }
    for (const id of message.heard || []) {
      const state = states.get(id);
      if (!state) continue;
      state.seen = message.now;
      draw(id);
      pulseMatch(id);
    }
    for (const id of message.gone || []) forget(id);
  }

  function forget(id) {
    if (states.delete(id)) draw(id);
  }

  // --- The WebSocket

  function connect() {
    const url = new URL("/live/", location.href);
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    const mine = new WebSocket(url);
    let silence = 0;
    let over = false;
    let asked = 0;
    const listen = () => {
      clearTimeout(silence);
      silence = setTimeout(() => close({ code: 0 }), DEAD);
    };
    const close = ({ code }) => {
      if (over) return;
      over = true;
      clearTimeout(silence);
      mine.close();
      expired = code === PASS_EXPIRED;
      // Every page of a restarted server comes back at once: spread them out.
      if (!polling) polling = setTimeout(poll, connected && !expired ? random(4000, POLL) : 0);
      if (expired) return;
      failures += 1;
      setTimeout(connect, random(0, Math.min(3000 * 2 ** (failures - 1), 60000)));
    };
    listen();
    mine.onopen = () => {
      asked = performance.now();
      mine.send(feed.dataset.pass);
    };
    mine.onclose = close;
    mine.onmessage = (event) => {
      if (over) return;
      listen();
      failures = 0;
      connected = true;
      clearTimeout(polling);
      polling = 0;
      take(JSON.parse(event.data), asked);
      asked = 0;
    };
  }

  async function poll() {
    const mine = polling;
    const asked = performance.now();
    let message = null;
    try {
      const answer = await fetch(feed.dataset.url, { signal: AbortSignal.timeout(10000) });
      if (answer.ok) message = await answer.json();
    } catch {
      // Offline: the page says how old its scores are.
    }
    if (polling !== mine) return; // the WebSocket was back meanwhile: this answer is old
    if (message) take(message, asked);
    polling = setTimeout(poll, random(0.9 * POLL, 1.1 * POLL));
    if (expired && message?.pass) {
      expired = false;
      feed.dataset.pass = message.pass;
      connect();
    }
  }

  function start() {
    started = true;
    if (feed.dataset.pass) connect();
    else polling = setTimeout(poll, 0); // this server has no WebSockets
    tick();
  }

  // Finds the page's matches; a page that changes its own (static/js/overlay.js) asks again.
  function scan() {
    places.clear();
    for (const element of document.querySelectorAll("[data-live]")) {
      const id = Number(element.dataset.live);
      if (!places.has(id)) places.set(id, []);
      places.get(id).push(element);
    }
    for (const id of states.keys()) draw(id);
    if (places.size && !started) start();
  }

  document.addEventListener("live:scan", scan);
  scan();
})();
