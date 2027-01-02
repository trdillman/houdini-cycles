#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check native translator/builder dependencies against actual node reflection."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--translator", type=Path, required=True)
    parser.add_argument("--builder", type=Path, required=True)
    parser.add_argument("--engine-src", type=Path, required=True)
    parser.add_argument("--native-reflection", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    reflection = json.loads(args.native_reflection.read_text())
    registered = {node["runtime_type"] for node in reflection["nodes"]}
    source = args.translator.read_text()
    requests, unknown = [], []
    for match in re.finditer(r"\bCreate\(", source):
        start, i, depth, quoted, escape = match.end(), match.end(), 1, False, False
        while i < len(source) and depth:
            char = source[i]
            if quoted:
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == '"':
                    quoted = False
            elif char == '"':
                quoted = True
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            i += 1
        expression = source[start:i - 1].strip()
        if expression == "const char *type":
            continue
        names = re.findall(r'"([^"\n]+)"', expression)
        if not (re.fullmatch(r'"[^"\n]+"', expression) or re.fullmatch(
                r'\w+\s*\?\s*"[^"\n]+"\s*:\s*"[^"\n]+"', expression)):
            unknown.append(expression)
        requests.append(dict(line=source.count("\n", 0, match.start()) + 1,
                             expression=expression, runtime_types=names))
    class_types = {}
    for path in (args.engine_src / "scene").glob("*.cpp"):
        for match in re.finditer(r'NODE_DEFINE\(\s*(\w+)\s*\)(.*?)(?=NODE_DEFINE\(|\Z)',
                                 path.read_text(errors="replace"), re.S):
            name = re.search(r'NodeType::add\(\s*"([^"\n]+)"', match[2])
            if name:
                class_types[match[1]] = name[1]
    classes = sorted(set(re.findall(r"create_node<\s*(\w+)\s*>", args.builder.read_text())))
    missing_classes = sorted(name for name in classes if name not in class_types)
    required = {name for request in requests for name in request["runtime_types"]}
    required.update(class_types[name] for name in classes if name in class_types)
    missing = sorted(required - registered)
    result = dict(native_reflection_sha256=sha(args.native_reflection),
                  translator_sha256=sha(args.translator), builder_sha256=sha(args.builder),
                  actual_registered_types=len(registered), translator_requests=requests,
                  builder_classes={name: class_types.get(name) for name in classes},
                  unknown_dynamic_requests=unknown, missing_classes=missing_classes,
                  missing_runtime_types=missing, passed=bool(requests) and bool(classes) and
                  not unknown and not missing_classes and not missing)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({key: result[key] for key in ("actual_registered_types", "missing_runtime_types",
                                                "unknown_dynamic_requests", "missing_classes", "passed")}))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
