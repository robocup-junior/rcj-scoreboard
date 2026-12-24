/* The inspection form and the photo uploads of the team page (templates/inspection/team_form.html,
   team.html). On the form: a number shows its limit ("≤ 1100 g") and turns red when it is
   exceeded, the result is prefilled from the items (all pass: Pass; any fail: Fail; else left as
   it is) and the conditions box shows for Conditional. "Take photo" opens the live camera view of
   camera.js where the browser has one. A photo uploads in place, numbered and briefly
   highlighted; Save waits until every upload has ended, and an added photo alone counts as a
   change (leaving asks). The functions above `init` have no DOM:
   inspection/tests/inspection_form.cjs runs them. */
(function (root) {
  "use strict";

  // Volts per cell: nominal, full charge. Mirrors inspection.criteria.CELL_TYPES; the server
  // decides, this only prefills the result.
  var CELLS = {lipo: [3.7, 4.2], lifepo4: [3.2, 3.65], nimh: [1.2, 1.45], alkaline: [1.5, 1.6]};

  function num(raw) {
    if (raw === null || raw === undefined) return null;
    var text = String(raw).trim().replace(",", ".");
    if (text === "") return null;
    var value = Number(text);
    return isFinite(value) ? value : null;
  }

  function show(n) {
    return String(Math.round(n * 100) / 100);
  }

  /** The limit as shown next to a number and whether the typed value exceeds it. */
  function limitState(raw, limit, unit) {
    var value = num(raw);
    return {
      text: "\u2264 " + show(limit) + (unit ? " " + unit : ""),
      exceeded: value !== null && value > limit,
    };
  }

  function batteryPass(b) {
    var limit = b.limit;
    var cell = CELLS[b.cellType];
    var measured = num(b.measured);
    var cells = num(b.cells);
    var nominal = num(b.nominal);
    if (measured !== null) {
      var tolerance = num(b.tolerance);
      if (tolerance !== null) return limit === null || measured <= limit * (1 + tolerance / 100);
      if (!cell || limit === null) return null; // without a limit the server asks for the tolerance
      var packs = Math.floor(limit / cell[0] + 1e-9); // 11.1 / 3.7 is 3 cells, not 2.99...
      return measured <= (packs ? cell[1] * packs : limit);
    }
    if (cells !== null && cell) return limit === null || cells * cell[0] <= limit + 1e-9; // 3 x 3.7 is 11.100000000000001
    if (nominal !== null) return limit === null || nominal <= limit;
    return null;
  }

  /** True / false / null (not answered yet) for one item as read from the page. */
  function itemPass(item) {
    if (item.kind === "bool") return item.answer === "pass" ? true : item.answer === "fail" ? false : null;
    if (item.kind === "choice") return item.value ? item.passing.indexOf(item.value) >= 0 : null;
    if (item.kind === "battery") return batteryPass(item);
    var value = num(item.value);
    if (value === null) return null;
    return item.limit === null ? true : value <= item.limit;
  }

  /** "pass" when every item passes, "fail" when any fails, else "" (leave the result). */
  function suggestResult(items) {
    var passes = items.map(itemPass);
    if (passes.indexOf(false) >= 0) return "fail";
    if (passes.length && passes.every(function (p) { return p === true; })) return "pass";
    return "";
  }

  /** The result to show: a chosen one is never overwritten; no suggestion leaves it as it is. */
  function nextResult(current, chosen, suggestion) {
    return chosen || !suggestion ? current : suggestion;
  }

  /** Counts the running uploads: busy until the last one has ended, however they overlap. */
  function createUploadTracker() {
    var running = 0;
    return {
      begin: function () { running += 1; },
      end: function () { running = Math.max(0, running - 1); },
      count: function () { return running; },
      busy: function () { return running > 0; },
    };
  }

  /** Whether leaving the page loses something: an edited field or an added photo. */
  function createChangeTracker() {
    var edits = 0;
    var photos = 0;
    return {
      edited: function () { edits += 1; },
      photoAdded: function () { photos += 1; },
      saved: function () { edits = 0; photos = 0; },
      dirty: function () { return edits > 0 || photos > 0; },
    };
  }

  var api = {
    limitState: limitState,
    itemPass: itemPass,
    suggestResult: suggestResult,
    nextResult: nextResult,
    createUploadTracker: createUploadTracker,
    createChangeTracker: createChangeTracker,
  };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
    return;
  }
  var doc = root.document;
  if (!doc) return;

  // ---------------------------------------------------------------- the page

  var MIN_EDGE = 1200;
  var JPEG_QUALITY = 0.85;

  function canReduce() {
    var canvas = doc.createElement("canvas");
    return Boolean(root.File && canvas.getContext && canvas.toBlob && root.createImageBitmap);
  }

  function toBlob(canvas) {
    return new Promise(function (resolve, reject) {
      canvas.toBlob(function (blob) {
        if (blob) resolve(blob);
        else reject(new Error("Could not encode image"));
      }, "image/jpeg", JPEG_QUALITY);
    });
  }

  // A photo over the server's limit is shrunk until the JPEG fits, so the upload still works.
  async function reduceToFit(file, maxBytes) {
    var decoded = await root.createImageBitmap(file, {imageOrientation: "from-image"});
    var edge = Math.min(Math.max(decoded.width, decoded.height), 4000);
    for (;;) {
      var scale = Math.min(1, edge / Math.max(decoded.width, decoded.height));
      var canvas = doc.createElement("canvas");
      canvas.width = Math.max(1, Math.round(decoded.width * scale));
      canvas.height = Math.max(1, Math.round(decoded.height * scale));
      var context = canvas.getContext("2d", {alpha: false});
      context.fillStyle = "#fff";
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(decoded, 0, 0, canvas.width, canvas.height);
      var blob = await toBlob(canvas);
      if (blob.size <= maxBytes * 0.9 || edge <= MIN_EDGE) {
        if (decoded.close) decoded.close();
        var base = (file.name || "photo").replace(/\.[^.]*$/, "") || "photo";
        return new root.File([blob], base + ".jpg", {type: "image/jpeg", lastModified: Date.now()});
      }
      edge = Math.round(edge * 0.8);
    }
  }

  var tracker = createUploadTracker();
  var changes = createChangeTracker();
  var form = doc.querySelector("[data-inspection-form]");
  var saveButton = doc.querySelector("[data-save]");
  var saveStatus = doc.querySelector("[data-save-status]");

  function syncSave() {
    var busy = tracker.busy();
    if (form) form.toggleAttribute("data-uploading", busy);
    if (saveButton) saveButton.disabled = busy;
    if (saveStatus) saveStatus.textContent = busy ? "A photo is still uploading\u2026" : "";
  }

  function addPhoto(block, data, label) {
    var newest = block.querySelector("[data-photo-newest]");
    var older = block.querySelector("[data-photo-older]");
    var box = block.querySelector("[data-photo-older-box]");
    var previous = newest.querySelector("a");
    if (previous && older) {
      var item = doc.createElement("li");
      item.className = "photo-item";
      item.appendChild(previous);
      older.insertBefore(item, older.firstChild);
      box.hidden = false;
    }
    if (previous) previous.classList.remove("just-saved");
    newest.textContent = "";
    var link = doc.createElement("a");
    link.href = data.url;
    link.target = "_blank";
    link.rel = "noopener";
    link.className = "photo-link just-saved"; // a short highlight of the photo just saved
    var img = doc.createElement("img");
    img.src = data.thumb;
    img.alt = label;
    img.className = "photo-thumb";
    link.appendChild(img);
    if (data.number) {
      var badge = doc.createElement("span");
      badge.className = "photo-num";
      badge.setAttribute("data-photo-number", "");
      badge.textContent = String(data.number);
      link.appendChild(badge);
    }
    newest.appendChild(link);
  }

  async function upload(photoForm, file, input) {
    var status = photoForm.querySelector("[data-photo-status]");
    var block = photoForm.closest("[data-photo-block]");
    tracker.begin();
    syncSave();
    status.textContent = "Uploading\u2026";
    try {
      var maxBytes = Number(photoForm.dataset.maxBytes) || 0;
      var reduced = false;
      if (maxBytes && file.size > maxBytes && canReduce()) {
        try {
          file = await reduceToFit(file, maxBytes);
          reduced = true;
        } catch (_error) {
          // Send the original; the server says "too large".
        }
      }
      var body = new root.FormData(photoForm);
      body.delete("image");
      body.append("image", file, file.name);
      if (reduced) body.append("reduced", "1");
      var response = await root.fetch(photoForm.action, {
        method: "POST",
        body: body,
        credentials: "same-origin",
        headers: {"X-Requested-With": "fetch", Accept: "application/json"},
      });
      var data = await response.json().catch(function () { return null; });
      if (!response.ok || !data || !data.ok) {
        throw new Error((data && data.error) || "Could not upload the photo. If your session ended, sign in again.");
      }
      addPhoto(block, data, block.getAttribute("data-label") || "");
      changes.photoAdded();
      status.textContent = data.message;
      var missing = block.querySelector("[data-slot-missing]");
      if (missing) { // a required slot now has its photo of today
        missing.removeAttribute("data-slot-missing");
        missing.classList.remove("warn");
        missing.classList.add("mute");
      }
    } catch (error) {
      status.textContent = error.message;
    } finally {
      input.value = "";
      tracker.end();
      syncSave();
    }
  }

  // Once the camera view could not open here (blocked permission, no camera, camera in use),
  // "Take photo" goes back to the capture input: the device's own camera needs no permission.
  // Allowing the camera for the page brings the camera view back; after any other failure a
  // reload does.
  var cameraFailed = false;
  if (root.navigator.permissions && root.navigator.permissions.query) {
    root.navigator.permissions.query({ name: "camera" }).then(function (status) {
      cameraFailed = status.state === "denied";
      status.addEventListener("change", function () { cameraFailed = status.state === "denied"; });
    }, function () {}); // a browser that cannot be asked about "camera"
  }

  doc.querySelectorAll("form[data-photo-upload]").forEach(function (photoForm) {
    var submit = photoForm.querySelector("[data-photo-submit]");
    if (submit) submit.hidden = true; // the upload starts when a photo is chosen
    photoForm.querySelectorAll("[data-photo-input]").forEach(function (input) {
      input.addEventListener("change", function () {
        if (input.files && input.files[0]) upload(photoForm, input.files[0], input);
      });
    });
    // "Take photo" opens the page's camera view where the browser offers camera access (desktop
    // included); elsewhere the capture input asks the device for a photo.
    var camera = photoForm.querySelector("[data-photo-camera]");
    var capture = camera && camera.querySelector("[data-photo-input]");
    if (!capture || !root.RCJCamera || !root.RCJCamera.supported()) return;
    camera.addEventListener("click", function (event) {
      if (cameraFailed) return;
      event.preventDefault();
      root.RCJCamera.photo({
        hint: photoForm.querySelector('input[name="robot"]')
          ? "" : "Frame the team, then press Take photo.",
        onPhoto: function (file) { upload(photoForm, file, capture); },
        onFail: function () { cameraFailed = true; },
        fallback: "use Take photo again or Choose a file",
      });
    });
  });

  root.addEventListener("beforeunload", function (event) {
    if (!changes.dirty()) return;
    event.preventDefault();
    event.returnValue = "";
  });

  if (!form) return;

  function field(el, selector) {
    var found = el.querySelector(selector);
    return found ? found.value : "";
  }

  function readItem(el) {
    var kind = el.getAttribute("data-kind");
    var limit = num(el.getAttribute("data-limit"));
    if (kind === "bool") {
      var checked = el.querySelector("input[type=radio]:checked");
      return {kind: kind, answer: checked ? checked.getAttribute("data-answer") : ""};
    }
    if (kind === "choice") {
      // A pick list: every radio carries data-passing; the ticked one is the value.
      var any = el.querySelector("[data-passing]");
      var passing = any ? (any.getAttribute("data-passing") || "") : "";
      return {kind: kind, value: field(el, "input[type=radio]:checked"), passing: passing ? passing.split(",") : []};
    }
    if (kind === "battery") {
      return {
        kind: kind,
        limit: limit,
        cellType: field(el, 'input[name$="_cell_type"]:checked'),
        cells: field(el, 'input[name$="_cells"]'),
        measured: field(el, 'input[name$="_measured"]'),
        tolerance: field(el, 'input[name$="_tolerance"]'),
        nominal: field(
          el,
          'input[name^="crit_"]:not([name$="_cells"]):not([name$="_measured"]):not([name$="_tolerance"])'
        ),
      };
    }
    return {kind: "number", value: field(el, "input"), limit: limit};
  }

  var items = Array.prototype.slice.call(form.querySelectorAll("[data-item]"));
  // The Result pick list sits in the page's bottom bar, outside the form (its radios carry form=).
  var resultBox = doc.querySelector("input[data-result]");
  var result = resultBox ? resultBox.closest("[data-picklist]") : null;
  var conditions = form.querySelector("[data-conditions]");
  function resultValue() { return field(doc, "input[data-result]:checked"); }
  var chosen = Boolean(result && resultValue());

  function refresh() {
    items.forEach(function (el) {
      var limitText = el.querySelector("[data-limit-text]");
      if (el.getAttribute("data-kind") === "number" && limitText) {
        var state = limitState(field(el, "input"), num(el.getAttribute("data-limit")), "");
        el.classList.toggle("insp-over", state.exceeded);
      }
    });
    if (!result) return;
    var next = nextResult(resultValue(), chosen, suggestResult(items.map(readItem)));
    result.querySelectorAll("input[data-result]").forEach(function (b) { b.checked = b.value === next; });
    if (result.picklist) result.picklist.refresh();
    if (conditions) conditions.hidden = next !== "conditional";
  }

  form.addEventListener("input", function () { changes.edited(); refresh(); });
  form.addEventListener("change", function () { changes.edited(); refresh(); });
  if (result) {
    result.addEventListener("change", function () {
      chosen = Boolean(resultValue());
      changes.edited();
      refresh();
    });
  }
  form.addEventListener("submit", function (event) {
    if (tracker.busy()) {
      event.preventDefault(); // Save waits for the photos: an upload still running would be left out
      syncSave();
      return;
    }
    changes.saved();
  });
  refresh();
})(typeof window !== "undefined" ? window : this);
