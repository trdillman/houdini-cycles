#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build the offline package manual. Requires Python-Markdown at build time only."""
from __future__ import annotations

from html import escape
from pathlib import Path
import re
import shutil
from urllib.parse import urlsplit

import markdown

MANUAL = Path(__file__).parent
ROOT = MANUAL.parents[1]
OUTPUT = ROOT / "houdini/help/cycles/manual"


def rewrite_link(match):
    label, target = match.groups()
    parts = urlsplit(target)
    if parts.scheme or not parts.path:
        return match.group(0)
    resolved = (MANUAL / parts.path).resolve()
    if resolved.is_relative_to(MANUAL):
        path = resolved.relative_to(MANUAL).as_posix()
        if path.endswith(".md"):
            path = path[:-3] + ".html"
        return f"[{label}]({path}" + (f"#{parts.fragment}" if parts.fragment else "") + ")"
    # The installed help stays offline. Source references retain their precise
    # repository path without advertising a nonexistent installed source file.
    relative = resolved.relative_to(ROOT).as_posix()
    return f"{label} (`{relative}` in the source repository)"


def build():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    pages = []
    for source in sorted(MANUAL.glob("*.md")):
        text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", rewrite_link, source.read_text(encoding="utf-8"))
        title = text.splitlines()[0].removeprefix("# ")
        body = markdown.markdown(text, extensions=["fenced_code", "tables", "toc"])
        document = ("<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
                    "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
                    f"<title>{escape(title)}</title><link rel=\"stylesheet\" href=\"../style.css\">"
                    "<style>main{max-width:1050px;margin:auto;padding:24px}pre{overflow:auto;padding:14px}"
                    "table{border-collapse:collapse;width:100%}td,th{padding:8px;border:1px solid #666}"
                    "code{overflow-wrap:anywhere}</style></head><body><main>"
                    "<nav><a href=\"../index.html\">Workflow guide</a> · "
                    "<a href=\"index.html\">Full manual</a></nav>"
                    f"{body}</main></body></html>\n")
        destination = OUTPUT / (source.stem + ".html")
        destination.write_text(document, encoding="utf-8")
        pages.append(destination.relative_to(ROOT).as_posix())
    examples = OUTPUT / "examples"
    examples.mkdir(exist_ok=True)
    for name in ("create_quickstart.py", "create_shader_examples.py"):
        shutil.copyfile(MANUAL / "examples" / name, examples / name)
    return pages


if __name__ == "__main__":
    print("\n".join(build()))
