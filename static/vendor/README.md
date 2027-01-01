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

## Inter 4.001 and Geist Mono 1.701 (SIL Open Font License 1.1)

The two typefaces are in `static/fonts/inter/` and `static/fonts/geist-mono/`, each with
its `OFL.txt`, and `static/css/fonts.css` holds their `@font-face` rules. The site serves
them itself, so a visitor's browser sends nothing to Google.

The files are the woff2 files Google Fonts served on 1 January 2027 for
`css2?family=Inter:wght@400;500;600;700&family=Geist+Mono:wght@400;500;600`
(`fonts.gstatic.com/s/inter/v21/` and `/s/geistmono/v6/`), unchanged: one variable file
per script (`latin`, `latin-ext`, `cyrillic`, `cyrillic-ext`, `vietnamese`, for Inter also
`greek` and `greek-ext`, for Geist Mono also `symbols2`) that holds every weight. The
`unicode-range` of each rule in `fonts.css` is the one Google's stylesheet gave its file.
To take a newer version, request that stylesheet with a current browser's `User-Agent`,
download the files it names under the same names, and copy any changed `unicode-range`.

## Upgrading

Download the new pinned version from jsDelivr (same paths as above with
the new version number), verify the sha384 digest against the release's
published SRI hash (`openssl dgst -sha384 -binary FILE | openssl base64
-A`), refresh the `.map` files, and update this README.
