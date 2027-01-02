"""Creates the page for reviewing translations: every text, pictures of the places that show it,
and a field per language. One file, ready to send (docs/TRANSLATING.md):

    uv run --group browser python scripts/translation_page

The pictures come from the tests that open the translated pages, so they show no real people.
They stay in ``.translation-page/`` for ``--same-pictures``, which only reads the translations
again.
"""

import argparse
import base64
import gettext
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
WORK = ROOT / ".translation-page"
PAGE = "translations.html"


def test_files():
    """The tests that name a translated view or its address."""
    from django.conf import settings
    from django.urls import get_resolver

    from core.i18n import pages

    wanted = set()
    for view in pages.VIEWS:
        *spaces, name = view.split(":")
        resolver = get_resolver()
        for space in spaces:
            resolver = resolver.namespace_dict[space][1]
        wanted.add(rf"\b{re.escape(name)}\b" if "_" in name else re.escape(view))
        for address, _ in (one for way in resolver.reverse_dict.getlist(name) for one in way[0]):
            fixed = re.findall(r"[\w-]+/", re.sub(r"%\(\w+\)s/?", " ", address))
            if fixed:
                wanted.add(re.escape("/" + "".join(fixed)))
    names = re.compile("|".join(sorted(wanted)))
    for file in sorted(Path(settings.BASE_DIR).glob("**/tests/**/test_*.py")):
        path = file.relative_to(settings.BASE_DIR)
        if path.parts[0].startswith(".") or "browser" in path.parts:
            continue
        if names.search(file.read_text(encoding="utf-8")):
            yield path.as_posix()


def save_pages(workers):
    pages = WORK / "pages"
    shutil.rmtree(pages, ignore_errors=True)
    pages.mkdir(parents=True)
    files = list(test_files())
    print(f"Running {len(files)} test files that open the translated pages.", flush=True)
    command = [sys.executable, "-m", "pytest", "-p", "marking", "-p", "no:cacheprovider", "-q"]
    command += ["--tb=no", "-n", str(workers)]
    environment = {
        **os.environ,
        "TRANSLATION_PAGES": str(pages),
        "PYTHONPATH": os.pathsep.join([str(HERE), str(ROOT)]),
    }
    failed = subprocess.run([*command, *files], cwd=ROOT, env=environment, check=False).returncode
    if not any(pages.iterdir()):
        sys.exit("The tests saved no pages, see above.")
    if failed:
        print(
            "Warning: tests failed (see above), so pages they open may be missing. A few tests "
            "fail only here: they compare a text that carries the invisible mark for the pictures.",
            flush=True,
        )
    return pages


def picture_index(pages):
    """Takes the pictures and writes them to ``.translation-page/pictures``, with the list."""
    import pictures
    from marking import text_keys

    keys = text_keys()
    folder = WORK / "pictures"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir()
    index = []
    taken, hidden = pictures.take(pages, keys)
    for number, picture in enumerate(taken):
        file = f"{number:03}.webp"
        (folder / file).write_bytes(picture["image"])
        boxes = [[keys[text], places] for text, places in picture["boxes"].items()]
        index.append(
            {"file": file} | {key: picture[key] for key in ("name", "w", "h")} | {"texts": boxes}
        )
    found = {"pictures": index, "hidden": [[keys[text], name] for text, name in hidden.items()]}
    (folder / "index.json").write_text(json.dumps(found, ensure_ascii=False, indent=1), "utf-8")


def numbers_per_form(catalog):
    """Which counts use each plural form of a language, as examples: ``["1", "0, 2, 3, …"]``."""
    from core.i18n import catalogs

    form = gettext.c2py(re.search(r"\bplural\s*=\s*([^;]+)", catalog.metadata["Plural-Forms"])[1])
    counts = [
        [n for n in range(200) if form(n) == which]
        for which in range(catalogs.plural_count(catalog))
    ]
    return [", ".join(map(str, uses[:4])) + (", …" if len(uses) > 4 else "") for uses in counts]


def rows():
    """What the page shows: ``(languages, pictures, texts)``."""
    from django.conf import settings

    from core.i18n import catalogs

    names = dict(settings.LANGUAGES)
    files = {
        (language, domain): catalogs.load(catalogs.folder(language) / f"{domain}.po")
        for language in catalogs.languages()
        for domain in catalogs.DOMAINS
    }
    languages = {
        language: {
            "name": names[language],
            "forms": numbers_per_form(files[language, "django"]),
        }
        for language in catalogs.languages()
    }
    known = {
        at: {(entry.msgctxt, entry.msgid): entry for entry in file if not entry.obsolete}
        for at, file in files.items()
    }
    folder = WORK / "pictures"
    index = json.loads((folder / "index.json").read_text("utf-8"))
    hidden = {tuple(key): name for key, name in index["hidden"]}
    pictures, places = [], {}
    for number, picture in enumerate(index["pictures"]):
        image = base64.b64encode((folder / picture["file"]).read_bytes()).decode()
        pictures.append(
            {key: picture[key] for key in ("name", "w", "h")}
            | {"src": f"data:image/webp;base64,{image}"}
        )
        for key, boxes in picture["texts"]:
            places.setdefault(tuple(key), []).append([number, boxes])
    texts = {}
    for domain, messages in catalogs.source_messages().items():
        for key, source in messages.items():
            english = catalogs.english_of(source)
            entries = {language: known[language, domain].get(key) for language in languages}
            if any(e is None or catalogs.english_of(e) != english for e in entries.values()):
                sys.exit(
                    "The catalogs lack texts of the code, and their translations could not be "
                    "saved. Run `manage.py translations update` first."
                )
            text = {
                "domains": [domain],
                "context": source.msgctxt,
                "english": english,
                "note": source.comment,
                "at": [where for where, _ in source.occurrences],
                "places": places.get((domain, *key), []),
                "hidden": hidden.get((domain, *key)),
                "translations": {
                    language: _translation(entry) for language, entry in entries.items()
                },
            }
            # A text that pages and scripts share is one text to review.
            twin = texts.get((key, *english))
            if twin and twin["translations"] == text["translations"]:
                for part in ("domains", "at", "places"):
                    twin[part] += text[part]
                twin["note"] = twin["note"] or text["note"]
                twin["hidden"] = twin["hidden"] or text["hidden"]
            else:
                texts[(key, *english) if twin is None else (domain, key)] = text
    return languages, pictures, _grouped(sorted(texts.values(), key=_order))


def _grouped(texts):
    """Texts with the same English next to each other, where the first of them stands. The case
    and a mark at the end make no difference: "Delete", "delete" and "Delete…"."""
    groups = {}
    for text in texts:
        same = [re.sub(r"[\s.…:!?]+$", "", one).lower() for one in text["english"]]
        groups.setdefault(tuple(same), []).append(text)
    return [
        text | {"group": number} for number, group in enumerate(groups.values()) for text in group
    ]


def _order(text):
    """Page by page, from top to bottom; then what only screen readers or the mouse pointer get,
    then the texts without a picture by file."""
    if not text["places"]:
        return 2, 0, 0, text["at"][0]
    unseen = all(box[4] for _, boxes in text["places"] for box in boxes)
    picture, boxes = text["places"][0]
    return int(unseen), picture, boxes[0][1], text["at"][0]


def _translation(entry):
    from core.i18n import catalogs

    found = {"forms": catalogs.forms_of(entry), "state": catalogs.review_state(entry)}
    return found | ({"before": entry.previous_msgid or ""} if entry.fuzzy else {})


def main():
    options = argparse.ArgumentParser(description="Create the page for reviewing translations.")
    options.add_argument("--output", type=Path, default=ROOT / PAGE)
    options.add_argument("--workers", type=int, default=4, help="test processes (default 4)")
    options.add_argument(
        "--same-pictures", action="store_true", help="keep the pictures of the last run"
    )
    chosen = options.parse_args()

    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "rcj_scoreboard.settings")
    os.environ.setdefault("DEBUG", "1")
    import django

    django.setup()
    from core.i18n import catalogs

    if not catalogs.languages():
        sys.exit("English is the only language: add one first (docs/TRANSLATING.md).")
    if not chosen.same_pictures:
        picture_index(save_pages(chosen.workers))
    elif not (WORK / "pictures/index.json").exists():
        sys.exit("There are no pictures yet: run it without --same-pictures.")

    languages, pictures, texts = rows()
    data = {
        "languages": languages,
        "pictures": pictures,
        "texts": texts,
        "placeholder": catalogs._PLACEHOLDER.pattern,
        "tag": catalogs._TAG.pattern,
    }
    # "<" would end the script element inside a text such as "</b>".
    packed = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    page = (HERE / "page.html").read_text("utf-8").replace("/*DATA*/null", packed)
    chosen.output.write_text(page, encoding="utf-8")
    without = sum(not text["places"] for text in texts)
    print(
        f"{chosen.output}: {len(texts)} texts, {len(pictures)} pictures, "
        f"{without} texts without a picture, {chosen.output.stat().st_size / 1e6:.1f} MB."
    )


if __name__ == "__main__":
    main()
