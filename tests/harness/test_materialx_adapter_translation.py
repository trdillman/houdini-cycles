# SPDX-License-Identifier: Apache-2.0
"""Pure host checks of the adapter's actual authoritative trace integration."""
from copy import deepcopy
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def function(path, name, namespace):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    node = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
    return namespace[name]


def example():
    source = {"verified": True, "edges_verified": True, "literals_verified": True, "selections_verified": True,
        "nodes": [{"logical_path": "original", "identifier": "ND_original"}],
        "authored_paths": {"original": "/M/original"}}
    native = {"usd_material_path": "/M", "source_contract": source,
        "expected_nodes": [{"path": "/M/original", "identifier": "ND_original"}],
        "expected_edges": [], "expected_terminals": [{"terminal": "surface", "node": "/M/original", "output": "out"}]}
    run = {"nodes": [{"material": "/M", "node": "/M/original", "identifier": "ND_original",
        "phase": "translation", "evaluation": "eval", "representation": "native", "native_reachable": "1"}],
        "edges": [], "terminals": [{"material": "/M", "terminal": "surface", "node": "/M/original", "output": "out", "phase": "translation"}]}
    return run, native


def checker():
    namespace = {}
    function(ROOT / "tests/e2e_husk/materialx_corpus_runtime.py", "verify_translation", namespace)
    return function(ROOT / "tests/e2e_husk/materialx_adapter_causality_runtime.py", "translated_original_graph", namespace)


def test_authoritative_source_graph_and_connected_terminal_are_recorded():
    run, native = example()
    assert checker()(run, native)
    assert run["translation_evidence"]["pass"] is True
    assert run["original_source_verified"] is True


def test_requested_membership_without_evaluation_reachability_or_terminal_fails():
    for mutate in (lambda run: run["nodes"][0].pop("phase"),
                   lambda run: run["nodes"][0].pop("evaluation"),
                   lambda run: run["nodes"][0].update(native_reachable="0"),
                   lambda run: run.update(terminals=[])):
        run, native = example()
        mutate(run)
        assert not checker()(run, native)


def test_original_authored_node_cannot_be_replaced_by_an_adapter_only_graph():
    run, native = example()
    native["source_contract"]["authored_paths"]["original"] = "/M/disconnected_original"
    assert not checker()(run, native)


def test_original_selected_output_verification_cannot_be_omitted():
    run, native = example()
    native["source_contract"]["selections_verified"] = False
    assert not checker()(run, native)
