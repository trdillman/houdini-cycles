# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "houdini" / "python3.11libs"))

from cycles_houdini.light_mixer import (  # noqa: E402
    LightEntry,
    LightMixerState,
    discover_lights_from_stage,
)
from cycles_houdini.solaris_primary_ux import open_light_mixer_panel  # noqa: E402


class _MockAttr:
    def __init__(self, value, valid: bool = True):
        self._value = value
        self._valid = valid

    def __bool__(self) -> bool:
        return self._valid

    def IsValid(self) -> bool:
        return self._valid

    def Get(self):
        return self._value


class _MockPrim:
    def __init__(self, path: str, type_name: str, attrs: dict | None = None, apis: set[str] | None = None):
        self._path = path
        self._type_name = type_name
        self._attrs = attrs or {}
        self._apis = apis or set()

    def GetPath(self) -> str:
        return self._path

    def GetName(self) -> str:
        return self._path.rsplit("/", 1)[-1]

    def GetTypeName(self) -> str:
        return self._type_name

    def HasAPI(self, api_name: str) -> bool:
        return api_name in self._apis

    def GetAttribute(self, name: str):
        if name in self._attrs:
            return _MockAttr(self._attrs[name])
        return _MockAttr(None, valid=False)


class _MockStage:
    def __init__(self, prims):
        self._prims = list(prims)

    def Traverse(self):
        return iter(self._prims)


def _sample_stage() -> _MockStage:
    return _MockStage([
        _MockPrim("/lights", "Scope"),
        _MockPrim("/geo/sphere", "Sphere"),
        _MockPrim(
            "/lights/key",
            "RectLight",
            {
                "cycles:lightgroup": "key_group",
                "inputs:intensity": 3.0,
                "inputs:exposure": 2.0,
                "inputs:color": (1.0, 0.9, 0.8),
            },
        ),
        _MockPrim(
            "/lights/fill",
            "SphereLight",
            {
                "inputs:lightgroup": "fill_group",
                "inputs:intensity": 2.0,
                "inputs:exposure": -1.0,
            },
        ),
        _MockPrim(
            "/lights/env",
            "DomeLight",
            {
                "inputs:intensity": 1.5,
                "inputs:exposure": 0.0,
            },
        ),
    ])


def test_discover_lights_and_lightgroups_from_mock_stage():
    assert discover_lights_from_stage(None) == []

    lights = discover_lights_from_stage(_sample_stage())
    assert [l.prim_path for l in lights] == ["/lights/key", "/lights/fill", "/lights/env"]
    assert lights[0].lightgroup == "key_group"
    assert lights[0].light_type == "RectLight"
    assert lights[0].intensity == pytest.approx(3.0)
    assert lights[0].exposure == pytest.approx(2.0)
    assert lights[0].color == pytest.approx((1.0, 0.9, 0.8))

    assert lights[1].lightgroup == "fill_group"
    assert lights[2].lightgroup == ""
    assert lights[2].color == (1.0, 1.0, 1.0)

    state = LightMixerState(lights)
    assert state.lightgroups() == ["fill_group", "key_group"]
    grouped = state.lights_by_group()
    assert set(grouped.keys()) == {"key_group", "fill_group", ""}
    assert len(grouped["key_group"]) == 1


def test_effective_intensity_exposure_math():
    state = LightMixerState([
        LightEntry("/lights/a", "a", "RectLight", intensity=2.0, exposure=0.0),
        LightEntry("/lights/b", "b", "RectLight", intensity=3.0, exposure=2.0),
        LightEntry("/lights/c", "c", "RectLight", intensity=8.0, exposure=-2.0),
    ])
    assert state.effective_intensity("/lights/a") == pytest.approx(2.0)
    assert state.effective_intensity("/lights/b") == pytest.approx(12.0)
    assert state.effective_intensity("/lights/c") == pytest.approx(2.0)

    state.set_intensity("/lights/a", 5.0)
    state.set_exposure("/lights/a", 3.0)
    assert state.effective_intensity("/lights/a") == pytest.approx(40.0)


def test_solo_and_mute_precedence():
    state = LightMixerState([
        LightEntry("/lights/key", "key", "RectLight", intensity=4.0, exposure=1.0),
        LightEntry("/lights/fill", "fill", "RectLight", intensity=2.0, exposure=0.0),
        LightEntry("/lights/rim", "rim", "RectLight", intensity=1.0, exposure=2.0),
    ])

    # Baseline
    assert state.effective_intensity("/lights/key") == pytest.approx(8.0)
    assert state.effective_intensity("/lights/fill") == pytest.approx(2.0)
    assert state.effective_intensity("/lights/rim") == pytest.approx(4.0)

    # Mute suppresses only muted light
    assert state.toggle_mute("/lights/fill") is True
    assert state.effective_intensity("/lights/fill") == 0.0
    assert state.effective_intensity("/lights/key") == pytest.approx(8.0)

    # Solo suppresses non-soloed lights
    assert state.toggle_solo("/lights/rim") is True
    assert state.effective_intensity("/lights/key") == 0.0
    assert state.effective_intensity("/lights/fill") == 0.0
    assert state.effective_intensity("/lights/rim") == pytest.approx(4.0)

    # Muting a soloed light still yields 0.0
    assert state.toggle_mute("/lights/rim") is True
    assert state.effective_intensity("/lights/rim") == 0.0
    assert state.toggle_mute("/lights/rim") is False
    assert state.effective_intensity("/lights/rim") == pytest.approx(4.0)

    # Multiple soloed lights are active together
    assert state.toggle_solo("/lights/key") is True
    assert state.effective_intensity("/lights/key") == pytest.approx(8.0)
    assert state.effective_intensity("/lights/rim") == pytest.approx(4.0)
    assert state.effective_intensity("/lights/fill") == 0.0

    # Clearing solo restores unmuted lights; fill remains muted
    state.toggle_solo("/lights/key")
    state.toggle_solo("/lights/rim")
    assert state.effective_intensity("/lights/key") == pytest.approx(8.0)
    assert state.effective_intensity("/lights/rim") == pytest.approx(4.0)
    assert state.effective_intensity("/lights/fill") == 0.0


def test_apply_to_usd_edit_dict_and_error_handling():
    state = LightMixerState()
    state.load_from_stage(_sample_stage())
    state.set_color("/lights/env", (0.5, 0.75, 1.0))
    state.toggle_solo("/lights/key")

    edits = state.apply_to_usd_edit_dict()
    assert set(edits.keys()) == {"/lights/key", "/lights/fill", "/lights/env"}
    assert edits["/lights/key"]["inputs:intensity"] == pytest.approx(3.0)
    assert edits["/lights/key"]["inputs:exposure"] == pytest.approx(2.0)
    assert edits["/lights/key"]["cycles:lightgroup"] == "key_group"
    assert edits["/lights/key"]["cycles:solo"] is True
    assert edits["/lights/key"]["effective_intensity"] == pytest.approx(12.0)

    assert edits["/lights/env"]["inputs:color"] == (0.5, 0.75, 1.0)
    assert edits["/lights/env"]["effective_intensity"] == 0.0

    with pytest.raises(KeyError):
        state.effective_intensity("/lights/does_not_exist")


def test_light_mixer_pypanel_xml_valid():
    panel_path = REPO_ROOT / "houdini" / "python_panels" / "cycles_lightmixer.pypanel"
    assert panel_path.is_file()
    root = ET.parse(panel_path).getroot()
    assert root.tag == "pythonPanelDocument"

    interfaces = {iface.attrib["name"]: iface for iface in root.findall("interface")}
    assert "cycles_houdini_light_mixer" in interfaces

    iface = interfaces["cycles_houdini_light_mixer"]
    assert iface.attrib.get("label") == "Cycles Light Mixer"
    script_text = iface.findtext("script") or ""
    assert "onCreateInterface" in script_text
    assert "create_light_mixer_widget" in script_text


def test_discovery_uses_renderer_group_precedence_and_preserves_muted_base():
    entry = discover_lights_from_stage(_MockStage([_MockPrim("/key", "RectLight", {
        "inputs:karma:light:lpetag": "actual", "cycles:lightgroup": "legacy",
        "inputs:intensity": 0, "cycles:mixer:intensity": 7, "cycles:mute": True,
    })]))[0]
    assert entry.lightgroup == "actual"
    assert entry.intensity == 7
    assert entry.muted


@pytest.mark.parametrize("setter,value", [
    ("set_intensity", -1), ("set_intensity", float("nan")),
    ("set_exposure", float("inf")), ("set_exposure", 33),
    ("set_color", (-1, 0, 0)), ("set_color", (0, float("nan"), 0)),
])
def test_invalid_edits_do_not_replace_previous_value(setter, value):
    state = LightMixerState([LightEntry("/key", "key", "RectLight")])
    previous = state.apply_to_usd_edit_dict()
    with pytest.raises(ValueError):
        getattr(state, setter)("/key", value)
    assert state.apply_to_usd_edit_dict() == previous


def test_open_light_mixer_panel_graceful_without_hou():
    result = open_light_mixer_panel()
    assert isinstance(result, dict)
    assert result["opened"] is False
    assert result["interface"] == "cycles_houdini_light_mixer"
    assert result["status"] in {"unavailable", "error"}
