# Robot Photo Upload Compression Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Compress robot inspection photos before upload when the browser supports it, and normalize every saved robot photo to a bounded evidence-quality JPEG on the server.

**Architecture:** Use a hybrid pipeline. A page-scoped vanilla JavaScript enhancer compresses capable browser uploads before POST, while a Pillow helper normalizes the final saved `RobotPhoto.image` for all clients. The existing Django upload URL, authorization, redirect/messages, inspection adoption, and storage cleanup contracts remain unchanged.

**Tech Stack:** Django 6, Python 3.14, uv, Pillow 12.2+, server-rendered templates, plain static JavaScript, pytest/pytest-django.

## Global Constraints

- Incoming server upload cap remains `10 * 1024 * 1024` bytes.
- Saved robot photos use max long edge `1920px`.
- Saved camera/photo output is JPEG at quality `80` with `.jpg` filename.
- Do not preserve full-resolution originals.
- Do not add model fields, migrations, npm, a bundler, or a runtime CDN dependency.
- Preserve private serving through `soccer:robot_photo_image`; never render direct `photo.image.url` or public `MEDIA_URL` links.
- Preserve `RobotPhoto.save()`, `RobotPhoto.clean()`, auditlog registration, inspection adoption, and post-commit storage cleanup semantics.
- Follow TDD: write each failing pytest before production Python/template changes.

---

## File structure

- Create `soccer/inspection_photos.py` for image-normalization constants and the pure upload normalizer. This keeps Pillow logic out of the form class and gives tests one importable unit.
- Modify `soccer/inspection_forms.py` only to call the normalizer from `RobotPhotoForm.clean_image()` after the existing incoming byte cap.
- Modify `templates/soccer/inspection/robot.html` to add a photo-form data hook, inline status element, and the new script include.
- Create `static/js/robot_photo_upload.js` as a plain IIFE progressive-enhancement script. It owns only robot-photo compression/submission.
- Extend `soccer/tests/test_inspection_photos.py` for integration coverage: upload normalization, EXIF orientation, authorized serving, template wiring, and existing cap behavior.
- Extend `soccer/tests/test_inspection_forms.py` only if form-level corrupt/normalizer error coverage is needed after `clean_image()` changes.

---

### Task 1: Server normalizes large uploads to bounded JPEG

**Files:**
- Create: `soccer/inspection_photos.py`
- Modify: `soccer/inspection_forms.py`
- Test: `soccer/tests/test_inspection_photos.py`

**Interfaces:**
- Produces: `soccer.inspection_photos.ROBOT_PHOTO_MAX_EDGE: int = 1920`
- Produces: `soccer.inspection_photos.ROBOT_PHOTO_JPEG_QUALITY: int = 80`
- Produces: `soccer.inspection_photos.normalize_robot_photo_upload(image: UploadedFile) -> SimpleUploadedFile`
- Consumes: `RobotPhotoForm.clean_image()` calls `normalize_robot_photo_upload(image)` after checking `image.size <= MAX_IMAGE_BYTES`.

- [ ] **Step 1: Write the failing bounded-JPEG integration test**

In `soccer/tests/test_inspection_photos.py`, update the imports and add helpers after `_png_upload()`:

```python
from soccer.inspection_photos import ROBOT_PHOTO_MAX_EDGE
```

```python
def _jpeg_upload(width=2600, height=1800, color="red", name="robot-original.jpg"):
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="JPEG", quality=95)
    payload = buf.getvalue()
    return SimpleUploadedFile(name, payload, content_type="image/jpeg"), payload
```

Add this test immediately after `test_editor_can_upload_photo`:

```python
def test_upload_normalizes_large_photo_to_bounded_jpeg(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    upload, original_payload = _jpeg_upload()

    resp = client.post(_upload_url(league, team), {"image": upload, "caption": "front"})

    assert resp.status_code in (302, 303)
    photo = RobotPhoto.objects.get(robot=team.robots.get(number=1))
    assert photo.image.name.endswith(".jpg")
    stored_path = tmp_path / photo.image.name
    assert stored_path.exists()
    assert stored_path.stat().st_size < len(original_payload)
    with Image.open(stored_path) as stored:
        assert stored.format == "JPEG"
        assert max(stored.size) <= ROBOT_PHOTO_MAX_EDGE
```

- [ ] **Step 2: Run the new test and verify it fails for the missing helper**

Run:

```bash
uv run pytest soccer/tests/test_inspection_photos.py::test_upload_normalizes_large_photo_to_bounded_jpeg -v
```

Expected: FAIL during import with `ModuleNotFoundError: No module named 'soccer.inspection_photos'`.

- [ ] **Step 3: Add the normalizer implementation**

Create `soccer/inspection_photos.py`:

```python
"""Image normalization helpers for robot inspection photos."""

import io
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile, UploadedFile
from django.utils.text import get_valid_filename
from PIL import Image, UnidentifiedImageError

ROBOT_PHOTO_MAX_EDGE = 1920
ROBOT_PHOTO_JPEG_QUALITY = 80


def _jpg_name(original_name: str | None) -> str:
    stem = Path(original_name or "robot-photo").stem or "robot-photo"
    return f"{get_valid_filename(stem) or 'robot-photo'}.jpg"


def normalize_robot_photo_upload(image: UploadedFile) -> SimpleUploadedFile:
    """Return a bounded JPEG upload for storage as ``RobotPhoto.image``.

    pixel-level normalization: max dimensions, RGB JPEG output, and
    filename/format consistency. EXIF orientation is added in Task 2 after its
    own failing test.
    """
    try:
        image.seek(0)
        with Image.open(image) as opened:
            normalized = opened.copy()
            normalized.thumbnail(
                (ROBOT_PHOTO_MAX_EDGE, ROBOT_PHOTO_MAX_EDGE),
                Image.Resampling.LANCZOS,
            )
            if normalized.mode not in {"RGB", "L"}:
                background = Image.new("RGB", normalized.size, "white")
                if "A" in normalized.getbands():
                    background.paste(normalized, mask=normalized.getchannel("A"))
                    normalized = background
                else:
                    normalized = normalized.convert("RGB")
            elif normalized.mode == "L":
                normalized = normalized.convert("RGB")
            else:
                normalized = normalized.copy()
            output = io.BytesIO()
            normalized.save(
                output,
                format="JPEG",
                quality=ROBOT_PHOTO_JPEG_QUALITY,
                optimize=True,
            )
    except (OSError, UnidentifiedImageError, ValueError):
        image.seek(0)
        raise
    finally:
        try:
            image.seek(0)
        except (AttributeError, OSError):
            pass

    payload = output.getvalue()
    return SimpleUploadedFile(
        _jpg_name(image.name),
        payload,
        content_type="image/jpeg",
    )
```

- [ ] **Step 4: Wire the form to call the normalizer**

In `soccer/inspection_forms.py`, add the import:

```python
from soccer.inspection_photos import normalize_robot_photo_upload
```

Replace `RobotPhotoForm.clean_image()` with:

```python
    def clean_image(self):
        image = self.cleaned_data["image"]
        if image.size > self.MAX_IMAGE_BYTES:
            raise forms.ValidationError("Photo is too large (maximum 10 MB).")
        try:
            return normalize_robot_photo_upload(image)
        except (OSError, ValueError) as exc:
            raise forms.ValidationError("Upload a valid image file.") from exc
```

- [ ] **Step 5: Run the bounded-JPEG test and verify it passes**

Run:

```bash
uv run pytest soccer/tests/test_inspection_photos.py::test_upload_normalizes_large_photo_to_bounded_jpeg -v
```

Expected: PASS.

- [ ] **Step 6: Run the existing upload and oversize tests**

Run:

```bash
uv run pytest soccer/tests/test_inspection_photos.py::test_editor_can_upload_photo soccer/tests/test_inspection_photos.py::test_oversize_photo_is_rejected -v
```

Expected: both PASS. `test_editor_can_upload_photo` may now store a `.jpg` even when the input helper creates PNG; that is expected.

- [ ] **Step 7: Commit Task 1**

```bash
git add soccer/inspection_photos.py soccer/inspection_forms.py soccer/tests/test_inspection_photos.py
git commit -F - <<'EOF'
feat: normalize robot photo uploads

Previously robot inspection uploads stored phone-camera originals, which kept
large files in media storage and made gallery loads heavier. This commit adds a
Pillow normalization step while preserving the existing upload form contract.

- Add `soccer.inspection_photos` with bounded JPEG normalization
- Call the normalizer from `RobotPhotoForm.clean_image`
- Cover large-photo upload normalization with a Django integration test
EOF
```

---

### Task 2: Preserve phone orientation during normalization

**Files:**
- Modify: `soccer/tests/test_inspection_photos.py`
- Modify: `soccer/inspection_photos.py` only if Task 1 omitted or broke EXIF transpose behavior

**Interfaces:**
- Consumes: `normalize_robot_photo_upload(image)` from Task 1.
- Produces: normalized JPEG pixels reflect EXIF orientation; stale EXIF orientation metadata is absent from saved output.

- [ ] **Step 1: Write the failing EXIF orientation test**

Add this helper near `_jpeg_upload()`:

```python
def _oriented_jpeg_upload():
    buf = io.BytesIO()
    image = Image.new("RGB", (120, 60), "blue")
    exif = image.getexif()
    exif[274] = 6  # Rotate 90 degrees clockwise when displayed.
    image.save(buf, format="JPEG", exif=exif.tobytes(), quality=95)
    return SimpleUploadedFile("sideways.jpg", buf.getvalue(), content_type="image/jpeg")
```

Add this test after `test_upload_normalizes_large_photo_to_bounded_jpeg`:

```python
def test_upload_applies_exif_orientation_before_storing(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))

    resp = client.post(_upload_url(league, team), {"image": _oriented_jpeg_upload()})

    assert resp.status_code in (302, 303)
    photo = RobotPhoto.objects.get(robot=team.robots.get(number=1))
    with Image.open(tmp_path / photo.image.name) as stored:
        assert stored.size == (60, 120)
        assert stored.getexif().get(274) is None
```

- [ ] **Step 2: Run the EXIF test and verify it fails if orientation is not handled**

Run:

```bash
uv run pytest soccer/tests/test_inspection_photos.py::test_upload_applies_exif_orientation_before_storing -v
```

Expected: FAIL with stored size `(120, 60)` because Task 1 copied pixels without applying EXIF orientation.

- [ ] **Step 3: Implement the minimal EXIF fix**

In `soccer/inspection_photos.py`, change the Pillow import:

```python
from PIL import Image, ImageOps, UnidentifiedImageError
```

Then replace the image copy line with the transposed image:

```python
normalized = ImageOps.exif_transpose(opened)
```

Keep the JPEG save call free of `exif=...` so the saved file has rotated pixels
instead of stale orientation metadata.

- [ ] **Step 4: Run the EXIF and bounded-JPEG tests**

Run:

```bash
uv run pytest soccer/tests/test_inspection_photos.py::test_upload_applies_exif_orientation_before_storing soccer/tests/test_inspection_photos.py::test_upload_normalizes_large_photo_to_bounded_jpeg -v
```

Expected: both PASS.

- [ ] **Step 5: Commit Task 2**

```bash
git add soccer/inspection_photos.py soccer/tests/test_inspection_photos.py
git commit -F - <<'EOF'
fix: normalize robot photo orientation

Previously phone JPEG orientation could depend on EXIF metadata that is easy to
lose during re-encoding. This commit pins the upload path to store rotated pixels
with no stale orientation requirement.

- Add EXIF orientation regression coverage for robot photos
- Ensure uploaded photos are transposed before resize and JPEG save
EOF
```

---

### Task 3: Wire the robot page for progressive enhancement

**Files:**
- Modify: `templates/soccer/inspection/robot.html`
- Create: `static/js/robot_photo_upload.js`
- Test: `soccer/tests/test_inspection_photos.py`

**Interfaces:**
- Produces: robot photo form carries `data-robot-photo-upload`.
- Produces: file input carries `data-robot-photo-input`.
- Produces: status element carries `data-robot-photo-status` and `aria-live="polite"`.
- Produces: page includes `{% static 'js/robot_photo_upload.js' %}` with `defer`.
- Consumes: no backend API changes; script posts to the existing form action.

- [ ] **Step 1: Write the failing template wiring test**

Add this test after `test_robot_page_renders_photo_through_authorized_url`:

```python
def test_robot_page_wires_photo_upload_enhancer(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    page = reverse(
        "soccer:robot_inspection",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": 1,
        },
    )

    resp = client.get(page)

    assert resp.status_code == 200
    assert b"data-robot-photo-upload" in resp.content
    assert b"data-robot-photo-input" in resp.content
    assert b"data-robot-photo-status" in resp.content
    assert b"aria-live=\"polite\"" in resp.content
    assert b"js/robot_photo_upload.js" in resp.content
```

- [ ] **Step 2: Run the template wiring test and verify it fails**

Run:

```bash
uv run pytest soccer/tests/test_inspection_photos.py::test_robot_page_wires_photo_upload_enhancer -v
```

Expected: FAIL because the template does not yet render the data hooks or script.

- [ ] **Step 3: Update the robot template**

In `templates/soccer/inspection/robot.html`, change the photo form block to this shape:

```html
    <form method="post" enctype="multipart/form-data" class="panel-body photo-upload-row"
          data-robot-photo-upload
          action="{% url 'soccer:robot_photo_upload' slug=tournament.slug abbrev=league.abbrev team_pk=team.pk number=robot.number %}">
      {% csrf_token %}
      <input type="file" name="image" accept="image/*" capture="environment"
             data-robot-photo-input
             class="form-control" aria-label="Photo">
      <input type="text" name="caption" placeholder="Caption (optional)"
             class="form-control" aria-label="Caption">
      <button type="submit" class="btn btn-outline-primary">Upload photo</button>
      <span class="muted" data-robot-photo-status aria-live="polite"></span>
    </form>
```

At the end of the template content, after the existing script includes, add:

```html
<script src="{% static 'js/robot_photo_upload.js' %}" defer></script>
```

If the template does not already load `{% load static %}`, add it at the top of the file:

```django
{% load static %}
```

- [ ] **Step 4: Create a minimal script file**

Create `static/js/robot_photo_upload.js` with a no-op enhancer so the static path exists before Task 4 fills behavior:

```javascript
(() => {
  "use strict";

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("form[data-robot-photo-upload]").forEach((form) => {
      form.dataset.robotPhotoReady = "1";
    });
  });
})();
```

- [ ] **Step 5: Run the template wiring test and existing authorized URL test**

Run:

```bash
uv run pytest soccer/tests/test_inspection_photos.py::test_robot_page_wires_photo_upload_enhancer soccer/tests/test_inspection_photos.py::test_robot_page_renders_photo_through_authorized_url -v
```

Expected: both PASS. The authorized URL test must still assert `photo.image.url` is not rendered.

- [ ] **Step 6: Commit Task 3**

```bash
git add templates/soccer/inspection/robot.html static/js/robot_photo_upload.js soccer/tests/test_inspection_photos.py
git commit -F - <<'EOF'
feat: wire robot photo upload enhancer

Previously the robot photo form had no scoped hook for upload optimization. This
commit adds explicit progressive-enhancement wiring without changing the native
multipart fallback.

- Mark the robot photo form, file input, and status text with data hooks
- Include a page-scoped `robot_photo_upload.js` script
- Test that the robot page exposes the enhancer wiring
EOF
```

---

### Task 4: Implement browser pre-compression and fetch submit

**Files:**
- Modify: `static/js/robot_photo_upload.js`
- Manual verification: robot inspection page in a browser

**Interfaces:**
- Consumes: Task 3 data hooks.
- Produces: supported browsers POST a smaller JPEG `File` under form field `image` when optimization succeeds.
- Produces: unsupported browsers or compression failures use the existing native form submit path.

- [ ] **Step 1: Replace the no-op script with the compressor**

Replace all of `static/js/robot_photo_upload.js` with:

```javascript
(() => {
  "use strict";

  const MAX_EDGE = 1920;
  const JPEG_QUALITY = 0.8;

  function hasSupport() {
    const canvas = document.createElement("canvas");
    return Boolean(
      window.File &&
        window.Blob &&
        window.FormData &&
        window.URL &&
        canvas.getContext &&
        canvas.toBlob
    );
  }

  function setStatus(form, message) {
    const status = form.querySelector("[data-robot-photo-status]");
    if (status) status.textContent = message || "";
  }

  function setBusy(form, busy) {
    const button = form.querySelector('button[type="submit"]');
    if (button) button.disabled = busy;
  }

  function jpgName(file) {
    const base = (file.name || "robot-photo").replace(/\.[^.]*$/, "") || "robot-photo";
    return `${base}.jpg`;
  }

  function loadImageFromFile(file) {
    if (window.createImageBitmap) {
      return window.createImageBitmap(file, { imageOrientation: "from-image" });
    }
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const image = new Image();
      image.onload = () => {
        URL.revokeObjectURL(url);
        resolve(image);
      };
      image.onerror = () => {
        URL.revokeObjectURL(url);
        reject(new Error("Could not decode image"));
      };
      image.src = url;
    });
  }

  function dimensionsFor(width, height) {
    const longest = Math.max(width, height);
    if (longest <= MAX_EDGE) return { width, height };
    const scale = MAX_EDGE / longest;
    return {
      width: Math.max(1, Math.round(width * scale)),
      height: Math.max(1, Math.round(height * scale)),
    };
  }

  function canvasToBlob(canvas) {
    return new Promise((resolve, reject) => {
      canvas.toBlob(
        (blob) => {
          if (blob) resolve(blob);
          else reject(new Error("Could not encode image"));
        },
        "image/jpeg",
        JPEG_QUALITY
      );
    });
  }

  async function optimizeFile(file) {
    if (!file || !file.type || !file.type.startsWith("image/")) return file;
    const decoded = await loadImageFromFile(file);
    const sourceWidth = decoded.width || decoded.naturalWidth;
    const sourceHeight = decoded.height || decoded.naturalHeight;
    if (!sourceWidth || !sourceHeight) return file;

    const target = dimensionsFor(sourceWidth, sourceHeight);
    const canvas = document.createElement("canvas");
    canvas.width = target.width;
    canvas.height = target.height;
    const context = canvas.getContext("2d", { alpha: false });
    context.fillStyle = "#fff";
    context.fillRect(0, 0, target.width, target.height);
    context.drawImage(decoded, 0, 0, target.width, target.height);
    if (decoded.close) decoded.close();

    const blob = await canvasToBlob(canvas);
    if (blob.size >= file.size) return file;
    return new File([blob], jpgName(file), {
      type: "image/jpeg",
      lastModified: Date.now(),
    });
  }

  async function submitEnhanced(form, file) {
    const formData = new FormData(form);
    formData.set("image", file, file.name);
    const response = await fetch(form.action, {
      method: "POST",
      body: formData,
      credentials: "same-origin",
    });
    window.location.assign(response.url || window.location.href);
  }

  function enhanceForm(form) {
    const input = form.querySelector("[data-robot-photo-input]");
    if (!input || !hasSupport()) return;

    form.addEventListener("submit", async (event) => {
      const file = input.files && input.files[0];
      if (!file) return;

      event.preventDefault();
      setBusy(form, true);
      setStatus(form, "Preparing photo…");

      let uploadFile = file;
      try {
        uploadFile = await optimizeFile(file);
      } catch (_error) {
        uploadFile = file;
      }

      setStatus(
        form,
        uploadFile === file ? "Uploading original photo…" : "Uploading optimized photo…"
      );

      try {
        await submitEnhanced(form, uploadFile);
      } catch (_error) {
        setBusy(form, false);
        setStatus(form, "Upload failed. Please try again.");
      }
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("form[data-robot-photo-upload]").forEach(enhanceForm);
  });
})();
```

- [ ] **Step 2: Run automated regression tests for server/template behavior**

Run:

```bash
uv run pytest soccer/tests/test_inspection_photos.py::test_robot_page_wires_photo_upload_enhancer soccer/tests/test_inspection_photos.py::test_editor_can_upload_photo -v
```

Expected: both PASS. These tests do not execute JavaScript; they guard the backend fallback and wiring.

- [ ] **Step 3: Manual browser smoke for optimized path**

Run the development server if needed:

```bash
uv run python manage.py runserver 0.0.0.0:8000
```

In a browser:

1. Open a robot inspection page as an editor.
2. Select a large JPEG photo.
3. Confirm status changes from `Preparing photo…` to `Uploading optimized photo…`.
4. Confirm the request completes and redirects back to the robot page.
5. Confirm the Django success message appears.
6. Confirm the uploaded image appears in the gallery.
7. Inspect the network request payload if browser devtools are available; the `image` part should be a `.jpg` smaller than the original file.

Expected: optimized upload succeeds and renders through the existing gallery.

- [ ] **Step 4: Manual browser smoke for fallback path**

Temporarily force a compression failure from devtools by running this before submit:

```javascript
HTMLCanvasElement.prototype.toBlob = function () { throw new Error("forced failure"); };
```

Then submit another photo.

Expected: status says `Uploading original photo…`, the upload still succeeds through the same Django endpoint, and the server normalizes the saved file.

- [ ] **Step 5: Commit Task 4**

```bash
git add static/js/robot_photo_upload.js
git commit -F - <<'EOF'
feat: compress robot photos before upload

Previously capable browsers submitted original camera files even though the
server now stores normalized evidence photos. This commit adds a page-scoped
progressive enhancement that uploads a smaller JPEG when browser APIs allow it.

- Resize and encode robot photos in the browser before POST
- Preserve native multipart fallback for unsupported browsers and failures
- Keep redirects and Django flash messages by navigating to the fetch response URL
EOF
```

---

### Task 5: Run targeted regression suite and document verification

**Files:**
- Modify only if tests expose a regression in task-owned files.
- No docs changes unless implementation diverged from the approved spec.

**Interfaces:**
- Consumes: all prior tasks.
- Produces: verified upload path covering server normalization, template wiring, private serving, storage cleanup, and inspection adoption.

- [ ] **Step 1: Run primary photo tests**

Run:

```bash
uv run pytest soccer/tests/test_inspection_photos.py -v
```

Expected: PASS. This covers upload, delete, authorized serving, template image URLs, oversize rejection, cleanup, and new normalization behavior.

- [ ] **Step 2: Run form-level photo tests**

Run:

```bash
uv run pytest soccer/tests/test_inspection_forms.py -v -k photo
```

Expected: PASS.

- [ ] **Step 3: Run inspection record photo regressions**

Run:

```bash
uv run pytest soccer/tests/test_inspection_record_view.py -v -k photo
```

Expected: PASS. Same-day photo adoption and read-only history listing must still work.

- [ ] **Step 4: Run model photo invariants**

Run:

```bash
uv run pytest soccer/tests/test_inspection_models.py -v -k photo
```

Expected: PASS. Storage path and same-robot inspection invariants must still hold.

- [ ] **Step 5: Run combined targeted suite**

Run:

```bash
uv run pytest soccer/tests/test_inspection_photos.py soccer/tests/test_inspection_forms.py soccer/tests/test_inspection_record_view.py soccer/tests/test_inspection_models.py -v -k 'photo or RobotPhoto'
```

Expected: PASS.

- [ ] **Step 6: Run formatter/linter checks for touched Python and static files**

Run:

```bash
uv run ruff format --check soccer/inspection_photos.py soccer/inspection_forms.py soccer/tests/test_inspection_photos.py soccer/tests/test_inspection_forms.py
```

Expected: PASS.

Run:

```bash
uv run ruff check soccer/inspection_photos.py soccer/inspection_forms.py soccer/tests/test_inspection_photos.py soccer/tests/test_inspection_forms.py
```

Expected: PASS.

- [ ] **Step 7: Final commit if verification required code adjustments**

If Step 1-6 forced code changes, commit them:

```bash
git add soccer/inspection_photos.py soccer/inspection_forms.py soccer/tests/test_inspection_photos.py soccer/tests/test_inspection_forms.py templates/soccer/inspection/robot.html static/js/robot_photo_upload.js
git commit -F - <<'EOF'
fix: harden robot photo compression regressions

Previously final verification exposed small mismatches in the robot photo
compression path. This commit folds those corrections into the feature branch so
server normalization and browser enhancement agree with the approved contract.

- Keep targeted photo regression tests green
- Align implementation details with the upload compression design
EOF
```

If Step 1-6 passed without code changes, do not create an empty commit.
