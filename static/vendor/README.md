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

## noble-curves 1.9.7 and noble-hashes 1.8.0 (MIT)

The ristretto255 group and SHA-512 for the ballot signature of regional elections
(`static/js/regional_ballot.js`). Unlike the files above this one is built here: the packages
ship as ES modules, so `noble/entry.js` names the three things the page needs and esbuild
bundles them into one script that sets the global `nobleRistretto`.

- `noble/noble-ristretto.min.js`
  built from <https://www.npmjs.com/package/@noble/curves/v/1.9.7> and
  <https://www.npmjs.com/package/@noble/hashes/v/1.8.0> with esbuild 0.28.2
  `sha384-PFrai3oeQaHtU9hO/z7iVikADOQSiT6jEGBSBnxyJxh6HxfEICL1KdsM/KqNZbjo`
- `noble/entry.js` (the bundle's entry point)
- `noble/LICENSE-curves`, `noble/LICENSE-hashes`

To rebuild, in an empty folder holding a copy of `entry.js`:

```sh
npm install @noble/curves@1.9.7 @noble/hashes@1.8.0 esbuild@0.28.2
npx esbuild entry.js --bundle --minify --format=iife --global-name=nobleRistretto \
  --target=es2020 --legal-comments=inline --outfile=noble-ristretto.min.js
```

After a rebuild, check that the browser's signatures and the server's still agree, both ways:

```sh
node scripts/regional_ballot_vectors.mjs make > regional/tests/fixtures/ballot_vectors.json
uv run pytest regional/tests/test_lsag.py
uv run python scripts/regional_ballot_sign.py | node scripts/regional_ballot_vectors.mjs check
```

## Upgrading

Download the new pinned version from jsDelivr (same paths as above with
the new version number), verify the sha384 digest against the release's
published SRI hash (`openssl dgst -sha384 -binary FILE | openssl base64
-A`), refresh the `.map` files, and update this README.
