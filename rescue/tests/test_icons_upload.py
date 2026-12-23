"""Uploaded icons (D75): what the sanitiser keeps and refuses, and that the schema checks an embedded
icon again so a hand-written map file cannot smuggle script. Pure: no database."""

import base64
import struct
import zlib

import pytest

from rescue.elements import icons
from rescue.elements.icons_upload import (
    MAX_BYTES,
    IconError,
    from_upload,
    sanitize_svg,
    validate_icon,
)
from rescue.elements.schema import ElementTypeError, validate_type

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">{}</svg>'
DOT = '<circle cx="5" cy="5" r="4" fill="#ff0000"/>'


def svg(body=DOT, head=""):
    return head + SVG.format(body)


def png(width=16, height=16, extra=b""):
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    chunk = b"IHDR" + ihdr
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + chunk
        + struct.pack(">I", zlib.crc32(chunk))
        + extra
    )


def test_a_plain_drawing_is_rebuilt_canonically_and_sanitises_to_itself():
    clean = sanitize_svg(svg('<g transform="translate(1 1)">' + DOT + "</g>"))
    assert clean == (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10" width="100%" height="100%">'
        '<g transform="translate(1 1)"><circle cx="5" cy="5" fill="#ff0000" r="4"/></g></svg>'
    )
    assert sanitize_svg(clean) == clean
    assert all(sanitize_svg(v) == v for v in icons.ICONS.values())


@pytest.mark.sweep
def test_a_rect_keeps_its_size_so_the_square_icon_draws_something():
    clean = sanitize_svg(svg('<rect x="1" y="1" width="8" height="6"/>'))
    assert 'height="6"' in clean and 'width="8"' in clean
    assert 'width="16"' in icons.ICONS["square"] and 'height="16"' in icons.ICONS["square"]


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("body", "gone"),
    [
        ("<script>alert(1)</script>" + DOT, "script"),
        ('<circle cx="5" cy="5" r="4" onload="alert(1)" onclick="x()"/>', "onload"),
        ('<a href="https://evil.example"><circle r="3"/></a>' + DOT, "evil"),
        (
            '<use href="#a"/><use xlink:href="http://x" xmlns:xlink="http://www.w3.org/1999/xlink"/>'
            + DOT,
            "use",
        ),
        ("<foreignObject><div>hi</div></foreignObject>" + DOT, "foreignObject"),
        ('<image href="http://evil.example/x.png"/>' + DOT, "image"),
        ("<style>circle{fill:url(http://evil.example)}</style>" + DOT, "style"),
        ('<circle r="3" fill="url(#g)" style="fill:red" class="x" id="y"/>', "url"),
        ('<path d="M0 0 L5 5" fill="javascript:alert(1)"/>', "javascript"),
    ],
)
def test_script_events_links_styles_and_references_are_dropped(body, gone):
    clean = sanitize_svg(svg(body)).replace("http://www.w3.org/2000/svg", "")
    assert (
        gone not in clean
        and "http" not in clean
        and "style" not in clean
        and "onclick" not in clean
    )
    assert "circle" in clean or "path" in clean


@pytest.mark.parametrize(
    "text",
    [
        '<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "http://x/y.dtd">' + SVG.format(DOT),
        '<!DOCTYPE svg [<!ENTITY a "aaaa">]>' + SVG.format("<title>&a;</title>" + DOT),
        "<svg",  # not well formed
        "<html><body/></html>",
        svg("<script>alert(1)</script>"),  # nothing left to draw
        svg(""),
        "x" * (MAX_BYTES + 1),
    ],
)
def test_a_doctype_an_entity_a_broken_or_empty_document_is_refused(text):
    with pytest.raises(IconError):
        sanitize_svg(text)


def test_an_upload_is_told_apart_by_its_content_not_its_name_or_type():
    assert from_upload(svg().encode())["kind"] == "svg"
    assert from_upload(png())["kind"] == "png"
    for data in (b"GIF89a....", b"\xff\xd8\xff\xe0jpeg", b"plain text", b"\x00\x01\x02"):
        with pytest.raises(IconError, match="SVG or a PNG"):
            from_upload(data)


@pytest.mark.parametrize(
    ("data", "said"),
    [
        (png(257, 16), "256"),
        (png(16, 0), "256"),
        (png()[:-3], "not a PNG"),
        (png(extra=b"0" * MAX_BYTES), "larger"),
        (png()[:29] + b"\0\0\0\0", "damaged"),  # a wrong header checksum
    ],
)
def test_a_png_is_checked_by_its_header_and_size(data, said):
    with pytest.raises(IconError, match=said):
        from_upload(data)


def test_the_schema_checks_an_embedded_icon_again_so_a_file_cannot_smuggle_script():
    base = {"id": "gate", "name": "Gate", "placement": "icon"}
    dirty = svg("<script>alert(1)</script>" + DOT)
    got = validate_type({**base, "icon": {"kind": "svg", "value": dirty}})["icon"]
    assert "script" not in got["value"] and "circle" in got["value"]
    uri = "data:image/png;base64," + base64.b64encode(png()).decode()
    assert validate_type({**base, "icon": {"kind": "png", "value": uri}})["icon"]["value"] == uri
    for bad in (
        {"kind": "svg", "value": '<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>'},
        {"kind": "png", "value": "data:image/png;base64,AAAA"},
        {"kind": "png", "value": "https://evil.example/x.png"},
        {"kind": "gif", "value": "x"},
    ):
        with pytest.raises(ElementTypeError):
            validate_type({**base, "icon": bad})


def test_a_text_icon_passes_through_unchanged():
    assert validate_icon({"kind": "text", "value": "Ω"}) == {"kind": "text", "value": "Ω"}
