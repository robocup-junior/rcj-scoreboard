# Vendored front-end assets

Third-party assets served locally (via `{% static %}`) so the UI keeps
working on venue networks without internet access. Files were downloaded
verbatim from jsDelivr and verified against the SRI `integrity` hashes
previously used in `templates/base.html`.

## Bootstrap 5.3.3 (MIT)

- `bootstrap/bootstrap.min.css` (+ `.map`)
  <https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css>
  `sha384-QWTKZyjpPEjISv5WaRU9OFeRpok6YctnYmDr5pNlyT2bRjXh0JMhjY6hW+ALEwIH`
- `bootstrap/bootstrap.bundle.min.js` (+ `.map`)
  <https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js>
  `sha384-YvpcrYf0tY3lHB60NNkmXc5s9fDVZLESaAA55NDzOxhy9GkcIdslK1eN7N6jIeHz`
- `bootstrap/LICENSE`
  <https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/LICENSE>

## SortableJS 1.15.2 (MIT)

- `sortablejs/Sortable.min.js` (no source map referenced)
  <https://cdn.jsdelivr.net/npm/sortablejs@1.15.2/Sortable.min.js>
  `sha384-BSxuMLxX+FCbTdYec3TbXlnMGEEM2QXTFdtDaveen71o+jswm2J36+xFqp8k4VHM`
- `sortablejs/LICENSE`
  <https://cdn.jsdelivr.net/npm/sortablejs@1.15.2/LICENSE>

## Upgrading

Download the new pinned version from jsDelivr (same paths as above with
the new version number), verify the sha384 digest against the release's
published SRI hash (`openssl dgst -sha384 -binary FILE | openssl base64
-A`), refresh the `.map` files, and update this README.
