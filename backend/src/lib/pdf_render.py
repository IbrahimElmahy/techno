from __future__ import annotations

import re
import sys

_FONT_FACE = re.compile(r"@font-face\s*\{[^}]*\}", re.I)
_CAIRO = re.compile(r"""(['"]Cairo['"])(?!\s*,\s*['"]Cairo Latin)""")
_SCRIPT = re.compile(r"<script\b[^>]*>.*?</script>", re.I | re.S)
_EXTRA = "<style>.c-doc .t, .c-doc .n, .c-brand b, .c-brand span { white-space: nowrap; }</style>"


def render(html: str) -> bytes:
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher

    html = _SCRIPT.sub("", _FONT_FACE.sub("", html))
    html = _CAIRO.sub(r"\1, 'Cairo Latin'", html)
    html = html.replace("</head>", _EXTRA + "</head>", 1) if "</head>" in html else _EXTRA + html
    fetcher = URLFetcher(allowed_protocols={"data"})
    return HTML(string=html, url_fetcher=fetcher).write_pdf(presentational_hints=True)


if __name__ == "__main__":
    sys.stdout.buffer.write(render(sys.stdin.buffer.read().decode("utf-8")))
