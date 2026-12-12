"""What differs between two rule graphs, as short sentences for the editor's "Not saved yet" note.

Moving a node (``pos``) or folding its ports (``open``) is not a change. Both graphs have been through the editor's shape check,
so nodes and links are dicts with string ids.
"""


def _name(node: dict | None) -> str:
    label = (node or {}).get("label") or (node or {}).get("type") or "a node"
    return f"“{str(label)[:60]}”"


def _content(item: dict) -> dict:
    return {k: v for k, v in item.items() if k not in ("pos", "open")}


def _ends(link: dict, nodes: dict) -> str:
    return f"{_name(nodes.get(link['from']['node']))} to {_name(nodes.get(link['to']['node']))}"


def _only_value(item: dict):
    """A Number node without its name, position and value: what a value edit leaves alone."""
    settings = item.get("settings")
    rest = (
        {k: v for k, v in settings.items() if k != "value"} if isinstance(settings, dict) else None
    )
    return {**_content(item), "label": 0, "settings": rest}


def _settings_sentence(was: dict, now: dict) -> str:
    if now.get("type") == "number" and _only_value(was) == _only_value(now):
        old, new = (str((n.get("settings") or {}).get("value"))[:20] for n in (was, now))
        return f"Changed value of {_name(now)} from {old} to {new}."
    return f"Changed the settings of {_name(now)}."


def sentences(old: dict, new: dict) -> list[str]:
    """Added, removed, renamed and changed nodes, then added, removed and changed links."""
    before = {n["id"]: n for n in old["nodes"]}
    after = {n["id"]: n for n in new["nodes"]}
    out = [f"Added {_name(n)}." for i, n in after.items() if i not in before]
    out += [f"Removed {_name(n)}." for i, n in before.items() if i not in after]
    for node_id, n in after.items():
        was = before.get(node_id)
        if was is None or _content(was) == _content(n):
            continue
        if was.get("label") != n.get("label"):
            out.append(f"Renamed {_name(was)} to {_name(n)}.")
        if _content({**was, "label": ""}) != _content({**n, "label": ""}):
            out.append(_settings_sentence(was, n))
    links_before = {link["id"]: link for link in old["links"]}
    links_after = {link["id"]: link for link in new["links"]}
    out += [
        f"Connected {_ends(link, after)}."
        for i, link in links_after.items()
        if i not in links_before
    ]
    out += [
        f"Disconnected {_ends(link, before)}."
        for i, link in links_before.items()
        if i not in links_after
    ]
    out += [
        f"Changed the link from {_ends(link, after)}."
        for i, link in links_after.items()
        if i in links_before and links_before[i] != link
    ]
    return out
