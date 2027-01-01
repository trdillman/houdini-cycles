#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Recheck transferred native qualification packets without launching a renderer."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from qualification import aggregate_native_packets


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--git-head", required=True)
    parser.add_argument("--native-packet", type=Path, action="append", default=[])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--release-profile", choices=("full", "windows-h21"), default="full")
    args = parser.parse_args()
    result = aggregate_native_packets(args.native_packet, args.git_head, args.release_profile)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
