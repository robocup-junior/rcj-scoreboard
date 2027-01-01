"""Uploaded and embedded icons of an element type (spec D75): SVG and PNG, checked by content.

An icon is drawn on the map and listed on pages, so nothing from a file may run or load anything:

- a **PNG** is a data URI of at most :data:`MAX_BYTES` and :data:`PNG_MAX_SIDE` pixels a side, read
  from the file header (signature and a checksummed IHDR), never from a name or a content type;
- an **SVG** is rebuilt from an allow-list: only drawing elements and presentation attributes with
  plain values survive, everything else (script, style, foreignObject, image, use, event handlers,
  links, ``url()`` references, gradients, ids) is dropped. A document with a DOCTYPE or an entity is
  refused. The result is canonical: the same drawing always gives the same string and a canonical
  string sanitises to itself, so the schema can run it again on every read (a hand-written map file
  cannot smuggle script).

Pure stdlib; :func:`from_upload` is what the type form calls, :func:`validate_icon` what the schema
calls. Both raise :class:`IconError` with a plain sentence.
"""

from __future__ import annotations

import base64
import binascii
import io
import re
import struct
import zlib
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from PIL import Image

MAX_BYTES = 64 * 1024
PNG_MAX_SIDE = 256
#: An uploaded PNG is stored at most this large: a map holds a copy of every type, icons included.
PNG_STORED_SIDE = 64
MAX_TEXT = 200
_MAX_ELEMENTS, _MAX_DEPTH = 500, 12
_SVG_NS = "http://www.w3.org/2000/svg"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_PREFIX = "data:image/png;base64,"
_PNG_URI = re.compile(r"^data:image/png;base64,[A-Za-z0-9+/]+={0,2}$")

DRAWN = frozenset({"path", "circle", "ellipse", "rect", "line", "polyline", "polygon"})
ELEMENTS = DRAWN | {"svg", "g", "defs", "title"}

_NUM = r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_LENGTH = re.compile(rf"^{_NUM}(?:px|%)?$")
_NUMBERS = re.compile(rf"^{_NUM}(?:[\s,]+{_NUM})*$")
_PAINT = re.compile(
    r"^(?:none|currentColor|inherit|transparent|#[0-9a-fA-F]{3,8}|[a-zA-Z]{3,20}"
    r"|(?:rgb|hsl)a?\([0-9.,%\s/]+\))$"
)
_TRANSFORM = re.compile(
    rf"^(?:\s*(?:translate|scale|rotate|skewX|skewY|matrix)\s*\(\s*(?:{_NUM}(?:[\s,]+{_NUM})*)?\s*\)\s*,?)+$"
)
_PATH = re.compile(rf"^[MmLlHhVvCcSsQqTtAaZz0-9eE.,\s+-]{{1,{MAX_BYTES}}}$")
_ENUMS = {
    "fill-rule": {"nonzero", "evenodd"},
    "clip-rule": {"nonzero", "evenodd"},
    "stroke-linecap": {"butt", "round", "square"},
    "stroke-linejoin": {"miter", "round", "bevel", "miter-clip", "arcs"},
}
_LENGTHS = [
    *("stroke-width", "cx", "cy", "r", "rx", "ry", "x", "y", "x1", "y1", "x2", "y2"),
    *("width", "height", "opacity", "fill-opacity", "stroke-opacity", "stroke-miterlimit"),
]
_CHECKS = {
    **{name: _LENGTH for name in _LENGTHS},
    "fill": _PAINT,
    "stroke": _PAINT,
    "d": _PATH,
    "points": _NUMBERS,
    "stroke-dasharray": _NUMBERS,
    "viewBox": _NUMBERS,
    "transform": _TRANSFORM,
}
#: Attributes the root keeps besides the ones it always gets (xmlns, viewBox, width, height).
_ROOT_ATTRS = ("fill", "stroke", "stroke-width", "opacity", "stroke-linecap", "stroke-linejoin")


class IconError(ValueError):
    """The icon cannot be used; the message is a plain sentence."""


def _local(tag) -> tuple[str, str]:
    ns, _, name = tag[1:].partition("}") if tag.startswith("{") else ("", "", tag)
    return ns, name


def _value(name: str, raw: str) -> str | None:
    """``raw`` when it is a plain value of the attribute ``name``, else None (the attribute goes)."""
    value = raw.strip()
    if name in _ENUMS:
        return value if value in _ENUMS[name] else None
    check = _CHECKS.get(name)
    if check is None or not check.match(value):
        return None
    return " ".join(value.split()) if name in ("d", "points", "viewBox") else value


def _attrs(node) -> dict[str, str]:
    """The attributes of ``node`` that are on the allow-list with a plain value (namespaced ones
    such as ``xlink:href``, events, styles, ids and classes never are; ``viewBox`` is the root's
    alone). A ``rect`` keeps its ``width`` and ``height``."""
    out = {}
    for key, raw in node.attrib.items():
        if key.startswith("{") or key == "viewBox":  # the root's size is written by sanitize_svg
            continue
        value = _value(key, raw)
        if value is not None:
            out[key] = value
    return out


def _view_box(node) -> str:
    view = _value("viewBox", node.attrib.get("viewBox", ""))
    if view and len(view.replace(",", " ").split()) == 4:
        w, h = view.replace(",", " ").split()[2:]
        if float(w) > 0 and float(h) > 0:
            return " ".join(view.replace(",", " ").split())
    sides = [
        (_value(k, node.attrib.get(k, "")) or "").removesuffix("px") for k in ("width", "height")
    ]
    if all(s.replace(".", "", 1).isdigit() and float(s) > 0 for s in sides):
        return f"0 0 {sides[0]} {sides[1]}"
    return "0 0 24 24"


def _write(node, depth, count) -> str:
    name = _local(node.tag)[1]
    if depth > _MAX_DEPTH:
        raise IconError("The drawing is nested too deeply.")
    count[0] += 1
    if count[0] > _MAX_ELEMENTS:
        raise IconError("The drawing has too many parts.")
    if name == "title":
        text = (node.text or "").strip()[:MAX_TEXT]
        return f"<title>{escape(text)}</title>" if text else ""
    attrs = _attrs(node)
    inner = "".join(
        _write(child, depth + 1, count)
        for child in node
        if _local(child.tag)[0] == _SVG_NS and _local(child.tag)[1] in ELEMENTS - {"svg"}
    )
    if name in DRAWN or name == "g" or name == "defs":
        shown = "".join(f' {k}="{escape(v)}"' for k, v in sorted(attrs.items()))
        return f"<{name}{shown}>{inner}</{name}>" if inner else f"<{name}{shown}/>"
    raise IconError("The drawing holds something that cannot be shown.")  # pragma: no cover


def sanitize_svg(text) -> str:
    """The canonical, safe SVG for ``text``, or :class:`IconError`."""
    if not isinstance(text, str):
        raise IconError("The SVG is not text.")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise IconError(f"The SVG is larger than {MAX_BYTES // 1024} KB.")
    if re.search(r"<!(?!--)", text) or re.search(r"<!\s*(DOCTYPE|ENTITY)", text, re.I):
        raise IconError("The SVG may not hold a DOCTYPE or entities.")
    try:
        root = ET.fromstring(text.encode("utf-8"))
    except ET.ParseError, ValueError:
        raise IconError("The file is not a readable SVG.") from None
    if root.tag != f"{{{_SVG_NS}}}svg":
        raise IconError("The file is not an SVG drawing.")
    count = [0]
    body = "".join(
        _write(child, 1, count)
        for child in root
        if _local(child.tag)[0] == _SVG_NS and _local(child.tag)[1] in ELEMENTS - {"svg"}
    )
    if not re.search(r"<(?:path|circle|ellipse|rect|line|polyline|polygon)\b", body):
        raise IconError("The SVG has nothing in it that can be drawn safely.")
    extra = {k: v for k, v in _attrs(root).items() if k in _ROOT_ATTRS}
    rest = "".join(f' {k}="{escape(v)}"' for k, v in sorted(extra.items()))
    head = f'<svg xmlns="{_SVG_NS}" viewBox="{_view_box(root)}" width="100%" height="100%"{rest}>'
    return f"{head}{body}</svg>"


def canonical_png(value) -> str:
    """The data URI ``value`` of a PNG that is small enough, or :class:`IconError`."""
    if not isinstance(value, str) or not _PNG_URI.match(value):
        raise IconError("The PNG must be a base64 data value.")
    if len(value) > (MAX_BYTES * 4) // 3 + len(_PNG_PREFIX) + 4:
        raise IconError(f"The PNG is larger than {MAX_BYTES // 1024} KB.")
    try:
        data = base64.b64decode(value[len(_PNG_PREFIX) :], validate=True)
    except binascii.Error, ValueError:
        raise IconError("The PNG is not readable.") from None
    return png_uri(data)


def png_uri(data: bytes) -> str:
    """The data URI of the PNG ``data`` after reading its header (signature, IHDR with its
    checksum, size limits), or :class:`IconError`."""
    if len(data) > MAX_BYTES:
        raise IconError(f"The PNG is larger than {MAX_BYTES // 1024} KB.")
    if len(data) < 33 or data[:8] != _PNG_SIGNATURE or data[12:16] != b"IHDR":
        raise IconError("The file is not a PNG.")
    (length,) = struct.unpack(">I", data[8:12])
    (crc,) = struct.unpack(">I", data[29:33])
    if length != 13 or zlib.crc32(data[12:29]) != crc:
        raise IconError("The PNG header is damaged.")
    width, height = struct.unpack(">II", data[16:24])
    if not (0 < width <= PNG_MAX_SIDE and 0 < height <= PNG_MAX_SIDE):
        raise IconError(f"The PNG may be at most {PNG_MAX_SIDE} x {PNG_MAX_SIDE} pixels.")
    return _PNG_PREFIX + base64.b64encode(data).decode("ascii")


def _shrink(data: bytes) -> bytes:
    """``data`` (a PNG whose header was checked) at :data:`PNG_STORED_SIDE` pixels in 256 colours."""
    try:
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            small = image.convert("RGBA")
        small.thumbnail((PNG_STORED_SIDE, PNG_STORED_SIDE))
        out = io.BytesIO()
        small.quantize(256, method=Image.Quantize.FASTOCTREE).save(out, "PNG", optimize=True)
    except OSError, SyntaxError, ValueError:
        raise IconError("The PNG is not readable.") from None
    return out.getvalue() if out.tell() < len(data) else data


def from_upload(data: bytes) -> dict:
    """The icon of an uploaded file, found from its content (the name and the declared type are
    not trusted): ``{"kind": "png" | "svg", "value": ...}`` or :class:`IconError`."""
    if data[:8] == _PNG_SIGNATURE:
        png_uri(data)  # size and header, before anything decodes it
        if max(struct.unpack(">II", data[16:24])) > PNG_STORED_SIDE:
            data = _shrink(data)
        return {"kind": "png", "value": png_uri(data)}
    if len(data) > MAX_BYTES:
        raise IconError(f"The file is larger than {MAX_BYTES // 1024} KB.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise IconError("Upload an SVG or a PNG file.") from None
    if "<svg" not in text:
        raise IconError("Upload an SVG or a PNG file.")
    return {"kind": "svg", "value": sanitize_svg(text)}


def validate_icon(icon: dict) -> dict:
    """``icon`` (``{"kind": "svg" | "png" | "text", "value"}``) as it is stored, or
    :class:`IconError`. An svg and a png are checked again, whatever their source."""
    kind, value = icon["kind"], icon["value"]
    if kind == "svg":
        return {"kind": "svg", "value": sanitize_svg(value)}
    if kind == "png":
        return {"kind": "png", "value": canonical_png(value)}
    return {"kind": "text", "value": value}
