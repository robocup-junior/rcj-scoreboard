# Robot photo upload compression — design

## Problem

Robot inspection photo uploads are slow because the app sends and stores the
phone-camera original. The upload form in
`templates/soccer/inspection/robot.html` is a plain multipart POST with
`<input type="file" name="image" accept="image/*" capture="environment">`.
There is no photo-specific JavaScript today, so the browser sends the selected
file unchanged.

The server receives that original file in `RobotPhotoUploadView`, validates it
with `RobotPhotoForm`, and stores it through `RobotPhoto.image`. The current
10 MiB cap protects storage, but it is enforced only after Django receives and
parses the multipart body. That means a slow venue uplink still pays the full
cost for a 3-8 MiB phone photo, and an oversized photo still burns upload time
before the app rejects it.

The gallery has a second byte-cost issue: robot pages render thumbnails at
`width="160"`, but the image URL streams the stored original through the
authorized `RobotPhotoServeView`. Reducing the stored file also reduces later
page loads.

The product decision is to prioritize faster uploads over preserving the
phone's full-resolution original. The stored evidence image should be optimized,
not archival original quality.

## Goals / non-goals

**Goals**

- Reduce upload bytes before the request leaves capable browsers.
- Store bounded, evidence-quality optimized robot photos for all successful
  uploads.
- Keep the existing upload URL, form fields, redirect/messages, authorization,
  inspection adoption, and storage cleanup semantics.
- Keep no-JS and unsupported-browser uploads working through the current server
  path.
- Avoid adding a Node/npm build pipeline or runtime CDN dependency for one form.

**Non-goals**

- Do not preserve full-resolution originals.
- Do not add `RobotPhoto` fields or migrations for original/thumbnail pairs in
  the first pass.
- Do not expose direct `MEDIA_URL` links or public media routes; photos remain
  private tournament content served through `RobotPhotoServeView`.
- Do not raise the 10 MiB incoming request cap. The reverse-proxy/body-size
  deployment contract remains unchanged.
- Do not add a JavaScript package manager or bundler.

## Current flow

1. `RobotInspectionView._render()` passes `robot.photos.all()` to
   `templates/soccer/inspection/robot.html`.
2. The photo form posts `image` and optional `caption` to
   `soccer:robot_photo_upload` as native `multipart/form-data`.
3. `RobotPhotoUploadView.post()` binds `RobotPhotoForm(request.POST,
   request.FILES)`.
4. `RobotPhotoForm.clean_image()` rejects files larger than 10 MiB.
5. A valid upload becomes one `RobotPhoto` linked to the URL-scoped robot,
   current user, and today's existing inspection if one exists.
6. `RobotPhoto.image` stores the uploaded file under
   `robots/<tournament_id>/<team_pk>/<filename>` using filesystem storage.
7. `RobotPhotoServeView` rechecks authorization/scope and streams the stored
   file with `FileResponse(photo.image.open("rb"))`.
8. Deleting the row removes the stored file after transaction commit via the
   existing `post_delete` receiver.

Those contracts stay intact.

## Design

Use a hybrid pipeline:

1. **Browser pre-compression** as progressive enhancement to reduce upload
   bytes on capable phones.
2. **Server-side Pillow normalization** as the authoritative saved-file
   contract for every successful upload.

Client compression is an optimization. Server validation and normalization are
still the source of truth.

### Image contract

Initial constants:

- Maximum long edge: `1920px`.
- Output format: JPEG for normal camera/photo uploads.
- JPEG quality: `0.80`.
- Incoming server cap: unchanged at `10 * 1024 * 1024` bytes.
- Do not upscale images.
- Apply EXIF orientation to pixels before metadata is stripped.
- Use a `.jpg` extension when the stored bytes are JPEG.
- Normalize successful uploads to the canonical saved format even when an
  already-tiny image would grow slightly; predictable orientation, metadata, and
  filename behavior are more important than preserving exact small-file bytes.

`1920px` keeps enough detail for inspection evidence while cutting typical phone
photos by most of their bytes. If field use proves that zoom/detail is still
more than needed, the constant can be lowered to `1600px` later without changing
schema or flow.

### Browser pre-compression

Add a page-scoped static script, for example
`static/js/robot_photo_upload.js`, written as a plain IIFE like the existing
static JavaScript files. Load it only from
`templates/soccer/inspection/robot.html`.

Mark the photo form/input with explicit data attributes. Do not bind to the
shared `.photo-upload-row` class because that class is also used by module forms
on the same page.

On submit:

1. Find the selected `image` file. If none exists, let the native submit proceed
   so the existing form error path handles it.
2. Feature-detect `File`, `Blob`, `FormData`, canvas, `HTMLCanvasElement.toBlob`,
   and image decoding support. If unsupported, let the native submit proceed.
3. Disable the submit button and show inline status text.
4. Decode the file using `createImageBitmap` where available, with an
   object-URL-backed `Image` fallback.
5. Draw to a canvas capped to the configured maximum long edge.
6. Export JPEG with quality `0.80`.
7. If the optimized blob is smaller than the original, submit that blob as
   `image` with a matching `.jpg` filename. If it is not smaller or compression
   fails, submit the original file.
8. Submit with `fetch(form.action, { method: "POST", body: FormData,
   credentials: "same-origin" })`. Do not set `Content-Type`; the browser must
   provide the multipart boundary.
9. Navigate to the response URL after Django redirects so existing flash
   messages render on the normal robot page.
10. Re-enable the button only if the request fails before navigation.

The status text should use existing visual primitives and stay terse:

- `Preparing photo…`
- `Uploading optimized photo…`
- `Uploading original photo…` when falling back
- `Upload failed. Please try again.` on network failure

No-JS behavior remains the current native form submit.

### Server-side normalization

Add a focused helper near the inspection/photo code, for example in
`soccer/inspection_forms.py` or a small inspection photo helper module imported
by the form/view. The helper should accept the uploaded image and return a file
object suitable for `RobotPhoto.image`.

The helper should:

1. Open the upload with Pillow.
2. Validate/load image data and fail through the normal form error path for
   corrupt or unsupported images.
3. Apply `ImageOps.exif_transpose()`.
4. Bound dimensions to the configured max long edge without upscaling.
5. Convert camera-photo images to RGB JPEG at quality `80`.
6. Produce a filename whose extension matches the encoded bytes.
7. Normalize successful uploads to the canonical JPEG contract. Avoiding
   recompression is allowed only if the implementation can still prove the same
   orientation, metadata, dimension, and filename guarantees.

Keep `RobotPhotoForm.MAX_IMAGE_BYTES` as a pre-normalization incoming-size cap.
The cap protects Django temp storage and matches the production reverse-proxy
expectation documented for robot photo uploads.

The normalization point should preserve existing model behavior:

- `RobotPhoto.save()` still runs.
- `RobotPhoto.clean()` still enforces the same-robot inspection invariant.
- The post-delete storage cleanup still deletes the actual stored file after
  commit.
- Inspection adoption still works because `inspection=None`, `created_at`, and
  per-row `save()` semantics do not change.

### Serving/gallery behavior

The first pass stores only optimized images, so the existing authorized image URL
can continue to stream `photo.image`. That reduces both upload storage and later
gallery page downloads without adding derivative files.

Do not add a separate thumbnail route yet. A thumbnail model field or derivative
file would require more lifecycle handling: migration, generation, rollback
semantics, deletion/cascade cleanup, and backfill. If optimized `1920px` JPEGs
are still too heavy in real galleries, thumbnails can be a later targeted change.

## Files expected to change

| File | Change |
| --- | --- |
| `templates/soccer/inspection/robot.html` | Add photo-specific data hooks, inline status element, and include `robot_photo_upload.js`. |
| `static/js/robot_photo_upload.js` | New progressive-enhancement browser compressor/uploader. |
| `soccer/inspection_forms.py` or a focused helper module | Add Pillow normalization and call it from the robot photo form/view path. |
| `soccer/tests/test_inspection_photos.py` | Add TDD coverage for normalized storage, serving, EXIF orientation, and preserved oversize rejection. |
| `soccer/tests/test_inspection_forms.py` | Add focused form/helper tests if normalization lives at form level. |

No migration is expected.

## Testing plan

Follow TDD: write each failing pytest before production code.

Automated tests:

- `soccer/tests/test_inspection_photos.py`
  - A large synthetic image upload creates one `RobotPhoto` and stores a
    decodable image with max dimension `<= 1920`.
  - The stored filename/extension matches the encoded format.
  - An EXIF-oriented non-square JPEG is stored with pixels transposed and no
    stale orientation requirement.
  - The existing oversize rejection still rejects before saving a row or file.
  - The authorized image view still serves the optimized image.
  - Existing delete/cascade/rollback cleanup tests continue to pass for the
    processed stored file.
- `soccer/tests/test_inspection_forms.py`
  - Add form/helper-level tests only if the helper is called by the form.
- `soccer/tests/test_inspection_record_view.py -k photo`
  - Existing same-day adoption and read-only history behavior should continue to
    pass unchanged.

Targeted commands:

```bash
uv run pytest soccer/tests/test_inspection_photos.py -v
uv run pytest soccer/tests/test_inspection_forms.py -v -k photo
uv run pytest soccer/tests/test_inspection_record_view.py -v -k photo
uv run pytest soccer/tests/test_inspection_models.py -v -k photo
uv run pytest soccer/tests/test_inspection_photos.py soccer/tests/test_inspection_forms.py soccer/tests/test_inspection_record_view.py soccer/tests/test_inspection_models.py -v -k 'photo or RobotPhoto'
```

Manual/browser smoke test, because the repo has no JavaScript test harness:

1. Open a robot inspection page.
2. Select a large local image or capture a phone photo.
3. Confirm status text appears while preparing/uploading.
4. Confirm the network request uploads an optimized file smaller than the
   original on supported browsers.
5. Confirm the page redirects back and displays the normal Django success
   message.
6. Confirm the gallery displays the photo through the authorized image route.
7. Force compression failure or use an unsupported browser path and confirm the
   native/original upload fallback still works.

## Risks / edge cases

- **Client support.** Canvas and image decoding vary across mobile browsers. The
  script must fail open to the current native upload path.
- **HEIC/HEIF.** Some phones may produce HEIC. Browser decoding and Pillow support
  are not guaranteed without extra dependencies. The first pass does not promise
  HEIC support; unsupported uploads should fail through the existing form error
  path or fall back to original submission when browser compression cannot decode.
- **EXIF orientation.** Naive re-encoding can make phone photos sideways.
  Server-side `ImageOps.exif_transpose()` is required before saving.
- **Filename/content type.** `FileResponse` infers content type from the stored
  filename, so JPEG bytes must be stored under a `.jpg` name.
- **Alpha/transparency.** Robot camera photos should not need transparency. If a
  PNG with alpha is uploaded, the normalizer should either composite on white or
  keep a safe non-JPEG representation deliberately.
- **Synchronous CPU.** Pillow work happens during POST. The 10 MiB cap and max
  dimensions bound this; if tournament concurrency proves high, background
  processing or client-only compression can be revisited.
- **Double submits.** The browser enhancer must disable the submit button during
  compression/upload and guard against repeated submissions.
- **Private media.** Do not optimize by linking directly to `MEDIA_URL`; that
  would bypass the authorization contract and contradict existing tests.

## Rollout

This is a clean cutover for new uploads only. Existing stored robot photos remain
as-is. The app does not need a backfill because the reported pain is future
uploads during inspection, and adding a media backfill would introduce file
lifecycle risk outside the upload path.

If old full-size galleries remain slow after the cutover, a separate operational
backfill or thumbnail route can be designed with its own storage cleanup tests.
