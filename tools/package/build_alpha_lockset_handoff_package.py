#!/usr/bin/env python3
"""Build the bounded Alpha lockset handoff review package."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT = ROOT / "artifacts" / "reports" / "ia_alpha_lockset_handoff_20260614"
LOCKSET_MANIFEST = ROOT / "tools" / "render_test" / "alpha_release_lock_candidates.json"
LOCKSET_VALIDATOR_OUTPUT = ROOT / "artifacts" / "reports" / "alpha_release_lock_candidates" / "validator_output_current_main.json"
LOCKSET_REVIEWER_REPORT = (
    ROOT / "artifacts" / "reports" / "alpha_release_lock_candidates" / "current_main_lockset_reviewer_report_gpt54_high.md"
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_git(args: list[str]) -> str:
    completed = subprocess.run(["git", *args], cwd=ROOT, text=True, capture_output=True, check=False)
    return (completed.stdout + completed.stderr).strip()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def package_files(output_dir: Path) -> list[dict[str, object]]:
    files = []
    for path in sorted(output_dir.rglob("*")):
        if path.is_file() and path.name != "PACKAGE_MANIFEST.json":
            files.append({"path": path.relative_to(output_dir).as_posix(), "size": path.stat().st_size, "sha256": sha256(path)})
    return files


def write_index(output_dir: Path, files: list[dict[str, object]]) -> None:
    links = "\n".join(
        f"<li><a href=\"{html.escape(str(item['path']))}\">{html.escape(str(item['path']))}</a> ({item['size']} bytes)</li>"
        for item in files
    )
    manifest = json.loads((output_dir / "source-snapshot" / "alpha_release_lock_candidates.json").read_text(encoding="utf-8"))
    candidate_count = len(manifest.get("entries") or [])
    index = f"""<!doctype html>
<html lang=\"en\">
<meta charset=\"utf-8\">
<title>IA Alpha Lockset Handoff</title>
<body>
<h1>IA Alpha Lockset Handoff</h1>
<p>Bounded package for {candidate_count} Alpha lock candidates with limitations.</p>
<p><strong>Non-claims:</strong> no Alpha readiness, release readiness, production readiness, production support, broad renderer support, renderer parity, material correctness, visual acceptance, broad GPU/IPR/viewport support, broad MaterialX support, broad AOV/volume semantics, broad volume/VDB semantics, broad instancing/subdivision support, canonical-root clean-main proof, or durable golden baseline.</p>
<h2>Files</h2>
<ul>
{links}
</ul>
</body>
</html>
"""
    write(output_dir / "index.html", index)


def run_handoff_validation(output_dir: Path) -> None:
    completed = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "ci" / "validate_alpha_lockset_handoff_package.py"),
            "--package-dir",
            str(output_dir),
            "--output-json",
            str(output_dir / "validation" / "handoff_wording_validator.json"),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stdout + completed.stderr)


def build(output_dir: Path) -> dict[str, object]:
    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True)

    copy(LOCKSET_MANIFEST, output_dir / "source-snapshot" / "alpha_release_lock_candidates.json")
    copy(ROOT / "tools" / "ci" / "validate_alpha_release_lock_candidates.py", output_dir / "source-snapshot" / "validate_alpha_release_lock_candidates.py")
    copy(ROOT / "tools" / "ci" / "validate_alpha_lockset_handoff_package.py", output_dir / "source-snapshot" / "validate_alpha_lockset_handoff_package.py")
    copy(ROOT / "tests" / "test_alpha_release_lock_candidates.py", output_dir / "tests" / "test_alpha_release_lock_candidates.py")
    copy(ROOT / "tests" / "test_alpha_lockset_handoff_package.py", output_dir / "tests" / "test_alpha_lockset_handoff_package.py")
    copy(LOCKSET_VALIDATOR_OUTPUT, output_dir / "validation" / "validator_output_current_main.json")
    copy(LOCKSET_REVIEWER_REPORT, output_dir / "reviewer-notes" / "current_main_lockset_reviewer_report_gpt54_high.md")

    lockset = json.loads(LOCKSET_MANIFEST.read_text(encoding="utf-8"))
    candidate_count = len(lockset.get("entries") or [])
    minimum_count = int(lockset.get("minimum_passing_candidates") or 0)

    git_state = "\n".join(
        [
            "repo_root:",
            str(ROOT),
            "",
            "git status --short --branch:",
            run_git(["status", "--short", "--branch"]),
            "",
            "git rev-parse HEAD:",
            run_git(["rev-parse", "HEAD"]),
            "",
            "git diff --check:",
            run_git(["diff", "--check"]) or "PASS",
        ]
    )
    write(output_dir / "GIT_STATE.txt", git_state + "\n")

    review_start = f"""# IA Alpha Lockset Handoff

Bounded claim: current main-control-plane `main` has an aggregate Alpha lock-candidate set with limitations: {candidate_count} bounded candidates, minimum required {minimum_count}.

This package does not claim Alpha readiness, release readiness, production readiness, production support, broad renderer support, renderer parity, material correctness, visual acceptance, broad GPU/IPR/viewport support, broad MaterialX support, broad AOV/volume semantics, broad volume/VDB semantics, broad instancing/subdivision support, canonical-root clean-main proof, or durable golden baseline approval.

Review order:

1. `PACKAGE_MANIFEST.json`
2. `validation/validator_output_current_main.json`
3. `validation/handoff_wording_validator.json`
4. `source-snapshot/alpha_release_lock_candidates.json`
5. `reviewer-notes/current_main_lockset_reviewer_report_gpt54_high.md`
6. `GIT_STATE.txt`
"""
    write(output_dir / "REVIEW_START_HERE.md", review_start)

    claim_boundary = f"""# Claim Boundary

Supported: {candidate_count} bounded Alpha lock candidates pass their current validators on the Tyler-local main-control-plane checkpoint.

Not supported: Alpha readiness, release readiness, production readiness, production support, broad renderer support, renderer parity, material correctness, visual acceptance, broad GPU/IPR/viewport support, broad MaterialX support, broad AOV/volume semantics, broad volume/VDB semantics, broad instancing/subdivision support, canonical-root clean-main proof, or durable golden baseline approval.

Next allowed work after this handoff is another non-gated package-local fixture-scoped lock task, or a ChatGPT/Tier-approved gated implementation lane.
"""
    write(output_dir / "CLAIM_BOUNDARY.md", claim_boundary)

    validation_commands = """python tools/ci/validate_alpha_release_lock_candidates.py --manifest tools/render_test/alpha_release_lock_candidates.json --run-validators --output-json artifacts/reports/alpha_release_lock_candidates/validator_output_current_main.json
python -m unittest tests.test_alpha_release_lock_candidates
python -m unittest tests.test_alpha_lockset_handoff_package
python tools/ci/validate_alpha_lockset_handoff_package.py --package-dir artifacts/reports/ia_alpha_lockset_handoff_20260614 --output-json artifacts/reports/ia_alpha_lockset_handoff_20260614/validation/handoff_wording_validator.json
python tools/ci/check_docs.py
python tools/ci/check_no_forbidden_drift.py
git diff --check
"""
    write(output_dir / "validation" / "VALIDATION_COMMANDS.txt", validation_commands)

    manifest = {
        "manifest_version": "1.0",
        "package_name": output_dir.name,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "package_mode": "bounded_alpha_lockset_handoff",
        "source": {
            "repo_root": str(ROOT),
            "branch": run_git(["branch", "--show-current"]),
            "head": run_git(["rev-parse", "HEAD"]),
            "dirty_state": run_git(["status", "--short", "--branch"]),
        },
        "claims": [
            "main-control-plane main has aggregate Alpha lock-candidate set with limitations",
            f"{candidate_count} bounded candidates; minimum required {minimum_count}",
        ],
        "non_claims": [
            "Alpha readiness",
            "release readiness",
            "production readiness",
            "production support",
            "broad renderer support",
            "renderer parity",
            "material correctness",
            "visual acceptance",
            "broad GPU/IPR/viewport support",
            "broad MaterialX support",
            "broad AOV/volume semantics",
            "broad volume/VDB semantics",
            "broad instancing/subdivision support",
            "canonical-root clean-main proof",
            "durable golden baseline",
        ],
        "validation_commands": [
            "validate_alpha_release_lock_candidates --run-validators",
            "tests.test_alpha_release_lock_candidates",
            "tests.test_alpha_lockset_handoff_package",
            "validate_alpha_lockset_handoff_package",
            "check_docs",
            "check_no_forbidden_drift",
            "git diff --check",
        ],
        "omissions": [
            "large render binaries",
            "full artifacts tree",
            "build/dependency/upstream trees",
            "dirty canonical-root stale task branch files",
        ],
        "review_entrypoint": "REVIEW_START_HERE.md",
    }

    write(output_dir / "PACKAGE_MANIFEST.json", json.dumps(manifest, indent=2) + "\n")

    run_handoff_validation(output_dir)
    write_index(output_dir, package_files(output_dir))
    run_handoff_validation(output_dir)
    files = package_files(output_dir)
    manifest["files"] = files
    write(output_dir / "PACKAGE_MANIFEST.json", json.dumps(manifest, indent=2) + "\n")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--manifest-json")
    args = parser.parse_args()

    manifest = build(Path(args.output_dir).resolve())
    if args.manifest_json:
        output = Path(args.manifest_json).resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": "PASS", "package_dir": args.output_dir, "file_count": len(manifest["files"])}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
