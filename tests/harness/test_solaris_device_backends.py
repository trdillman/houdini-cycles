# SPDX-License-Identifier: Apache-2.0
"""Solaris backend routing contracts; fake catalogs do not establish GPU presence."""
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "houdini/python3.11libs"))
from cycles_houdini import direct_ipr, ipr_tools, render_controls_panel as panel, render_setup


class Parm:
    def __init__(self, value="", items=()):
        self.value, self.items = value, items

    def evalAsString(self):
        return self.value

    def set(self, value):
        self.value = value

    def menuItems(self):
        return self.items


class Probe:
    def __init__(self, backends):
        self.type_parm = Parm(items=tuple(b.lower() for b in backends))
        self.destroyed = False

    def parm(self, name):
        assert name == "device_type"
        return self.type_parm

    def path(self):
        return "/out/__cycles_device_catalog"

    def destroy(self):
        self.destroyed = True


class NativeCatalog:
    def __init__(self, backends, present=True):
        self.backends, self.present = backends, present
        self.probes = []

    def ropNodeTypeCategory(self):
        return "Driver"

    def nodeType(self, category, name):
        return object() if self.present else None

    def node(self, path):
        assert path == "/out"
        return self

    def createNode(self, name, **kwargs):
        assert name == direct_ipr.DIRECT_ROP_TYPE
        assert kwargs["run_init_scripts"] is False
        probe = Probe(self.backends)
        self.probes.append(probe)
        return probe


@pytest.mark.parametrize("backend", panel.GPU_BACKENDS)
def test_every_backend_uses_exact_native_catalog_ids(monkeypatch, backend):
    hou = NativeCatalog(panel.GPU_BACKENDS)
    calls = []

    def devices(binding, selected):
        calls.append(selected)
        assert binding.node is hou.probes[-1]
        return (direct_ipr.DirectGpuDevice(selected, selected + "-native-id", selected + " actual label"),)

    monkeypatch.setattr(direct_ipr, "list_available_devices", devices)
    monkeypatch.setattr(panel, "_discover_nvidia_device_affinities_from_driver",
                        lambda _: pytest.fail("Native catalog must never be replaced by a driver guess"))
    assert panel.discover_device_affinities(backend, hou_module=hou, refresh=True) == (
        (backend + " actual label", backend + "-native-id"),)
    assert backend in calls and hou.probes[0].destroyed
    panel.discover_device_affinities(backend, hou_module=hou)
    assert len(hou.probes) == 1, "Parameter redraw should reuse the cached native catalog"


def test_old_dso_never_receives_new_backend_ordinals_or_driver_fallback(monkeypatch):
    hou = NativeCatalog(("CUDA", "OPTIX"))
    calls = []
    monkeypatch.setattr(direct_ipr, "list_available_devices",
                        lambda binding, backend: calls.append(backend) or ())
    monkeypatch.setattr(panel, "_discover_nvidia_device_affinities_from_driver",
                        lambda _: pytest.fail("Present DSO is authoritative even when empty"))
    assert panel.discover_device_affinities("HIP", hou_module=hou, refresh=True) == ()
    assert set(calls) == {"CUDA", "OPTIX"}
    assert hou.probes[0].destroyed


def test_missing_dso_legacy_nvidia_fallback_never_probes_other_vendors(monkeypatch):
    hou = NativeCatalog((), present=False)
    monkeypatch.setattr(panel.shutil, "which", lambda _: pytest.fail("No NVIDIA CLI for HIP/Metal/oneAPI"))
    for backend in ("HIP", "HIPRT", "METAL", "ONEAPI"):
        assert panel.discover_device_affinities(backend, hou_module=hou, refresh=True) == ()
    assert not hou.probes


def test_incomplete_editable_mask_menu_does_not_probe_or_raise(monkeypatch):
    monkeypatch.setattr(panel, "_renderer_device_catalog", lambda _: pytest.fail("Invalid mask must not probe"))
    assert panel.discover_device_affinities("HIP:", hou_module=object()) == ()


def test_hybrid_and_auto_menus_use_native_gpu_ids(monkeypatch):
    hou = NativeCatalog(("HIP",))
    monkeypatch.setattr(direct_ipr, "list_available_devices", lambda binding, backend: (
        direct_ipr.DirectGpuDevice(backend, "actual-hip-id", "actual HIP device"),))
    assert panel.discover_device_affinities("HIP:0+CPU", hou_module=hou, refresh=True) == (
        ("actual HIP device", "actual-hip-id"),)
    assert panel.discover_device_affinities("AUTO", hou_module=hou) == (
        ("actual HIP device", "actual-hip-id"),)


def node(device, device_id=""):
    parms = {"cycles_device": Parm(device), "cycles_device_id": Parm(device_id)}
    return SimpleNamespace(parm=lambda name: parms[name])


@pytest.mark.parametrize("backend", panel.GPU_BACKENDS)
def test_explicit_gpu_validation_rejects_missing_renderer_devices(monkeypatch, backend):
    monkeypatch.setattr(render_setup, "render_settings_bridge_device_affinities", lambda _: ())
    with pytest.raises(RuntimeError, match="reported no compatible GPU"):
        render_setup._validated_device(node(backend))


def test_auto_and_hybrid_masks_do_not_silently_pick_one_affinity():
    assert render_setup._validated_device(node("AUTO")) == ("AUTO", "")
    assert render_setup._validated_device(node("HIP:0+CPU")) == ("HIP:0+CPU", "")
    with pytest.raises(RuntimeError, match="cannot also use one GPU affinity"):
        render_setup._validated_device(node("METAL:0+CPU", "ignored-id"))
    request = ipr_tools.IprSessionRequest(device="HIP:0+CPU", device_id="ignored-id")
    result = ipr_tools.start_session(request, hou_module=object())
    assert not result.ok and "cannot also use one GPU affinity" in result.error


def test_best_gpu_can_choose_non_nvidia_backend(monkeypatch):
    monkeypatch.setattr(render_setup, "render_settings_bridge_device_affinities",
                        lambda backend: (("native HIP", "native-hip-id"),) if backend == "HIP" else ())
    monkeypatch.setattr(render_setup, "_set_status", lambda *_: None)
    selected = node("CPU")
    assert render_setup.use_best_gpu(selected) == ("HIP", "native-hip-id")
    assert selected.parm("cycles_device").evalAsString() == "HIP"
    assert selected.parm("cycles_device_id").evalAsString() == "native-hip-id"


def selection(backend, index=0):
    return (f"HDCYCLES_GPU_DIAGNOSTICS selected_multi_subdevice type={backend} "
            f"id={backend}-id-{index} description=actual device num={index}\n")


def test_hybrid_proof_requires_every_device_and_actual_session_activation():
    log = selection("HIP") + selection("CPU") + "after_hdcycles_session external=false\n"
    assert "VERIFIED HIP:0+CPU" in render_setup._parse_active_device_proof(log, "HIP:0+CPU", "")
    with pytest.raises(RuntimeError):
        render_setup._parse_active_device_proof(selection("CPU") + "after_hdcycles_session external=false", "HIP+CPU", "")
    with pytest.raises(RuntimeError, match="did not activate"):
        render_setup._parse_active_device_proof(selection("METAL"), "METAL", "")
    with pytest.raises(RuntimeError):
        render_setup._parse_active_device_proof(selection("HIP", 0) + "after_hdcycles_session external=false", "HIP:1", "")


def test_auto_allows_observed_cpu_but_explicit_gpu_does_not():
    log = selection("CPU") + "after_hdcycles_session external=false\n"
    assert "VERIFIED AUTO" in render_setup._parse_active_device_proof(log, "AUTO", "")
    with pytest.raises(RuntimeError):
        render_setup._parse_active_device_proof(log, "ONEAPI", "")


def test_multi_gpu_proof_requires_every_requested_index():
    log = selection("HIP", 0) + selection("HIP", 1) + "after_hdcycles_session external=false\n"
    assert "VERIFIED HIP:0+HIP:1" in render_setup._parse_active_device_proof(log, "HIP:0,1", "")
    with pytest.raises(RuntimeError):
        render_setup._parse_active_device_proof(log, "HIP:0,2", "")


def test_restart_cannot_combine_stale_subdevices_from_previous_session():
    log = (selection("HIP") + "after_hdcycles_session external=false\n"
           "HDCYCLES_GPU_DIAGNOSTICS device_request settingOrEnv=HIP+CPU\n" +
           selection("CPU") + "after_hdcycles_session external=false\n")
    with pytest.raises(RuntimeError):
        render_setup._parse_active_device_proof(log, "HIP+CPU", "")
