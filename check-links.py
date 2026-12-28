#!/usr/bin/env python3
"""Follow every relative link in Markdown and HTML files of this repository, anchors included.

  python3 -IB check-links.py          # exit 1 on dead links; open placeholders (REPO_URL) are listed without failing
  python3 -IB check-links.py --final  # also exit 1 if any open placeholder remains
"""
import re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MD_LINK = re.compile(r"\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)|^\[[^\]]+\]:\s+(\S+)", re.M)
HTML_LINK = re.compile(r"""\b(?:href|src)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I)
PLACEHOLDERS = {"REPO_URL"}


def plain_md(text):
    """Without code, where brackets mean something else."""
    text = re.sub(r"^(```|~~~).*?^\1", "", text, flags=re.S | re.M)
    return re.sub(r"`[^`\n]*`(?!\])", "", text)


def plain_html(text):
    """Without script and style blocks."""
    return re.sub(r"<(script|style)\b[^>]*>.*?</\1>", "", text, flags=re.I | re.S)


def md_anchors(path):
    names = set()
    for title in re.findall(r"^#+\s+(.*?)\s*$", path.read_text(), re.M):
        title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title)
        names.add(re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-"))
    return names


def html_anchors(path):
    return set(re.findall(r"""\bid\s*=\s*(?:"([^"]+)"|'([^']+)')""", plain_html(path.read_text()), re.I) and
               [a or b for a, b in re.findall(r"""\bid\s*=\s*(?:"([^"]+)"|'([^']+)')""", plain_html(path.read_text()), re.I)])


def targets_in(page):
    text = page.read_text()
    if page.suffix == ".md":
        for m in MD_LINK.finditer(plain_md(text)): yield m[1] or m[2]
    else:
        for m in HTML_LINK.finditer(plain_html(text)): yield m[1] or m[2]


if sys.argv[1:] not in ([], ["--final"]):
    print("usage: check-links.py [--final]", file=sys.stderr)
    sys.exit(64)
final = sys.argv[1:] == ["--final"]

dead = open_links = links = files = 0
pages = sorted([*ROOT.rglob("*.md"), *ROOT.rglob("*.html")])
for page in pages:
    files += 1
    for target in targets_in(page):
        if not target or re.match(r"[a-z][a-z0-9+.-]*:", target): continue
        links += 1
        if target in PLACEHOLDERS:
            open_links += 1
            print(f"open: {page.relative_to(ROOT)}: {target}")
            continue
        name, _, anchor = target.partition("#")
        to = (page.parent / name).resolve() if name else page
        good = not name.startswith("/") and to.is_relative_to(ROOT) and to.exists()
        if good and anchor:
            if to.suffix == ".md": good = anchor in md_anchors(to)
            elif to.suffix == ".html": good = anchor in html_anchors(to)
        if not good: dead += 1; print(f"dead: {page.relative_to(ROOT)}: {target}")
status = f"{links} relative links in {files} files, {dead} dead, {open_links} open"
if final and open_links: status += " (refused under --final)"
print(status)
sys.exit(dead > 0 or (final and open_links > 0))
