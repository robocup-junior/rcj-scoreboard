"""The settings part of the graph check: a stored setting of the wrong kind or out of range.

``check`` calls ``check_setting_types`` and ``check_settings`` with its ``problem`` callback.
"""

import math

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, pgettext_lazy

from core.rule_graph import model
from core.rule_graph.catalogue import COMPARE_OPS, FIELD_KINDS, NODE_TYPES
from core.rule_graph.units import INT_MAX, MAX_DECIMALS, MAX_ROWS, parse_decimal, whole


def _is_number(value) -> bool:
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, float) and math.isfinite(value))


_BOUND_LABELS = {
    "min": gettext_lazy("Lowest"),
    "max": gettext_lazy("Highest"),
    "limit": gettext_lazy("Time limit"),
}


def _too_big(key, value) -> bool:
    """A stored bound the engine cannot hold: the columns stop at ``INT_MAX``."""
    return key in _BOUND_LABELS and _is_number(value) and abs(value) > INT_MAX


def _range_sentence(key) -> str:
    return _("“%(setting)s” must be between -%(limit)s and %(limit)s.") % {
        "setting": _BOUND_LABELS[key],
        "limit": INT_MAX,
    }


def node_name(n: dict) -> str:
    spec = NODE_TYPES.get(n.get("type")) if isinstance(n.get("type"), str) else None
    return str(n.get("label") or (spec.label if spec else n.get("type")))


_TEXT, _NUM, _NUM_OR_NONE = "text", "number", "number or none"  # not translated
_DEC = "decimal"
_KIND_WORDS = {
    _TEXT: pgettext_lazy("rule graph", "text"),
    _NUM: pgettext_lazy("rule graph", "number"),
    _NUM_OR_NONE: gettext_lazy("number or none"),
    _DEC: gettext_lazy("a number (written as text)"),
    "list": pgettext_lazy("rule graph", "list"),
}
# Per node type: the settings a pop-up writes and the kind each must have when it is stored (a
# missing one is fine: the engine has a default). A tuple lists the only values an option takes.
_SETTING_TYPES: dict[str, dict] = {
    "count": {"min": _NUM_OR_NONE, "max": _NUM_OR_NONE},
    "capped": {"max": _NUM},
    "time": {"limit": _NUM_OR_NONE},
    "list": {"fields": "list"},
    "compare": {"op": COMPARE_OPS},
    "lookup": {"values": "list"},
    "trim": {"drop": _NUM, "from": _NUM},
    "normalize": {"mode": ("none", "max", "best"), "maximum": _DEC, "to": _DEC},
    "places": {"top": _TEXT, "base": _DEC},
    "weighted": {"mode": ("percent", "points"), "entries": "list"},
    "assessed": {"part": _TEXT, "questions": "list"},
    "competition": {"part": _TEXT},
    "round": {"decimals": _NUM, "mode": ("up", "even")},
    "hand": {"key": _TEXT, "max": _DEC},
    "allstages": {"combine": ("average", "sum")},
}


def _fits(value, kind) -> bool:
    if isinstance(kind, tuple):
        return isinstance(value, str) and value in kind
    if kind == _NUM:
        return _is_number(value)
    if kind == _TEXT:
        return isinstance(value, str)
    if kind == _DEC:
        return isinstance(value, int | str) and not isinstance(value, bool)
    if kind == _NUM_OR_NONE:
        return value is None or _is_number(value)
    return isinstance(value, list)  # "list"


def check_setting_types(known, problem):
    """A setting of the wrong kind (a forged save: an option that is a list, text for a number)."""
    for node_id, n in known.items():
        if model.non_finite(n):
            problem(
                "error",
                "setting-type",
                _("“%(name)s” holds a number that is not finite.") % {"name": node_name(n)},
                [node_id],
            )
        for key, kind in _SETTING_TYPES.get(n["type"], {}).items():
            if key in n["settings"] and not _fits(n["settings"][key], kind):
                problem(
                    "error",
                    "setting-type",
                    (
                        _(
                            "“%(name)s”: the setting “%(setting)s” is not a valid value"
                            " (it must be one of %(kind)s)."
                        )
                        if isinstance(kind, tuple)
                        else _(
                            "“%(name)s”: the setting “%(setting)s” is not a valid value"
                            " (it must be %(kind)s)."
                        )
                    )
                    % {
                        "name": node_name(n),
                        "setting": key,
                        "kind": ", ".join(kind) if isinstance(kind, tuple) else _KIND_WORDS[kind],
                    },
                    [node_id],
                    [],
                    key,
                )
            elif _too_big(key, n["settings"].get(key)):
                _setting_problem(problem, n, key, _range_sentence(key))


def _setting_problem(problem, n, key, message, code="setting-type"):
    text = _("“%(name)s”: %(problem)s") % {"name": node_name(n), "problem": message}
    problem("error", code, text, [n["id"]], [], key)


def check_settings(known, problem):
    for node_id, n in known.items():
        s, kind = n["settings"], n["type"]
        if kind == "number":
            value = s.get("value")
            if value is None or (isinstance(value, str) and not value.strip()):
                problem(
                    "error",
                    "number-value",
                    _("“%(name)s” needs a number.") % {"name": node_name(n)},
                    [node_id],
                    [],
                    "value",
                )
            elif not isinstance(value, int | str) or isinstance(value, bool):
                _setting_problem(
                    problem, n, "value", _("the setting “value” must be a number written as text.")
                )
            else:
                try:
                    parse_decimal(value)
                except ValueError as error:
                    _setting_problem(problem, n, "value", error, "number-value")
        elif kind == "lookup":
            values = s.get("values")
            if isinstance(values, list):
                if len(values) > MAX_ROWS:
                    _setting_problem(
                        problem,
                        n,
                        "values",
                        _("at most %(count)s numbers to look up.") % {"count": MAX_ROWS},
                    )
                elif not values:
                    problem(
                        "error",
                        "lookup-empty",
                        _("“%(name)s” needs at least one number to look up.")
                        % {"name": node_name(n)},
                        [node_id],
                        [],
                        "values",
                    )
                for item in values[:MAX_ROWS]:
                    try:
                        parse_decimal(item)
                    except ValueError:
                        _setting_problem(
                            problem,
                            n,
                            "values",
                            _("“%(value)s” in the list of numbers is not a number.")
                            % {"value": item},
                        )
        elif kind == "list":
            for code, message in _field_problems(s.get("fields")):
                _setting_problem(problem, n, "fields", message, code)
        elif kind in _SCORING_SETTINGS:
            _SCORING_SETTINGS[kind](n, s, problem)
        elif kind == "capped" and not (_is_number(s.get("max")) and s["max"] >= 1):
            problem(
                "error",
                "capped-max",
                _("“%(name)s” needs a highest value of at least 1.") % {"name": node_name(n)},
                [node_id],
                [],
                "max",
            )


def _decimal_problem(problem, n, key):
    """A setting that must be a number of at most 6 decimals (the engine reads a bad one as 0)."""
    try:
        parse_decimal(n["settings"].get(key))
    except ValueError as error:
        text = _("“%(name)s”: %(setting)s: %(problem)s") % {
            "name": node_name(n),
            "setting": key,
            "problem": error,
        }
        problem("error", "number-value", text, [n["id"]], [], key)


def _check_trim(n, s, problem):
    for key in ("drop", "from"):
        if key in s and _is_number(s[key]) and not 1 <= s[key] <= INT_MAX:
            text = _("“%(setting)s” must be a whole number of at least 1.") % {"setting": key}
            _setting_problem(problem, n, key, text)


def _check_normalize(n, s, problem):
    for key in ("maximum", "to"):
        if key in s and _fits(s[key], _DEC):
            _decimal_problem(problem, n, key)


def _check_places(n, s, problem):
    if _fits(s.get("base"), _DEC) and "base" in s:
        _decimal_problem(problem, n, "base")
    top = s.get("top")
    if isinstance(top, str):
        items = [t.strip() for t in top.split(",") if t.strip()]
        if len(items) > MAX_ROWS:
            text = _("at most %(count)s places.") % {"count": MAX_ROWS}
            _setting_problem(problem, n, "top", text)
        for item in items[:MAX_ROWS]:
            try:
                parse_decimal(item)
            except ValueError:
                text = _("“%(value)s” is not a number of points.") % {"value": item}
                _setting_problem(problem, n, "top", text, "number-value")


#: Per rows setting: too many rows, a row without a key, two rows with one key, a bad number.
_ROW_FAULTS = {
    "entries": (
        gettext_lazy("at most %(count)s entries."),
        gettext_lazy("entry %(number)s has no key."),
        gettext_lazy("two entries share the key “%(key)s”."),
        gettext_lazy("the weight of entry %(number)s is not a number."),
    ),
    "questions": (
        gettext_lazy("at most %(count)s questions."),
        gettext_lazy("question %(number)s has no key."),
        gettext_lazy("two questions share the key “%(key)s”."),
        gettext_lazy("the top of question %(number)s is not a number."),
    ),
}


def _check_keyed_rows(n, s, problem, setting, number_key):
    """Rows with a port-safe, unique key and a number (``entries``: weight; ``questions``: top)."""
    rows = s.get(setting)
    if not isinstance(rows, list):
        return
    too_many, no_key, same_key, no_number = _ROW_FAULTS[setting]
    if len(rows) > MAX_ROWS:
        return _setting_problem(problem, n, setting, too_many % {"count": MAX_ROWS})
    keys = set()
    for i, e in enumerate(rows, 1):
        key = e.get("key") if isinstance(e, dict) else None
        if not isinstance(key, str) or not key:
            _setting_problem(problem, n, setting, no_key % {"number": i})
        elif _bad_key(key):
            _setting_problem(problem, n, setting, _key_chars(key), "key-chars")
        elif key in keys:
            _setting_problem(problem, n, setting, same_key % {"key": key})
        else:
            keys.add(key)
        try:
            parse_decimal(e.get(number_key) if isinstance(e, dict) else None)
        except ValueError:
            _setting_problem(problem, n, setting, no_number % {"number": i}, "number-value")


def _check_weighted(n, s, problem):
    _check_keyed_rows(n, s, problem, "entries", "weight")


def _check_assessed(n, s, problem):
    _check_keyed_rows(n, s, problem, "questions", "top")


def _check_round(n, s, problem):
    decimals = s.get("decimals")
    if _is_number(decimals) and whole(decimals) not in range(MAX_DECIMALS + 1):
        text = _("“decimals” must be from 0 to %(limit)s.") % {"limit": MAX_DECIMALS}
        _setting_problem(problem, n, "decimals", text)


#: What a typed-in score may hold at most: the column that stores them takes 9999.99.
HAND_MAXIMUM = 1000


def _check_hand(n, s, problem):
    if _fits(s.get("max"), _DEC) and "max" in s:
        _decimal_problem(problem, n, "max")
        try:
            value = parse_decimal(s["max"])
        except ValueError:
            return
        if not 0 < value <= HAND_MAXIMUM:
            text = _("“max” must be above 0 and at most %(limit)s.") % {"limit": HAND_MAXIMUM}
            _setting_problem(problem, n, "max", text)


_SCORING_SETTINGS = {
    "trim": _check_trim,
    "normalize": _check_normalize,
    "places": _check_places,
    "weighted": _check_weighted,
    "assessed": _check_assessed,
    "round": _check_round,
    "hand": _check_hand,
}


def _key_chars(key) -> str:
    return _("the key “%(key)s” cannot contain “/” or “.”.") % {"key": key}


def _bad_key(key) -> bool:
    """A key that cannot be part of a port id (``<field>.<option>``) or of the Connect to... choice."""
    return "/" in key or "." in key


def _field_problems(fields) -> list[tuple[str, str]]:
    """``(code, sentence)`` for each fault in a List node's fields."""
    if not isinstance(fields, list):
        return []  # reported by the setting type
    if len(fields) > MAX_ROWS:
        text = _("a List can have at most %(count)s fields.") % {"count": MAX_ROWS}
        return [("too-many-fields", text)]
    found, keys = [], set()
    for i, f in enumerate(fields, 1):
        if not isinstance(f, dict):
            found.append(("setting-type", _("field %(number)s is not a field.") % {"number": i}))
            continue
        key = f.get("key")
        if not isinstance(key, str) or not key:
            found.append(("setting-type", _("field %(number)s has no key.") % {"number": i}))
        elif _bad_key(key):
            found.append(("key-chars", _key_chars(key)))
        elif key in keys:
            found.append(("setting-type", _("two fields share the key “%(key)s”.") % {"key": key}))
        else:
            keys.add(key)
        for bound in ("min", "max"):
            if bound in f and f[bound] is not None and whole(f[bound]) is None:
                found.append(
                    (
                        "setting-type",
                        _("field “%(key)s”: “%(setting)s” must be a whole number.")
                        % {"key": key, "setting": _BOUND_LABELS[bound]},
                    )
                )
            elif _too_big(bound, f.get(bound)):
                text = _("field “%(key)s”: %(problem)s") % {
                    "key": key,
                    "problem": _range_sentence(bound),
                }
                found.append(("setting-type", text))
        if f.get("kind") not in FIELD_KINDS:
            text = _("field “%(key)s” has no valid kind (one of %(kinds)s).") % {
                "key": key,
                "kinds": ", ".join(FIELD_KINDS),
            }
            found.append(("setting-type", text))
        elif f["kind"] == "choice":
            options = f.get("options")
            option_keys = (
                [o.get("key") for o in options if isinstance(o, dict)]
                if isinstance(options, list)
                else None
            )
            if not option_keys or not all(isinstance(k, str) and k for k in option_keys):
                text = _("choice field “%(key)s” needs options that each have a key.")
                found.append(("setting-type", text % {"key": key}))
            elif any(_bad_key(k) for k in option_keys):
                text = _("an option key of “%(key)s” cannot contain “/” or “.”.")
                found.append(("key-chars", text % {"key": key}))
            elif len(set(option_keys)) != len(option_keys):
                text = _("choice field “%(key)s” has two options with the same key.")
                found.append(("setting-type", text % {"key": key}))
    return found
