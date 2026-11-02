"""Build docs/architecture/Momtahan-SDD.pdf from docs/architecture/SDD.md and its diagrams.

    uv run --with markdown --with playwright python scripts/build_sdd_pdf.py

(First time only: `uv run --with playwright playwright install chromium`.) Run it after any
change to SDD.md or a diagram PNG, and commit the PDF with them. The document's text is A4
portrait; every diagram gets its own A4 landscape page so it stays readable when zoomed.
Fonts are the project's own (run `npm run build` first); without them a system font is used.
"""

import base64
import re
from datetime import date
from pathlib import Path

import markdown
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "architecture"
SOURCE = DOC / "SDD.md"
TARGET = DOC / "Momtahan-SDD.pdf"
FONTS = ROOT / "apps" / "distributor" / "src" / "distributor" / "web" / "static" / "build" / "fonts"
# a downloaded PDF has no repository next to it: relative links point at the files on GitHub
REPO_URL = "https://github.com/OmarAmir2001/lab_exam_portals/blob/main/"


def github_slug(value: str, separator: str) -> str:
    """The anchors GitHub makes, so the contents' links work in the PDF too."""
    value = re.sub(r"[^\w\- ]", "", value.strip().lower())
    return value.replace(" ", separator)


def data_uri(path: Path, mime: str) -> str:
    """Embedded, because a page set from a string may not read local files."""
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"


def font_faces() -> str:
    faces = [
        ("Inter", "inter-latin-wght-normal.woff2", "100 900"),
        ("Geist", "geist-latin-wght-normal.woff2", "100 900"),
        ("Plex Arabic", "ibm-plex-sans-arabic-arabic-400-normal.woff2", "400"),
        ("Plex Arabic", "ibm-plex-sans-arabic-arabic-600-normal.woff2", "600 700"),
        ("JetBrains Mono", "jetbrains-mono-latin-wght-normal.woff2", "100 900"),
    ]
    return "".join(
        f"@font-face{{font-family:'{name}';src:url('{data_uri(FONTS / file, 'font/woff2')}');"
        f"font-weight:{weight}}}"
        for name, file, weight in faces
        if (FONTS / file).exists()
    )


CSS = """
@page { size: A4; margin: 18mm 16mm 20mm 16mm; }
@page landscape { size: A4 landscape; margin: 10mm 10mm 14mm 10mm; }
@page cover { margin: 0; }
html { font-family: Inter, 'Plex Arabic', system-ui, sans-serif; font-size: 10.2pt; color: #0f172a; line-height: 1.45; }
h1, h2, h3 { font-family: Geist, Inter, 'Plex Arabic', sans-serif; color: #00288e; line-height: 1.2; }
h1 { font-size: 22pt; margin: 0 0 6pt; }
h2 { font-size: 15pt; margin: 18pt 0 6pt; padding-bottom: 3pt; border-bottom: 1.5pt solid #1e40af; break-after: avoid; }
h2.section { break-before: page; }
h3 { font-size: 11.5pt; margin: 12pt 0 4pt; break-after: avoid; }
p, li { orphans: 3; widows: 3; }
a { color: #0051d5; text-decoration: none; }
code { font-family: 'JetBrains Mono', monospace; font-size: 8.6pt; background: #f2f3ff; padding: 0 2pt; border-radius: 2pt; }
table { border-collapse: collapse; width: 100%; margin: 6pt 0 10pt; font-size: 8.8pt; break-inside: avoid; }
th { background: #eaedff; color: #001453; text-align: start; font-weight: 600; }
th, td { border: 0.6pt solid #cbd5e1; padding: 3pt 5pt; vertical-align: top; }
tr { break-inside: avoid; }
hr { border: 0; border-top: 0.6pt solid #cbd5e1; margin: 10pt 0; }
em { color: #475569; }
.diagram { page: landscape; break-before: page; break-after: page; text-align: center; margin: 0; }
.diagram img { max-width: 100%; max-height: 165mm; object-fit: contain; }
.diagram h2 { text-align: start; margin-top: 0; }
.diagram .caption { font-size: 9pt; color: #475569; margin-top: 4pt; }
.cover { page: cover; height: 290mm; display: flex; flex-direction: column; justify-content: center;
         padding: 0 22mm; background: #f2f3ff; break-after: page; }
.cover .kicker { font: 600 11pt Inter, sans-serif; letter-spacing: .12em; text-transform: uppercase; color: #1e40af; }
.cover h1 { font-size: 34pt; margin: 10pt 0 6pt; }
.cover .ar { font-family: 'Plex Arabic', sans-serif; font-size: 30pt; color: #1e40af; text-align: left; }
.cover .sub { font-size: 13pt; color: #334155; max-width: 140mm; margin-top: 10pt; }
.cover .meta { margin-top: 26pt; font-size: 10pt; color: #334155; }
.cover .bar { width: 60mm; height: 2.5mm; background: #1e40af; border-radius: 1mm; margin-top: 20pt; }
"""


def build_html() -> str:
    text = SOURCE.read_text(encoding="utf-8")
    # the title block becomes the cover; the body starts at the metadata table
    body_md = text.split("\n", 1)[1]
    html = markdown.markdown(
        body_md,
        extensions=["tables", "toc", "fenced_code", "sane_lists"],
        extension_configs={"toc": {"slugify": github_slug}},
    )
    # each diagram (a paragraph holding one image, followed by its source line) on its own page
    html = re.sub(
        r'<p><img alt="([^"]*)" src="([^"]+)" /></p>\s*<p><em>Source: (.*?)</em></p>',
        lambda m: (
            f'<figure class="diagram"><img alt="{m[1]}" src="{data_uri(DOC / m[2], "image/png")}">'
            f'<div class="caption">{m[1]} · editable source: {m[3]}</div></figure>'
        ),
        html,
    )
    # a view whose diagram comes first: its heading goes on the diagram's landscape page
    html = re.sub(
        r'(<h2 id="[^"]+">.*?</h2>)\s*<figure class="diagram">', r'<figure class="diagram">\1', html
    )
    html = re.sub(  # links relative to docs/architecture/ (the diagram sources)
        r'href="(?!https?:|#|data:)([^"]+)"', rf'href="{REPO_URL}docs/architecture/\1"', html
    )
    html = re.sub(r"<h2 ", '<h2 class="section" ', html)
    html = html.replace(
        '<figure class="diagram"><h2 class="section" ', '<figure class="diagram"><h2 '
    )
    html = html.replace('<h2 class="section" id="contents">', '<h2 id="contents">', 1)
    version = re.search(r"\*\*Version\*\* \| ([^|]+)\|", text)
    cover = (
        '<section class="cover"><div class="kicker">Software Design Document</div>'
        '<h1>Momtahan</h1><div class="ar" dir="rtl">ممتحن</div>'
        '<div class="sub">Secure exams in offline computer labs: architecture by viewpoints and '
        "perspectives (Rozanski &amp; Woods), with draw.io diagrams.</div>"
        f'<div class="meta">Version {version[1].strip() if version else "1.0"} · '
        f"built {date.today():%d %B %Y}</div>"
        '<div class="bar"></div></section>'
    )
    return (
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>Momtahan SDD</title>"
        f"<style>{font_faces()}{CSS}</style></head><body>{cover}{html}</body></html>"
    )


def main() -> None:
    page_html = build_html()
    footer = (
        "<div style='width:100%;font:8px Inter,sans-serif;color:#64748b;padding:0 16mm;"
        "display:flex;justify-content:space-between'><span>Momtahan · Software Design Document"
        "</span><span><span class='pageNumber'></span> / <span class='totalPages'></span></span></div>"
    )
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content(page_html, wait_until="load")
        page.evaluate("document.fonts.ready")
        page.pdf(
            path=str(TARGET),
            prefer_css_page_size=True,
            print_background=True,
            display_header_footer=True,
            header_template="<span></span>",
            footer_template=footer,
            outline=True,
            tagged=True,
        )
        browser.close()
    print(f"{TARGET.relative_to(ROOT)} ({TARGET.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
