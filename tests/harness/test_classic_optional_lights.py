# SPDX-License-Identifier: Apache-2.0
"""Route optional classic lighting without changing explicit-path validation."""
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "houdini/python3.11libs"))
from cycles_houdini import direct_hdas, direct_ipr, direct_light


def route(monkeypatch, lights="", environment="", resolve=None):
    setup = SimpleNamespace(parm=lambda name: None)
    rop = SimpleNamespace(type=lambda: SimpleNamespace(name=lambda: "cycles::rop::2.0"))
    material = SimpleNamespace(type=lambda: SimpleNamespace(name=lambda: "cycles::material_builder::1.0"))
    hou = SimpleNamespace(node=lambda path: {"/out/render": rop, "/mat/material": material}.get(path))
    values = dict(direct_rop_path="/out/render", source_obj_paths="/obj/subject",
                  source_sop_paths="/obj/subject/OUT", camera_path="/obj/camera",
                  light_paths=lights, environment_path=environment, material_target_path="/mat/material",
                  requested_device_type="CPU", requested_device_id="native-cpu", ipr_state="idle",
                  ipr_update_policy="incremental")
    writes = {}
    monkeypatch.setattr(direct_hdas, "_ensure_setup_device", lambda *a, **kw: None)
    monkeypatch.setattr(direct_hdas, "_refresh_source_sops", lambda *a, **kw: None)
    monkeypatch.setattr(direct_hdas, "_setup_values", lambda node: values)
    monkeypatch.setattr(direct_ipr, "device_backend_index", lambda node, backend: 6)
    monkeypatch.setattr(direct_hdas, "_set_node_value", lambda node, name, value: writes.update({name: value}))
    if resolve is None:
        resolve = lambda path, **kw: SimpleNamespace(role="environment" if "dome" in path else "light", facade_path=path)
    monkeypatch.setattr(direct_light, "resolve_path", resolve)
    return setup, hou, writes


@pytest.mark.parametrize("lights,environment", [("", ""), ("/obj/dome", ""), ("", "/obj/dome")])
def test_setup_accepts_lightless_or_environment_only_and_clears_old_legacy_light(monkeypatch, lights, environment):
    setup, hou, writes = route(monkeypatch, lights, environment)
    direct_hdas.apply_setup_to_rop(setup, hou_module=hou)
    assert writes["lights"] == writes["light"] == ""
    assert writes["environment"] == ("/obj/dome" if lights or environment else "")


def test_ordinary_light_remains_the_legacy_fallback(monkeypatch):
    setup, hou, writes = route(monkeypatch, "/obj/key", "/obj/dome")
    direct_hdas.apply_setup_to_rop(setup, hou_module=hou)
    assert writes["light"] == writes["lights"] == "/obj/key"
    assert writes["environment"] == "/obj/dome"


@pytest.mark.parametrize("lights,environment", [("/obj/missing", ""), ("", "/obj/missing")])
def test_supplied_invalid_light_path_fails_before_any_rop_mutation(monkeypatch, lights, environment):
    def invalid(path, **kwargs):
        raise ValueError("invalid explicit light: " + path)
    setup, hou, writes = route(monkeypatch, lights, environment, invalid)
    with pytest.raises(ValueError, match="invalid explicit light"):
        direct_hdas.apply_setup_to_rop(setup, hou_module=hou)
    assert writes == {}


def test_explicit_environment_still_rejects_an_ordinary_light(monkeypatch):
    setup, hou, writes = route(monkeypatch, environment="/obj/key")
    with pytest.raises(ValueError, match="Environment must reference"):
        direct_hdas.apply_setup_to_rop(setup, hou_module=hou)
    assert writes == {}
