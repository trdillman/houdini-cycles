#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check local manual links and Python/PowerShell snippet syntax; never render."""
from __future__ import annotations

import argparse
import ast
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import unquote, urlsplit


def validate(root: Path) -> dict:
    errors = []
    counts = {"pages": 0, "local_links": 0, "python_snippets": 0, "powershell_snippets": 0}
    pwsh = shutil.which("pwsh")
    if not pwsh:
        errors.append("PowerShell syntax validation requires pwsh")
    for page in sorted(root.glob("*.md")):
        counts["pages"] += 1
        text = page.read_text(encoding="utf-8")
        for target in re.findall(r"\]\(([^)]+)\)", text):
            parts = urlsplit(target)
            if parts.scheme or not parts.path:
                continue
            counts["local_links"] += 1
            if not (page.parent / unquote(parts.path)).resolve().is_file():
                errors.append(f"{page.name}: missing linked file {target}")
        for language, source in re.findall(r"```(python|powershell)\s*\n(.*?)```", text, re.S):
            counts[language + "_snippets"] += 1
            if language == "python":
                try:
                    ast.parse(source, filename=page.name)
                except SyntaxError as exc:
                    errors.append(f"{page.name}: {exc}")
            elif pwsh:
                command = ("$manualSource = [Console]::In.ReadToEnd(); $manualTokens = $null; "
                           "$manualErrors = $null; [System.Management.Automation.Language.Parser]::ParseInput("
                           "$manualSource, [ref]$manualTokens, [ref]$manualErrors) | Out-Null; "
                           "if ($manualErrors.Count) { $manualErrors | ForEach-Object { $_.Message }; exit 1 }")
                check = subprocess.run([pwsh, "-NoProfile", "-Command", command], input=source,
                                       capture_output=True, text=True, check=False)
                if check.returncode:
                    errors.append(f"{page.name}: {check.stdout}{check.stderr}")
    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.links, self.ids = [], set()

        def handle_starttag(self, tag, attributes):
            values = dict(attributes)
            if "href" in values:
                self.links.append(values["href"])
            if "id" in values:
                self.ids.add(values["id"])

    output = root.parents[1] / "houdini/help/cycles/manual"
    pages = {page: Links() for page in output.glob("*.html")}
    for page, parsed in pages.items():
        parsed.feed(page.read_text(encoding="utf-8"))
    counts.update(html_pages=len(pages), html_links=0)
    if len(pages) != counts["pages"]:
        errors.append("Offline help page count differs from the Markdown manual; rebuild help")
    for page, parsed in pages.items():
        for target in parsed.links:
            parts = urlsplit(target)
            if parts.scheme:
                continue
            counts["html_links"] += 1
            destination = (page.parent / unquote(parts.path)).resolve() if parts.path else page
            if not destination.is_file():
                errors.append(f"{page.name}: broken offline help link {target}")
            elif parts.fragment and destination in pages and parts.fragment not in pages[destination].ids:
                errors.append(f"{page.name}: missing offline help heading {target}")
    return {**counts, "errors": errors, "scope": "local Markdown/HTML links, HTML headings and snippet syntax; no renders or external links", "passed": not errors}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    result = validate(Path(__file__).parent)
    print(json.dumps(result, indent=2))
    if args.receipt:
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    raise SystemExit(0 if result["passed"] else 1)
