// Live scores and game clocks. Fills every [data-live="<match id>"] and the page's
// [data-live-feed] indicator (soccer/templatetags/live_scores.py). The scores come over a WebSocket
// (soccer/services/live_socket.py); where that does not get through, as an event stream; and where
// that brings nothing either, by asking every 3 seconds (both soccer/services/live_http.py).
(() => {
  "use strict";

  const feed = document.querySelector("[data-live-feed]");
  if (!feed) return;

  const QUIET = 5000; // without news for this long, say how old the last is
  const DEAD = 7000; // the server sends something every 2 s; a connection this silent is gone
  const LATE = 3000; // a proxy keeps back what comes this late, and sends it on in bursts
  const ASK_EVERY = 3000;
  const MOST = 20000; // between two attempts while nothing gets through
  const PASS_EXPIRED = 4401;
  // The ways to the scores, the best first.
  const SOCKET = 0;
  const STREAM = 1;
  const ASK = 2;
  const KEPT = 30 * 60000; // for this long, the tab's next pages begin with the way that worked

  const places = new Map(); // match id -> its elements on this page
  const states = new Map(); // match id -> the newest state, as soccer/services/live_push.py sends it
  let offset = 0; // the server's clock minus performance.now()
  let ahead = 0; // the same without the time that messages travel, so a little too small
  let trip = 150; // that time: half of the quickest question and answer, in ms
  let heardFeed = 0; // performance.now() of the last message
  let pass = feed.dataset.pass; // empty: the next answer to ask() has a new one
  let way = remembered(); // the one in use, or tried next
  let best = ASK; // the best one that has brought scores to this page
  let settled = -1; // the one that brings them now
  let link = null; // the open connection
  let linking = 0; // the timer until the next one
  let climbing = 0; // the timer until the best way gets another chance
  let asking = 0; // the timer until the next question; 0 while a connection brings the scores
  let unanswered = 0; // questions in a row, while no connection was there either
  let started = false;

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
        const isOld = quiet >= (asking ? QUIET + ASK_EVERY : QUIET);
        const goals = `${state.home}\u2013${state.away}`;
        const named = drawNames(place, state.teams);
        const [home, away] = state.teams || [];
        const all = state.teams && !named ? `${home} ${goals} ${away}` : goals;
        setText(score, final ? state.final : all);
        setText(clock, final ? "" : clockText(state, now));
        setText(tag, final ? gettext("final") : gettext("live, not final"));
        setText(note, final || !isOld ? "" : ago(quiet));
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

  // --- Which way

  function remembered() {
    try {
      const [kept, until] = JSON.parse(sessionStorage.getItem("live-way"));
      return until > Date.now() ? kept : SOCKET;
    } catch {
      return SOCKET; // nothing kept, or no storage
    }
  }

  // A way brings scores. If a better one did before, it was only interrupted: try it again soon.
  // Otherwise a proxy is in its way: try it again with the next pass, in 15 to 30 minutes.
  function settle(kind) {
    if (settled === kind) return;
    settled = way = kind;
    best = Math.min(best, kind);
    clearTimeout(climbing);
    if (kind > best) climbing = setTimeout(climb, random(30000, 60000));
    try {
      if (kind === SOCKET) sessionStorage.removeItem("live-way");
      else if (remembered() !== kind) {
        sessionStorage.setItem("live-way", JSON.stringify([kind, Date.now() + KEPT]));
      }
    } catch {
      // Only the next page is slower to find its way.
    }
  }

  function climb() {
    way = best;
    best = ASK; // once: if it brings nothing now, it is not worth another interruption
    settled = -1;
    link?.leave();
    connect();
    askIn(ASK_EVERY);
  }

  // --- A connection: the WebSocket or the stream

  function openSocket(opened, message, end) {
    const url = new URL("/live/", location.href);
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    const socket = new WebSocket(url);
    socket.onopen = () => {
      opened();
      socket.send(pass);
    };
    socket.onmessage = (event) => message(event.data);
    socket.onclose = ({ code }) => end(code === PASS_EXPIRED);
    return socket;
  }

  function openStream(_opened, message, end) {
    const stream = new EventSource(`/live/stream/?pass=${encodeURIComponent(pass)}`);
    stream.onmessage = (event) => message(event.data);
    stream.addEventListener("expired", () => end(true));
    stream.onerror = () => end(false); // this file decides when to come again, not the browser
    return stream;
  }

  function connect() {
    clearTimeout(linking);
    linking = 0;
    // A browser opens at most 6 connections to a server without HTTP/2: only the tab that
    // somebody sees may hold a stream.
    if (link || !pass || way === ASK || (way === STREAM && document.hidden)) return;
    const kind = way;
    let silence = 0;
    let brought = false;
    let asked = performance.now();

    const listen = () => {
      clearTimeout(silence);
      silence = setTimeout(end, DEAD, false);
    };
    const leave = () => {
      clearTimeout(silence);
      connection.close();
      if (link === mine) link = null;
    };
    const end = (expired) => {
      if (link !== mine) return;
      leave();
      askIn(brought ? random(1000, ASK_EVERY) : 1000);
      if (expired) {
        pass = "";
        askIn(0);
      } else if (brought) {
        // Every page of a restarted server comes back at once: spread them out.
        linking = setTimeout(connect, random(0, 3000));
      } else {
        way = kind + 1;
        connect();
      }
    };
    const opened = () => {
      asked = performance.now(); // to connect takes longer than a question and its answer
    };
    const message = (text) => {
      if (link !== mine) return;
      listen();
      const news = JSON.parse(text);
      if (kind === STREAM && heardFeed && performance.now() + ahead - news.now > LATE) {
        brought = false;
        end(false);
        return;
      }
      if (!brought) {
        brought = true;
        unanswered = 0;
        clearTimeout(asking);
        asking = 0;
        settle(kind);
      }
      take(news, asked);
      asked = 0;
    };
    const mine = (link = { leave });
    const connection = (kind === SOCKET ? openSocket : openStream)(opened, message, end);
    listen();
    askIn(1000); // the scores need not wait until it is clear which way gets through
  }

  // --- Asking

  function askIn(ms) {
    if (asking && ms) return; // a question is on its way already
    clearTimeout(asking);
    asking = setTimeout(ask, ms);
  }

  async function ask() {
    if (document.hidden) {
      asking = 0; // comes back with the visitor
      return;
    }
    const mine = asking;
    const asked = performance.now();
    const url = pass ? `/live/now/?pass=${encodeURIComponent(pass)}` : feed.dataset.url;
    let message = null;
    let refused = false;
    try {
      const answer = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(10000) });
      refused = answer.status === 403;
      if (answer.ok) message = await answer.json();
    } catch {
      // Offline: the page says how old its scores are.
    }
    if (asking !== mine) return; // a connection was there meanwhile: this answer is old
    if (refused && pass) {
      pass = "";
      askIn(0);
      return;
    }
    const isBack = message && unanswered > 0;
    unanswered = message ? 0 : unanswered + 1;
    asking = setTimeout(ask, random(0.9, 1.1) * Math.min(ASK_EVERY * 2 ** unanswered, MOST));
    if (message) take(message, asked);
    if (message?.pass && !pass) {
      pass = message.pass;
      way = SOCKET;
      connect();
    } else if (way === ASK && pass) {
      if (message && !isBack) {
        settle(ASK);
        return;
      }
      // Nothing gets through at all, or it does again: the server restarts, or the visitor was
      // offline and may be in another network now. So begin with the best way again.
      way = SOCKET;
      linking = setTimeout(connect, random(0, Math.min(3000 * 2 ** unanswered, MOST)));
    }
  }

  // A hidden tab gives up its stream and its questions; a WebSocket stays.
  document.addEventListener("visibilitychange", () => {
    if (!started) return;
    if (!document.hidden) {
      if (link) return;
      connect();
      askIn(way === ASK || !pass ? 0 : 1000);
    } else if (way !== SOCKET) {
      link?.leave();
      clearTimeout(linking);
      clearTimeout(asking);
      asking = 0;
    }
  });

  function start() {
    started = true;
    if (pass) connect();
    if (!pass || way === ASK) askIn(0); // without a pass, this server has only Django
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
