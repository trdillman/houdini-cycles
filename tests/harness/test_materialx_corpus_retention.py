# SPDX-License-Identifier: Apache-2.0
"""Pure byte controls for official library retention; no SDK process is launched."""
import ast
import hashlib
from pathlib import Path
import shutil

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "tests/e2e_husk/materialx_corpus_runtime.py"


def retention_function():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "retain_library_sources")
    namespace = {"Path": Path, "hashlib": hashlib, "shutil": shutil}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(SOURCE), "exec"), namespace)
    return namespace[function.name]


def test_retention_reopens_actual_pinned_git_document_and_rejects_changes(tmp_path):
    source = tmp_path / "corpus/libraries/body.mtlx"
    source.parent.mkdir(parents=True)
    content = b"<materialx/>"
    source.write_bytes(content)
    asset = {"path": "libraries/body.mtlx", "bytes": len(content), "sha256": hashlib.sha256(content).hexdigest(),
             "git_blob_sha1": hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()}
    run = retention_function()
    records = run(tmp_path / "corpus", tmp_path / "out", {"assets": [asset]})
    assert len(records) == 1
    assert Path(records[0]["path"]).read_bytes() == content
    assert records[0]["sha256"] == asset["sha256"]
    source.write_bytes(b"<different/>" )
    with pytest.raises(RuntimeError, match="differs"):
        run(tmp_path / "corpus", tmp_path / "other", {"assets": [asset]})
