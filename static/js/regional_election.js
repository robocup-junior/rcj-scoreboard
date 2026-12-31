// The election page and the "Manage your key" page of a regional committee's vote
// (templates/regional/election.html, election_key.html). The signature itself is in
// regional_ballot.js; this file keeps the key in the browser, casts the ballot and checks a count.
//
// A vote's key lives in localStorage under rcj.ballot.<election>.<voter>.<slot>. What goes with the
// voter's sign-in (entering the public key on the roll, the locked copy) uses rcj.api. The ballot
// and everything read for it are fetched without cookies, so the request does not say who sent it.
(function () {
  "use strict";

  // base.html loads rcj.js after the page's own scripts, so wait for it.
  function init() {
    const node = document.getElementById("election-data");
    const ballot = window.RcjBallot;
    const rcj = window.rcj;
    if (!node || !ballot || !rcj) return;
    const data = JSON.parse(node.textContent);
    const urls = data.urls;
    const closed = data.state === "closed";
    const UNREACHABLE = "Could not reach the server. Reload the page to try again.";

    const short = (key) => key.slice(0, 16) + "…";
    const voteOf = (slot) => data.votes.find((vote) => vote.slot === slot);
    const labelOf = (id) => (data.options.find((option) => option.id === id) || { label: "?" }).label;
    const position = (vote) => (vote.seq ? " at position " + vote.seq : "");
    const pause = () => new Promise((resolve) => setTimeout(resolve, 0));

    // ---- the key in this browser ----------------------------------------------------------
    // A replacement waits under ".pending" until the server has taken it, so a refused or lost
    // request never costs the key that still counts.
    function storageName(slot, pending) {
      return "rcj.ballot." + data.election + "." + data.voter + "." + slot + (pending ? ".pending" : "");
    }

    function storageWorks() {
      try {
        localStorage.setItem("rcj.ballot.probe", "1");
        localStorage.removeItem("rcj.ballot.probe");
        return true;
      } catch (error) {
        return false;
      }
    }

    function stored(slot, pending) {
      try {
        const value = JSON.parse(localStorage.getItem(storageName(slot, pending)) || "null");
        if (value && ballot.publicKeyOf(value.secret) === value.publicKey) return value;
      } catch (error) {
        // Unreadable or not a key: the same as none.
      }
      return null;
    }

    function keep(slot, key, pending) {
      const value = JSON.stringify({ secret: key.secret, publicKey: key.publicKey });
      localStorage.setItem(storageName(slot, pending), value);
    }

    function drop(slot, pending) {
      localStorage.removeItem(storageName(slot, pending));
    }

    // The key this browser holds for a vote, if it is the one that counts on the roll.
    function ownKey(vote) {
      const pending = stored(vote.slot, true);
      if (pending && pending.publicKey === vote.key) {
        keep(vote.slot, pending);
        drop(vote.slot, true);
      }
      const local = stored(vote.slot);
      return local && local.publicKey === vote.key ? local : null;
    }

    async function enterKey(vote, key, replace) {
      const answer = await rcj.api.post(urls.register, {
        slot: vote.slot,
        key: key.publicKey,
        replace: !!replace,
      });
      if (answer.ok || answer.body.code === "has_key") {
        vote.key = answer.body.key;
        vote.seq = answer.body.seq;
        if (answer.ok) {
          vote.copy = false;
          // Entered after voting opened: the voter is warned before casting (showVote).
          vote.late = answer.body.late === true;
          vote.earlier = answer.body.earlier || 0;
        }
      }
      return answer;
    }

    // Gives the vote a key on the roll if it has none: the one in this browser, or a new one.
    // -> "ready" (this browser holds the key that counts), "elsewhere" (another browser does),
    //    "none" (closed without a key) or a message saying why no key could be entered.
    async function settle(vote) {
      if (ownKey(vote)) return "ready";
      if (vote.key) return "elsewhere";
      if (closed) return "none";
      let key = stored(vote.slot);
      if (!key) {
        key = ballot.generateKey();
        keep(vote.slot, key);
      }
      const answer = await enterKey(vote, key, false);
      if (ownKey(vote)) return "ready";
      if (vote.key) return "elsewhere";
      return { message: answer.message || "The key could not be entered on the roll." };
    }

    // ---- requests without the sign-in ------------------------------------------------------
    async function anonymous(url, init) {
      const options = { credentials: "omit", cache: "no-store", referrerPolicy: "no-referrer" };
      const response = await fetch(url, Object.assign(options, init));
      return response.json();
    }

    async function isCounted(tag) {
      return (await anonymous(urls.ballots + "?tag=" + tag)).counted === true;
    }

    // ---- the election page: cast a ballot --------------------------------------------------
    const IN_THE_BOX = "Your ballot is in the box. It cannot be changed, and it is counted when the vote closes.";
    const ELSEWHERE =
      "The key for this vote is not in this browser. It was made in another browser, or this " +
      "site's data was cleared here. Bring the key here, or have it replaced, under “Manage your key”.";

    // What a voter is told while too few keys are on the roll for a ballot to hide among.
    function shortRing(roll) {
      const ring = ballot.ringAt(roll.roll, roll.head);
      if (ring.length >= roll.min_ring) return "";
      return (
        "Ballots are taken once " + roll.min_ring + " keys are on the roll; there " +
        (ring.length === 1 ? "is 1" : "are " + ring.length) +
        " so far. Come back when more voters have opened this page."
      );
    }

    async function sendBallot(key, option) {
      let tag = null;
      for (let attempt = 0; attempt < 3 && !tag; attempt++) {
        const roll = await anonymous(urls.roll);
        if (roll.state !== "voting") return { done: false, message: "Voting is not open." };
        const ring = ballot.ringAt(roll.roll, roll.head);
        if (!ring.includes(key.publicKey)) {
          return { done: false, message: "The key in this browser is no longer on the roll. Open “Manage your key”." };
        }
        const wait = shortRing(roll);
        if (wait) return { done: false, message: wait };
        const signature = ballot.sign(ring, data.election, option, roll.head, key.secret);
        const answer = await anonymous(urls.cast, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(Object.assign({ election: data.election, option: option, roll: roll.head }, signature)),
        });
        if (answer.ok || answer.code === "already_cast") tag = signature.tag;
        // A key entered on the roll in between: sign again over the new roll.
        else if (answer.code !== "stale_roll") return { done: false, message: answer.message || "The ballot was refused." };
      }
      if (!tag) return { done: false, message: "The roll kept changing. Try again in a moment." };
      if (await isCounted(tag)) return { done: true, message: IN_THE_BOX };
      return { done: false, message: "The ballot was sent, but the box does not show it. Reload the page to check." };
    }

    // A key that came after voting opened: the ballots cast before it cannot be this voter's,
    // so the fewer vote from now on, the easier this ballot is to pick out. Say so first.
    function warnLate(box, vote, form) {
      const warning = box.querySelector("[data-vote-late]");
      if (!warning || !vote.late || !vote.earlier) return;
      warning.querySelector("[data-vote-late-text]").textContent =
        (vote.earlier === 1 ? "1 ballot was" : vote.earlier + " ballots were") +
        " cast before your key was on the roll, so " +
        (vote.earlier === 1 ? "it cannot" : "none of them can") +
        " be yours.";
      warning.hidden = false;
      form.querySelector("[data-cast-label]").textContent = "Cast ballot anyway…";
      form.querySelector("[data-vote-later]").hidden = false;
    }

    async function castBallot(key, form, status) {
      const choice = form.querySelector("input[type=radio]:checked");
      if (!choice) {
        status.textContent = "Choose first, then cast your ballot.";
        return;
      }
      const option = Number(choice.value);
      const button = form.querySelector("button[type=submit]");
      const sure = await rcj.dialog.confirm({
        body: "Cast your ballot for “" + labelOf(option) + "”? It cannot be changed or taken back.",
        action: "Cast ballot",
        anchor: button,
      });
      if (!sure) return;
      button.disabled = true;
      status.textContent = "Signing and sending the ballot…";
      try {
        const outcome = await sendBallot(key, option);
        status.textContent = outcome.message;
        if (outcome.done) form.hidden = true;
      } catch (error) {
        status.textContent = "Could not reach the server. Reload the page to see whether your ballot arrived.";
      }
      button.disabled = false;
    }

    async function showVote(box) {
      const vote = voteOf(box.dataset.vote);
      const status = box.querySelector("[data-vote-status]");
      const form = box.querySelector("[data-vote-form]");
      const state = await settle(vote);
      if (state === "elsewhere") {
        status.textContent = ELSEWHERE;
        return;
      }
      if (state !== "ready") {
        status.textContent = state.message;
        return;
      }
      const key = ownKey(vote);
      if (data.state !== "voting" || !form) {
        status.textContent = "Your key is on the roll" + position(vote) + ". You cast your ballot here once voting opens.";
        return;
      }
      if (await isCounted(ballot.tagOf(key.secret, data.election))) {
        status.textContent = IN_THE_BOX;
        return;
      }
      const wait = shortRing(await anonymous(urls.roll));
      if (wait) {
        status.textContent = "Your key is on the roll" + position(vote) + ". " + wait;
        return;
      }
      status.textContent =
        "Your key is on the roll" + position(vote) + ". " +
        (vote.late ? "It was entered after voting opened. " : "") +
        "Choose, then cast your ballot.";
      warnLate(box, vote, form);
      form.hidden = false;
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        castBallot(key, form, status);
      });
    }

    // ---- the election page: check a closed count ------------------------------------------
    function showOwnBallot(box, ballots) {
      const output = box.querySelector("[data-own-ballot]");
      if (!data.votes.length) return;
      output.textContent = "";
      let held = 0;
      for (const vote of data.votes) {
        // The key kept here for this voter, also one replaced since: its ballot still counts.
        const key = stored(vote.slot);
        if (!key) continue;
        held += 1;
        const tag = ballot.tagOf(key.secret, data.election);
        const mine = ballots.find((entry) => entry.tag === tag);
        const line = document.createElement("span");
        line.textContent = mine
          ? "The ballot of the key in this browser (" + vote.name + ") was counted. "
          : "No ballot of the key in this browser (" + vote.name + ") was counted. ";
        output.appendChild(line);
        if (!mine) continue;
        const show = document.createElement("button");
        show.type = "button";
        show.className = "btn btn-sm btn-outline-secondary";
        show.textContent = "Show what it says";
        show.addEventListener("click", () => {
          show.replaceWith(document.createTextNode("It says: " + labelOf(mine.option) + ". "));
        });
        output.appendChild(show);
      }
      if (!held) {
        output.textContent =
          "This browser holds no key for this election, so it cannot tell which ballot was yours. " +
          "Load your key file under “Manage your key” to find it.";
      }
    }

    async function checkCount(box) {
      const output = box.querySelector("[data-check-output]");
      output.textContent = "Fetching the roll and the ballots…";
      const [roll, published] = await Promise.all([anonymous(urls.roll), anonymous(urls.ballots)]);
      const ballots = published.ballots || [];
      const counts = {};
      for (const option of roll.options) counts[option.id] = 0;
      const rings = new Map();
      const tags = new Set();
      let failed = 0;
      for (let i = 0; i < ballots.length; i++) {
        const entry = ballots[i];
        if (!rings.has(entry.roll)) rings.set(entry.roll, ballot.ringAt(roll.roll, entry.roll));
        const good =
          !tags.has(entry.tag) &&
          entry.option in counts &&
          ballot.verify(rings.get(entry.roll), data.election, entry.option, entry.roll, entry);
        tags.add(entry.tag);
        if (good) counts[entry.option] += 1;
        else failed += 1;
        output.textContent = "Checked " + (i + 1) + " of " + ballots.length + " ballots…";
        await pause();
      }
      const cells = Array.from(document.querySelectorAll("[data-count-for]"));
      const same =
        cells.length === roll.options.length &&
        cells.every((cell) => Number(cell.textContent) === counts[cell.dataset.countFor]);
      const many = ballots.length === 1 ? "The 1 ballot carries" : "All " + ballots.length + " ballots carry";
      if (failed) {
        output.textContent =
          failed + " of " + ballots.length + " ballots do not check out. Do not rely on the count shown above; " +
          "tell the board and the site admins.";
      } else if (!same) {
        output.textContent =
          "Every proof holds, but counting the ballots again gives other numbers than shown above. " +
          "Do not rely on the count; tell the board and the site admins.";
      } else {
        output.textContent =
          many + " a valid proof from a key on the roll, no key voted twice, and counting again " +
          "gives the numbers shown above.";
      }
      showOwnBallot(box, ballots);
    }

    // ---- the key page ----------------------------------------------------------------------
    function showKey(box) {
      const vote = voteOf(box.dataset.key);
      const message = box.querySelector("[data-key-message]");
      const field = (name) => box.querySelector('[data-field="' + name + '"]');
      const say = (text) => {
        message.textContent = text;
      };
      const passphrase = () => box.querySelector("[data-passphrase]");

      function render() {
        const key = ownKey(vote);
        const other = !key && stored(vote.slot);
        field("roll").textContent = vote.key ? short(vote.key) + position(vote) : "None yet";
        field("browser").textContent = key
          ? "This browser holds the key"
          : other
            ? "This browser holds another key, not the one on the roll"
            : "Not in this browser";
        if (field("copy")) field("copy").textContent = vote.copy ? "A locked copy is stored" : "None";
        const usable = {
          download: !!key,
          load: !key,
          "save-copy": !!key,
          "fetch-copy": !key && vote.copy,
          "delete-copy": vote.copy,
          forget: !!(key || other),
          replace: !!vote.key,
        };
        for (const button of box.querySelectorAll("[data-act]")) button.disabled = !usable[button.dataset.act];
      }

      // Takes a key from a file or from the online copy into this browser.
      async function adopt(key) {
        if (vote.key && vote.key !== key.publicKey) {
          say("That is not the key on the roll for this vote. It may be one that was replaced.");
          return;
        }
        keep(vote.slot, key);
        if (!vote.key && !closed) {
          const answer = await enterKey(vote, key, false);
          if (!ownKey(vote)) {
            say(answer.message || "The key could not be entered on the roll.");
            return;
          }
        }
        say("The key is in this browser now.");
      }

      const actions = {
        download() {
          const key = ownKey(vote);
          const text = JSON.stringify(
            { what: "rcj-ballot-key", election: data.election, title: data.title, slot: vote.slot, secret: key.secret, public: key.publicKey },
            null,
            2,
          );
          const link = document.createElement("a");
          link.href = URL.createObjectURL(new Blob([text], { type: "application/json" }));
          link.download = "ballot-key-" + data.election.slice(0, 8) + "-" + vote.slot + ".json";
          document.body.appendChild(link);
          link.click();
          link.remove();
          setTimeout(() => URL.revokeObjectURL(link.href), 1000);
          say("The key file was downloaded. Whoever has it can cast this vote.");
        },

        async load() {
          const file = box.querySelector("[data-key-file]").files[0];
          if (!file) {
            say("Choose the key file first.");
            return;
          }
          let parsed;
          let publicKey;
          try {
            parsed = JSON.parse(await file.text());
            publicKey = ballot.publicKeyOf(parsed.secret);
          } catch (error) {
            say("That file is not a key file.");
            return;
          }
          if (parsed.what !== "rcj-ballot-key" || parsed.election !== data.election) {
            say("That key file belongs to another election.");
          } else if (parsed.slot !== vote.slot) {
            say("That key file belongs to another vote in this election.");
          } else {
            await adopt({ secret: parsed.secret, publicKey: publicKey });
          }
        },

        async "save-copy"() {
          const input = passphrase();
          if (input.value.length < 10) {
            say("Choose a passphrase of at least 10 characters.");
            return;
          }
          say("Locking the key…");
          // The copy names the key it was made from: the vote may get another key while it is locked.
          const key = ownKey(vote);
          const locked = await ballot.lockKey(key.secret, input.value);
          const answer = await rcj.api.post(urls.copy, { slot: vote.slot, key: key.publicKey, locked: locked });
          if (!answer.ok) {
            say(answer.message || "The copy was not stored.");
            return;
          }
          vote.copy = true;
          input.value = "";
          say("A locked copy is stored. It opens only with your passphrase.");
        },

        async "fetch-copy"() {
          const input = passphrase();
          const answer = await rcj.api.get(urls.copy, { slot: vote.slot });
          if (!answer.ok) {
            vote.copy = false;
            say("There is no online copy for this vote.");
            return;
          }
          say("Opening the copy…");
          let secret;
          try {
            secret = await ballot.unlockKey(answer.body.locked, input.value);
          } catch (error) {
            say("That passphrase does not open the copy.");
            return;
          }
          input.value = "";
          await adopt({ secret: secret, publicKey: ballot.publicKeyOf(secret) });
        },

        async "delete-copy"(button) {
          const sure = await rcj.dialog.confirm({
            body: "Delete the online copy of the key for “" + vote.name + "”? The key in your browser and your key files stay.",
            action: "Delete copy",
            danger: true,
            anchor: button,
          });
          if (!sure) return;
          const answer = await rcj.api.post(urls.copy, { slot: vote.slot, key: vote.key, locked: "" });
          if (answer.ok) vote.copy = false;
          say(answer.ok ? "The online copy is deleted." : answer.message || "The copy was not deleted.");
        },

        async forget(button) {
          const sure = await rcj.dialog.confirm({
            body: [
              "Remove the key for “" + vote.name + "” from this browser?",
              "Without a key file or an online copy, this vote can then only be cast with a replaced key, and the roll shows the replacement.",
            ],
            action: "Remove key",
            danger: true,
            anchor: button,
          });
          if (!sure) return;
          drop(vote.slot);
          drop(vote.slot, true);
          say("The key is no longer in this browser.");
        },

        async replace(button) {
          const sure = await rcj.dialog.confirm({
            body: [
              "Replace the key for “" + vote.name + "”?",
              "The roll will show that this vote was given a second key. If ballots came in while the first key still counted, the result only stands with a lead that one more ballot could not have changed.",
              "The old key stops counting, and its online copy is deleted.",
            ],
            action: "Replace key",
            danger: true,
            anchor: button,
          });
          if (!sure) return;
          const key = ballot.generateKey();
          keep(vote.slot, key, true);
          const answer = await enterKey(vote, key, true);
          if (ownKey(vote)) {
            say("This vote has a new key" + position(vote) + ". The old key no longer counts.");
            return;
          }
          // A refusal is final; with no answer at all the new key waits for the next visit.
          if (answer.status) drop(vote.slot, true);
          say(answer.message || "The key was not replaced.");
        },
      };

      box.addEventListener("click", async (event) => {
        const button = event.target.closest("[data-act]");
        if (!button || button.disabled) return;
        button.disabled = true;
        try {
          await actions[button.dataset.act](button);
        } catch (error) {
          say(UNREACHABLE);
        }
        render();
      });

      settle(vote).then((state) => {
        if (state.message) say(state.message);
        render();
      }, () => {
        say(UNREACHABLE);
        render();
      });
    }

    // ---- start -----------------------------------------------------------------------------
    const voteBoxes = document.querySelectorAll("[data-vote]");
    const keyBoxes = document.querySelectorAll("[data-key]");
    if ((voteBoxes.length || keyBoxes.length) && !storageWorks()) {
      const text = "This browser does not let the site keep a key (a private window, or storage is blocked). Use one that does.";
      for (const box of voteBoxes) box.querySelector("[data-vote-status]").textContent = text;
      for (const box of keyBoxes) box.querySelector("[data-key-message]").textContent = text;
      return;
    }
    // A key entered on this visit is not in the roll the page was drawn with: draw it again.
    const onRoll = () => data.votes.filter((vote) => vote.key).length;
    const drawnWith = onRoll();
    (async () => {
      for (const box of voteBoxes) {
        await showVote(box).catch(() => {
          box.querySelector("[data-vote-status]").textContent = UNREACHABLE;
        });
      }
      if (onRoll() > drawnWith) {
        const panel = document.getElementById("roll");
        const response = await fetch(location.pathname + "?part=roll", { credentials: "same-origin" });
        if (panel && response.ok) panel.outerHTML = await response.text();
      }
    })();
    for (const box of keyBoxes) showKey(box);
    for (const box of document.querySelectorAll("[data-check]")) {
      const button = box.querySelector("[data-check-count]");
      button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          await checkCount(box);
        } catch (error) {
          box.querySelector("[data-check-output]").textContent = UNREACHABLE;
        }
        button.disabled = false;
      });
    }
  }

  if (document.readyState === "loading" || !window.rcj) document.addEventListener("DOMContentLoaded", init);
  else init();
})();
