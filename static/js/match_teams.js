// The Teams card of the match page: drag a team from "All teams" onto Home or Away, or one
// seat onto the other to swap them. The pick lists stay what the form posts; nothing is sent
// until "Change teams". The red warning shows while a pick differs from the saved team; a
// match of a round not paired yet has none.
(function () {
  "use strict";

  var card = document.getElementById("match-teams");
  if (!card) return;
  var status = card.querySelector("[data-teams-status]");
  var warning = card.querySelector("[data-teams-warning] > *");
  var seats = Array.prototype.slice.call(card.querySelectorAll("[data-seat]"));
  var chips = Array.prototype.slice.call(card.querySelectorAll("[data-team]"));
  var dragged = null; // {team} from the list, or {seat} dragged by its handle

  function value(seat) {
    var radio = seat.querySelector('input[type="radio"]:checked');
    return radio ? radio.value : "";
  }

  function set(seat, team) {
    seat.querySelector("[data-picklist]").picklist.set([team]);
  }

  function mark() {
    var picked = seats.map(value);
    if (warning) {
      warning.hidden = seats.every(function (seat, i) {
        return picked[i] === seat.getAttribute("data-original");
      });
    }
    chips.forEach(function (chip) {
      var on = picked.indexOf(chip.getAttribute("data-team")) !== -1;
      chip.classList.toggle("is-selected", on);
      if (on) chip.setAttribute("aria-current", "true");
      else chip.removeAttribute("aria-current");
    });
  }

  function announce(text) {
    mark();
    status.textContent = text + " Press Change teams to save.";
  }

  function other(seat) {
    return seats[seat === seats[0] ? 1 : 0];
  }

  function swap() {
    var home = value(seats[0]);
    set(seats[0], value(seats[1]));
    set(seats[1], home);
    announce("Swapped home and away.");
  }

  function drop(seat) {
    if (dragged.seat) {
      if (dragged.seat !== seat) swap();
      return;
    }
    var team = dragged.team.getAttribute("data-team");
    if (value(seat) === team) return;
    if (value(other(seat)) === team) {
      swap(); // never the same team twice
      return;
    }
    set(seat, team);
    var side = seat.getAttribute("data-seat") === "home" ? "Home" : "Away";
    announce(side + " team set to " + dragged.team.textContent.trim() + ".");
  }

  function uncue() {
    seats.forEach(function (seat) {
      seat.classList.remove("is-drop-target");
    });
  }

  function start(source, what) {
    source.addEventListener("dragstart", function (e) {
      dragged = what;
      e.dataTransfer.setData("text/plain", ""); // Firefox starts no drag without data
      e.dataTransfer.effectAllowed = "move";
    });
    source.addEventListener("dragend", function () {
      dragged = null;
      uncue();
    });
  }

  chips.forEach(function (chip) {
    start(chip, { team: chip });
  });

  seats.forEach(function (seat) {
    var handle = seat.querySelector("[data-seat-handle]");
    handle.hidden = false;
    start(handle, { seat: seat });

    function over(e) {
      if (!dragged) return; // files or text from elsewhere
      e.preventDefault();
      seat.classList.add("is-drop-target");
    }
    seat.addEventListener("dragenter", over);
    seat.addEventListener("dragover", over);
    seat.addEventListener("dragleave", function (e) {
      if (!seat.contains(e.relatedTarget)) seat.classList.remove("is-drop-target");
    });
    seat.addEventListener("drop", function (e) {
      if (!dragged) return;
      e.preventDefault();
      uncue();
      drop(seat);
    });
  });

  card.addEventListener("change", mark); // a pick made in the lists
  mark(); // picks the browser kept over a reload
})();
