# Task 1 Report: Server normalizes large uploads to bounded JPEG

## Summary

Implemented Task 1 only:

- Added `soccer/inspection_photos.py` with bounded JPEG normalization helpers.
- Wired `RobotPhotoForm.clean_image()` to normalize uploads after the existing 10 MB size check.
- Extended `soccer/tests/test_inspection_photos.py` with `test_upload_normalizes_large_photo_to_bounded_jpeg` and the requested JPEG helper/import.

No EXIF orientation behavior, template/JS wiring, browser compression, or project-wide tests were added or run. I did not manually run formatters or linters; the repository's pre-commit hooks invoked them during commit attempts, modified files, and reported a lint issue, so I fixed the issue and reran the targeted tests below before the final commit.

## TDD RED

Command:

```bash
uv run pytest soccer/tests/test_inspection_photos.py::test_upload_normalizes_large_photo_to_bounded_jpeg -v
```

Observed expected failure before production code existed:

```text
============================= test session starts ==============================
platform darwin -- Python 3.14.5, pytest-9.0.3, pluggy-1.6.0 -- /Users/mrshu/orca/workspaces/rcj-scoreboard/compress-images-before-uploading/.venv/bin/python
cachedir: .pytest_cache
django: version: 6.0.4, settings: rcj_scoreboard.settings (from ini)
rootdir: /Users/mrshu/orca/workspaces/rcj-scoreboard/compress-images-before-uploading
configfile: pyproject.toml
plugins: cov-7.1.0, xdist-3.8.0, env-1.6.0, Faker-40.13.0, django-4.12.0
collecting ... collected 0 items / 1 error

==================================== ERRORS ====================================
___________ ERROR collecting soccer/tests/test_inspection_photos.py ____________
ImportError while importing test module '/Users/mrshu/orca/workspaces/rcj-scoreboard/compress-images-before-uploading/soccer/tests/test_inspection_photos.py'.
Hint: make sure your test modules/packages have valid Python names.
Traceback:
/opt/homebrew/Cellar/python@3.14/3.14.5/Frameworks/Python.framework/Versions/3.14/lib/python3.14/importlib/__init__.py:88: in import_module
    return _bootstrap._gcd_import(name[level:], package, level)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
soccer/tests/test_inspection_photos.py:7: in <module>
    from soccer.inspection_photos import ROBOT_PHOTO_MAX_EDGE
E   ModuleNotFoundError: No module named 'soccer.inspection_photos'
=========================== short test summary info ============================
ERROR soccer/tests/test_inspection_photos.py
=============================== 1 error in 0.06s ===============================
ERROR: found no collectors for /Users/mrshu/orca/workspaces/rcj-scoreboard/compress-images-before-uploading/soccer/tests/test_inspection_photos.py::test_upload_normalizes_large_photo_to_bounded_jpeg
```

## GREEN Implementation Notes

- `normalize_robot_photo_upload(image)` seeks to the beginning, opens with Pillow, thumbnails to `ROBOT_PHOTO_MAX_EDGE = 1920`, converts to RGB-compatible JPEG output, and returns a `SimpleUploadedFile` with `.jpg` filename and `image/jpeg` content type.
- Invalid/unreadable images propagate as `OSError`/`ValueError` for `RobotPhotoForm.clean_image()` to convert into the existing form validation path.
- `RobotPhotoForm.clean_image()` keeps the existing byte-size rejection before normalization.

## TDD GREEN

Command:

```bash
uv run pytest soccer/tests/test_inspection_photos.py::test_upload_normalizes_large_photo_to_bounded_jpeg -v
```

Observed passing output after the final implementation:

```text
============================= test session starts ==============================
platform darwin -- Python 3.14.5, pytest-9.0.3, pluggy-1.6.0 -- /Users/mrshu/orca/workspaces/rcj-scoreboard/compress-images-before-uploading/.venv/bin/python
cachedir: .pytest_cache
django: version: 6.0.4, settings: rcj_scoreboard.settings (from ini)
rootdir: /Users/mrshu/orca/workspaces/rcj-scoreboard/compress-images-before-uploading
configfile: pyproject.toml
plugins: cov-7.1.0, xdist-3.8.0, env-1.6.0, Faker-40.13.0, django-4.12.0
collecting ... collected 1 item

soccer/tests/test_inspection_photos.py::test_upload_normalizes_large_photo_to_bounded_jpeg PASSED [100%]

============================== 1 passed in 0.87s ===============================
```

## Targeted Regression Tests

Command:

```bash
uv run pytest soccer/tests/test_inspection_photos.py::test_editor_can_upload_photo soccer/tests/test_inspection_photos.py::test_oversize_photo_is_rejected -v
```

Observed passing output after the final implementation:

```text
============================= test session starts ==============================
platform darwin -- Python 3.14.5, pytest-9.0.3, pluggy-1.6.0 -- /Users/mrshu/orca/workspaces/rcj-scoreboard/compress-images-before-uploading/.venv/bin/python
cachedir: .pytest_cache
django: version: 6.0.4, settings: rcj_scoreboard.settings (from ini)
rootdir: /Users/mrshu/orca/workspaces/rcj-scoreboard/compress-images-before-uploading
configfile: pyproject.toml
plugins: cov-7.1.0, xdist-3.8.0, env-1.6.0, Faker-40.13.0, django-4.12.0
collecting ... collected 2 items

soccer/tests/test_inspection_photos.py::test_editor_can_upload_photo PASSED [ 50%]
soccer/tests/test_inspection_photos.py::test_oversize_photo_is_rejected PASSED [100%]

============================== 2 passed in 0.78s ===============================
```

## Self-Review Notes

- Confirmed the new test failed first for the required reason: `ModuleNotFoundError: No module named 'soccer.inspection_photos'`.
- Kept production code limited to the Task 1 interfaces and wiring in the brief.
- Did not implement EXIF orientation correction; the module docstring/comment explicitly leaves that for Task 2.
- Did not touch templates, JavaScript/browser compression, or unrelated upload flows.
- Ran only the targeted pytest commands required by the brief, with reruns after commit hooks modified files.

## Task 1 Review Fix: Exception Syntax and Serving Test

### Review Findings Addressed

- Changed `soccer/inspection_photos.py` to catch image normalization errors with a parenthesized Python 3 exception tuple.
- Updated `test_photo_served_to_editor_via_authorized_view` to upload through the existing POST helper, read bytes from `robot_photo_image`, and verify the streamed normalized output is a decodable JPEG instead of asserting PNG magic bytes.
- Did not implement EXIF orientation, template/JS changes, browser compression, or unrelated cleanup.

### Covering Test Command

```bash
uv run pytest soccer/tests/test_inspection_photos.py::test_upload_normalizes_large_photo_to_bounded_jpeg soccer/tests/test_inspection_photos.py::test_photo_served_to_editor_via_authorized_view soccer/tests/test_inspection_photos.py::test_editor_can_upload_photo soccer/tests/test_inspection_photos.py::test_oversize_photo_is_rejected -v
```

### Covering Test Output

```text
============================= test session starts ==============================
platform darwin -- Python 3.14.5, pytest-9.0.3, pluggy-1.6.0 -- /Users/mrshu/orca/workspaces/rcj-scoreboard/compress-images-before-uploading/.venv/bin/python
cachedir: .pytest_cache
django: version: 6.0.4, settings: rcj_scoreboard.settings (from ini)
rootdir: /Users/mrshu/orca/workspaces/rcj-scoreboard/compress-images-before-uploading
configfile: pyproject.toml
plugins: cov-7.1.0, xdist-3.8.0, env-1.6.0, Faker-40.13.0, django-4.12.0
collecting ... collected 4 items

soccer/tests/test_inspection_photos.py::test_upload_normalizes_large_photo_to_bounded_jpeg PASSED [ 25%]
soccer/tests/test_inspection_photos.py::test_photo_served_to_editor_via_authorized_view PASSED [ 50%]
soccer/tests/test_inspection_photos.py::test_editor_can_upload_photo PASSED [ 75%]
soccer/tests/test_inspection_photos.py::test_oversize_photo_is_rejected PASSED [100%]

============================== 4 passed in 0.87s ===============================
```

### Self-Review

- Confirmed the prior serving assertion failed because the authorized view now streams JPEG bytes (`ff d8 ff`), not PNG bytes.
- Confirmed the updated serving test validates the end-to-end upload and authorized response path using real Pillow decoding.
- Confirmed the exception handler now uses the parenthesized tuple syntax requested by review.
- Confirmed scope stayed limited to Task 1 review blockers.

### Final Post-Format Verification

```text
============================= test session starts ==============================
platform darwin -- Python 3.14.5, pytest-9.0.3, pluggy-1.6.0 -- /Users/mrshu/orca/workspaces/rcj-scoreboard/compress-images-before-uploading/.venv/bin/python
cachedir: .pytest_cache
django: version: 6.0.4, settings: rcj_scoreboard.settings (from ini)
rootdir: /Users/mrshu/orca/workspaces/rcj-scoreboard/compress-images-before-uploading
configfile: pyproject.toml
plugins: cov-7.1.0, xdist-3.8.0, env-1.6.0, Faker-40.13.0, django-4.12.0
collecting ... collected 4 items

soccer/tests/test_inspection_photos.py::test_upload_normalizes_large_photo_to_bounded_jpeg PASSED [ 25%]
soccer/tests/test_inspection_photos.py::test_photo_served_to_editor_via_authorized_view PASSED [ 50%]
soccer/tests/test_inspection_photos.py::test_editor_can_upload_photo PASSED [ 75%]
soccer/tests/test_inspection_photos.py::test_oversize_photo_is_rejected PASSED [100%]

============================== 4 passed in 0.90s ===============================
```
