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
    source = {"verified": True, "edges_verified": True, "literals_verified": True, "selections_verified": True, "geometric_defaults_verified": True, "units_verified": True, "colorspaces_verified": True,
        "nodes": [{"logical_path": "original", "identifier": "ND_original"}],
        "authored_paths": {"original": "/M/original"}}
    native = {"usd_material_path": "/M", "source_contract": source,
        "asset_contract": {"verified": True}, "custom_library": {"asset_contract": {"verified": True}},
        "expected_nodes": [{"path": "/M/original", "identifier": "ND_original"}],
        "expected_edges": [], "expected_terminals": [{"terminal": "surface", "node": "/M/original", "output": "out"}]}
    run = {"nodes": [{"material": "/M", "node": "/M/original", "identifier": "ND_original",
        "phase": "translation", "evaluation": "eval", "representation": "native", "native_reachable": "1"}],
        "edges": [], "terminals": [{"material": "/M", "terminal": "surface", "node": "/M/original", "output": "out", "phase": "translation"}]}
    origin = str(Path(__file__).resolve())
    native["expected_nodes"][0]["expected_definition"] = {
        "name": "ND_original", "source_uri": origin,
        "semantic_sha256": "a" * 64, "document_sha256": "b" * 64}
    run["nodes"][0].update(
        resolved_identifier="ND_original", identity_schema="element_v1",
        definition_uri_hex=origin.encode().hex(), definition_sha256="a" * 64,
        definition_document_sha256="b" * 64, implementation_kind="native_builtin",
        implementation="none", implementation_uri_hex="none",
        implementation_sha256="none", implementation_document_sha256="none")
    return run, native


def checker():
    namespace = {"Path": Path}
    corpus = ROOT / "tests/e2e_husk/materialx_corpus_runtime.py"
    for name in ("source_identity_matches", "node_source_verified", "verify_translation"):
        function(corpus, name, namespace)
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


def test_same_named_original_from_a_foreign_definition_is_rejected():
    run, native = example()
    run["nodes"][0]["definition_document_sha256"] = "c" * 64
    assert not checker()(run, native)


def test_native_builtin_cannot_claim_a_required_custom_implementation():
    run, native = example()
    native["expected_nodes"][0]["custom_implementations"] = [{"name": "NG_original"}]
    assert not checker()(run, native)


def test_unverified_geometric_defaults_cannot_qualify_original_graph():
    run, native = example()
    native["source_contract"]["geometric_defaults_verified"] = False
    assert not checker()(run, native)


def test_original_unit_and_colorspace_semantics_cannot_be_omitted():
    for field in ("units_verified", "colorspaces_verified"):
        run, native = example()
        native["source_contract"][field] = False
        assert not checker()(run, native)
