"""Helpers shared between tests, moved out of ``test_sidebar``."""


def sidebar_html(client, url):
    html = client.get(url).content.decode()
    start = html.index('<aside class="sidebar"')
    return html[start : html.index("</aside>", start)]
