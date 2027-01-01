# SPDX-License-Identifier: Apache-2.0
"""Control-plane tests; hardware availability is always supplied by the native ROP."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "houdini/python3.11libs"))
from cycles_houdini import direct_ipr
from cycles_houdini import direct_hdas
from cycles_houdini.direct_product_graph import DIRECT_DEVICE_BACKENDS, DirectDeviceSelection


class CatalogParm:
    def __init__(self, node, name):
        self.node, self.name = node, name

    def eval(self):
        return self.node.values[self.name]

    def set(self, value):
        self.node.writes.append((self.name, value))
        self.node.values[self.name] = value

    def menuItems(self):
        if self.name == "device_type":
            return self.node.backends
        backend = self.node.backends[self.node.values["device_type"]].upper()
        return self.node.catalog.get(backend, ())

    def menuLabels(self):
        return tuple("Native " + item for item in self.menuItems())


class CatalogNode:
    def __init__(self, backends, catalog):
        self.backends, self.catalog = backends, catalog
        self.values = {"device_type": 0, "device_id": "saved-device"}
        self.writes = []

    def parm(self, name):
        return CatalogParm(self, name)


@pytest.mark.parametrize("backend", DIRECT_DEVICE_BACKENDS)
def test_native_menu_order_controls_backend_query_and_is_restored(backend):
    order = ("CPU", "METAL", "OPTIX", "HIPRT", "CUDA", "HIP", "ONEAPI")
    node = CatalogNode(order, {backend: (backend + "_native_id",)})
    result = direct_ipr.list_available_devices(direct_ipr.DirectIprBinding("/out/test", node), backend)
    assert [(item.backend, item.device_id) for item in result] == [(backend, backend + "_native_id")]
    assert node.values == {"device_type": 0, "device_id": "saved-device"}
    if order.index(backend):
        assert node.writes == [("device_type", order.index(backend)), ("device_type", 0)]


def test_older_native_dso_cannot_alias_unsupported_backend_to_optix():
    node = CatalogNode(("cuda", "optix"), {"OPTIX": ("native-optix",)})
    with pytest.raises(direct_ipr.DirectIprError, match="does not expose METAL"):
        direct_ipr.list_available_devices(direct_ipr.DirectIprBinding("/out/test", node), "METAL")
    assert node.writes == []


def test_setup_rejects_old_dso_before_mirroring_any_target_parameters(monkeypatch):
    from types import SimpleNamespace
    rop = CatalogNode(("cuda", "optix"), {})
    rop.type = lambda: SimpleNamespace(name=lambda: "cycles::rop::2.0")
    setup = SimpleNamespace(values={"requested_device_type": "METAL", "direct_rop_path": "/out/test"})
    monkeypatch.setattr(direct_hdas, "_eval_string", lambda node, name: node.values[name])
    lookups = []

    def lookup(path):
        lookups.append(path)
        assert path == "/out/test", "Target must not be touched before backend validation"
        return rop

    with pytest.raises(direct_ipr.DirectIprError, match="does not expose METAL"):
        direct_hdas._ensure_setup_device(setup, hou_module=SimpleNamespace(node=lookup))
    assert lookups == ["/out/test"]
    assert rop.writes == []


def test_empty_backend_catalog_does_not_fall_back_to_another_device():
    node = CatalogNode(DIRECT_DEVICE_BACKENDS, {"CPU": ("native-cpu",), "CUDA": ("native-cuda",)})
    with pytest.raises(direct_ipr.DirectIprError, match="no METAL devices"):
        direct_ipr.list_available_devices(direct_ipr.DirectIprBinding("/out/test", node), "METAL")
    assert node.values["device_type"] == 0


def test_expired_exact_device_cannot_replace_artist_selection():
    node = CatalogNode(DIRECT_DEVICE_BACKENDS, {"HIP": ("current-native-hip",)})
    with pytest.raises(direct_ipr.DirectIprError, match="no longer reported"):
        direct_ipr.select_device(None, direct_ipr.DirectIprBinding("/out/test", node),
                                 direct_ipr.DirectGpuDevice("HIP", "expired-id", "Expired"))
    assert node.values == {"device_type": 0, "device_id": "saved-device"}


@pytest.mark.parametrize("backend", DIRECT_DEVICE_BACKENDS)
def test_exact_device_contract_accepts_real_backend_tokens(backend):
    assert DirectDeviceSelection(backend.lower(), " native-id ") == DirectDeviceSelection(backend, "native-id")
    with pytest.raises(ValueError, match="explicit device id"):
        DirectDeviceSelection(backend, " ")
