#!/usr/bin/env python3
"""
export_marp.py — Render a wiki page (or subtree) as a Marp slide deck.

Marp is a Markdown-based slide format supported by an Obsidian plugin. This
script adds Marp frontmatter and converts `## H2` headings into slide breaks,
so any wiki page with H2 sections becomes a usable slide deck with zero
manual formatting.

Usage:
    python export_marp.py --vault . --page wiki/synthesis/interpretability-overview.md
    python export_marp.py --vault . --page wiki/concepts/ --theme gaia --out slides/
"""
from __future__ import annotations
import argparse
import json
import re
import sys
from pathlib import Path

FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)

MARP_HEADER = """---
marp: true
theme: {theme}
paginate: true
---

"""


def strip_frontmatter(text: str) -> str:
    return FRONTMATTER_RE.sub("", text, count=1)


LIST_ITEM_RE = re.compile(r"^( {0,3}(?:[-+*]|\d{1,9}[.)]))( *)(.*)$")
THEMATIC_BREAK_RE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
FENCE_RE = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
ATX_HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
BLOCK_START_RE = re.compile(r"^ {0,3}(?:#{1,6}(?:[ \t]|$)|>|`{3,}|~{3,}|(?:[-+*]|\d{1,9}[.)])(?:[ \t]|$))")

# CommonMark raw HTML block start conditions (types 1-6) and their end
# conditions; None means the block ends at the next blank line.
HTML_BLOCK_TAGS = (
    "address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|"
    "details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|"
    "h1|h2|h3|h4|h5|h6|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|"
    "noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|"
    "thead|title|tr|track|ul"
)
HTML_BLOCKS = (
    (re.compile(r"<(?:pre|script|style|textarea)(?:[ \t>]|$)", re.I),
     re.compile(r"</(?:pre|script|style|textarea)>", re.I)),
    (re.compile(r"<!--"), re.compile(r"-->")),
    (re.compile(r"<\?"), re.compile(r"\?>")),
    (re.compile(r"<![A-Za-z]"), re.compile(r">")),
    (re.compile(r"<!\[CDATA\["), re.compile(r"\]\]>")),
    (re.compile(rf"</?(?:{HTML_BLOCK_TAGS})(?:[ \t]|/?>|$)", re.I), None),
)
# Type 7: a lone complete open or close tag (cannot interrupt a paragraph).
HTML_TAG_LINE_RE = re.compile(
    r"(?:<[A-Za-z][A-Za-z0-9-]*"
    r"(?:[ \t]+[A-Za-z_:][\w.:-]*(?:[ \t]*=[ \t]*(?:[^\s\"'=<>`]+|'[^']*'|\"[^\"]*\"))?)*"
    r"[ \t]*/?>|</[A-Za-z][A-Za-z0-9-]*[ \t]*>)[ \t]*$"
)
HTML_UNTIL_BLANK = "blank"


def _indent_width(line: str) -> int:
    """Leading-whitespace width in Markdown columns (tab stops every 4)."""
    width = 0
    for char in line:
        if char == " ":
            width += 1
        elif char == "\t":
            width += 4 - width % 4
        else:
            break
    return width


def _drop_columns(line: str, columns: int) -> str:
    """Remove up to `columns` columns of leading indentation, expanding tabs.

    The indentation that remains is returned as spaces: a tab's width depends on
    the column it starts at in the original line, not in the shortened one.
    """
    width = 0
    for index, char in enumerate(line):
        if char not in " \t":
            return " " * (width - columns if width > columns else 0) + line[index:]
        width += 1 if char == " " else 4 - width % 4
    return ""


def _list_item(text: str):
    """Return (content indent, text after the marker) if `text` opens a list item."""
    match = LIST_ITEM_RE.match(text)
    if not match or THEMATIC_BREAK_RE.match(text):
        return None
    lead, spaces, content = match[1], match[2], match[3]
    if not content:
        return len(lead) + 1, ""
    if not spaces:
        return None
    # Five or more spaces after the marker start an indented code block.
    width = len(lead) + (len(spaces) if len(spaces) <= 4 else 1)
    return width, text[width:]


def _html_block_start(text: str, after_paragraph: bool):
    """Return (end condition, closed on this line) if `text` opens a raw HTML block."""
    if _indent_width(text) > 3:
        return None
    body = text.lstrip(" ")
    for start, end in HTML_BLOCKS:
        match = start.match(body)
        if match:
            if end is None:
                return HTML_UNTIL_BLANK, False
            return end, bool(end.search(body, match.end()))
    if not after_paragraph and HTML_TAG_LINE_RE.match(body):
        return HTML_UNTIL_BLANK, False
    return None


def to_marp(text: str, theme: str) -> str:
    body = strip_frontmatter(text)
    # Turn each "## " into a new slide separator.
    # First H1 → title slide. Subsequent H2 → slide breaks.
    lines = body.strip().splitlines()
    first_line = next((line for line in body.splitlines() if line.strip()), "")
    out: list[str] = []
    seen_h1 = False
    fence = None
    html = None  # (end condition, enclosing list item's content indent) of an open raw HTML block
    lists: list[int] = []  # content indents of the enclosing list items
    after_paragraph = False  # previous line was paragraph text (lazy continuation)
    for index, line in enumerate(lines):
        source = first_line if index == 0 else line
        if fence:
            # A fence opened inside a list item ends with that item: a non-blank
            # line indented less than the item's content leaves the code block.
            base = fence[2]
            if base and source.strip() and _indent_width(source) < base:
                fence = None
            else:
                out.append(line)
                closer = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", _drop_columns(source, base))
                if closer and closer[1][0] == fence[0] and len(closer[1]) >= fence[1] and not closer[2].strip(" \t"):
                    fence = None
                continue
        if not source.strip():
            if html and html[0] is HTML_UNTIL_BLANK:
                html = None
            after_paragraph = False
            out.append(line)
            continue
        if html:
            # An HTML block opened inside a list item ends with that item, like a fence.
            if html[1] and _indent_width(source) < html[1]:
                html = None
            else:
                # Markdown fences and headings are not recognised inside a raw HTML block.
                if html[0] is not HTML_UNTIL_BLANK and html[0].search(source):
                    html = None
                after_paragraph = False
                out.append(line)
                continue
        # Leave the list items this line is not indented into, unless it is a
        # lazy continuation of the item's paragraph.
        width = _indent_width(source)
        lazy = after_paragraph and not (
            BLOCK_START_RE.match(source) or THEMATIC_BREAK_RE.match(source)
            or _html_block_start(source, True)
        )
        while lists and width < lists[-1] and not lazy:
            lists.pop()
        context = lists[-1] if lists else 0
        rest = _drop_columns(source, context)
        item = _list_item(rest)
        if item:
            lists.append(context + item[0])
            context += item[0]
            rest = item[1]
        # Openers may follow a list marker (e.g. "- ```python") or sit on an
        # item's continuation line; remember the item's content indent so the
        # indented closer is matched and leaving the item ends the fence.
        opener = FENCE_RE.match(rest)
        if opener and (opener[2][0] == "~" or "`" not in opener[3]):
            fence = (opener[2][0], len(opener[2]), context)
            after_paragraph = False
            out.append(line)
            continue
        # A new list item starts a fresh block, so its content is never a
        # paragraph continuation here.
        started = _html_block_start(rest, after_paragraph and not item)
        if started:
            html = None if started[1] else (started[0], context)
            after_paragraph = False
            out.append(line)
            continue
        # Only paragraph text can take a lazy continuation line: not an empty
        # item, indented code, a heading or a thematic break, in or out of a list.
        after_paragraph = bool(rest.strip()) and not (
            (_indent_width(rest) >= 4 and not (after_paragraph and not item))
            or ATX_HEADING_RE.match(rest) or THEMATIC_BREAK_RE.match(rest)
        )
        if line.startswith("# ") and not seen_h1:
            out.append(line)
            out.append("")
            seen_h1 = True
            continue
        if line.startswith("## "):
            out.append("\n---\n")
            out.append(line)
            continue
        out.append(line)
    return MARP_HEADER.format(theme=theme) + "\n".join(out).strip() + "\n"


def render_one(src, out_path, theme, verbose=True):
    """Render a single markdown page as a Marp slide deck."""
    try:
        text = src.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        raise RuntimeError(f"failed to read {src}: {e}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        out_path.write_text(to_marp(text, theme), encoding="utf-8")
    except OSError as e:
        raise RuntimeError(f"failed to write {out_path}: {e}")
    if verbose:
        print(f"[ok] {src.name} -> {out_path}")
    return out_path


def _error(message, as_json=False):
    if as_json:
        print(json.dumps({"status": "error", "message": message}))
    else:
        print(f"[error] {message}", file=sys.stderr)
    sys.exit(1)


def main():
    p = argparse.ArgumentParser(
        description="Render a wiki page (or subtree) to a Marp slide deck.",
        epilog="Marp is a Markdown-based slide format supported by an Obsidian plugin.",
    )
    p.add_argument("--vault", required=True, help="Vault root directory")
    p.add_argument(
        "--page",
        required=True,
        help="Page or directory relative to the vault (e.g. wiki/synthesis/overview.md)",
    )
    p.add_argument(
        "--theme", default="default", choices=["default", "gaia", "uncover"], help="Marp theme"
    )
    p.add_argument(
        "--out", default="slides", help="Output directory relative to vault (default: slides)"
    )
    p.add_argument(
        "--json", action="store_true", help="Emit result as JSON instead of human-readable"
    )
    args = p.parse_args()

    vault = Path(args.vault).expanduser().resolve()
    if not vault.exists():
        _error(f"vault does not exist: {vault}", args.json)

    src = (vault / args.page).resolve()
    if not src.exists():
        _error(f"page not found: {src}", args.json)

    out_root = vault / args.out
    rendered = []

    try:
        if src.is_file():
            dest = out_root / src.name.replace(".md", ".marp.md")
            render_one(src, dest, args.theme, verbose=not args.json)
            rendered.append(str(dest.relative_to(vault)))
        else:
            for md in sorted(src.rglob("*.md")):
                rel = md.relative_to(src)
                dest = out_root / rel.with_suffix(".marp.md")
                render_one(md, dest, args.theme, verbose=not args.json)
                rendered.append(str(dest.relative_to(vault)))
    except RuntimeError as e:
        _error(str(e), args.json)

    if args.json:
        print(
            json.dumps(
                {
                    "status": "ok",
                    "vault": str(vault),
                    "source": str(src.relative_to(vault)),
                    "theme": args.theme,
                    "output_dir": args.out,
                    "rendered_count": len(rendered),
                    "rendered": rendered,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
