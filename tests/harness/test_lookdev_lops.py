# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
import sys
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "houdini" / "python3.11libs"))

from cycles_houdini.lookdev_lops import (  # noqa: E402
    DEFAULT_CRYPTOMATTE_SCOPE_PATH,
    DEFAULT_SUN_SKY_PRIM_PATH,
    DEFAULT_WORLD_PRIM_PATH,
    apply_cycles_cryptomatte,
    apply_cycles_sun_sky,
    apply_cycles_world,
    build_cryptomatte_render_vars,
    build_sun_sky_usd_attrs,
    build_world_usd_attrs,
)


class MockAttribute:
    def __init__(self, name: str, type_name: object):
        self.name = name
        self.type_name = type_name
        self.value = None

    def Set(self, value: object) -> None:
        self.value = value


class MockRelationship:
    def __init__(self, name: str):
        self.name = name
        self._targets: list[object] = []

    def GetTargets(self) -> list[object]:
        return list(self._targets)

    def SetTargets(self, targets: list[object]) -> None:
        self._targets = list(targets)


class MockPrim:
    def __init__(self, path: str, type_name: str):
        self.path = path
        self.type_name = type_name
        self.attrs: dict[str, MockAttribute] = {}
        self.rels: dict[str, MockRelationship] = {}

    def CreateAttribute(self, name: str, type_name: object) -> MockAttribute:
        attr = self.attrs.get(name)
        if attr is None:
            attr = MockAttribute(name, type_name)
            self.attrs[name] = attr
        return attr

    def CreateRelationship(self, name: str, custom: bool = False) -> MockRelationship:
        rel = self.rels.get(name)
        if rel is None:
            rel = MockRelationship(name)
            self.rels[name] = rel
        return rel

    def attr_values(self) -> dict[str, object]:
        return {name: attr.value for name, attr in self.attrs.items()}


class MockStage:
    def __init__(self):
        self.prims: dict[str, MockPrim] = {}

    def DefinePrim(self, path: str, type_name: str) -> MockPrim:
        prim = self.prims.get(path)
        if prim is None:
            prim = MockPrim(path, type_name)
            self.prims[path] = prim
        return prim

    def GetPrimAtPath(self, path: str) -> MockPrim | None:
        return self.prims.get(path)


def test_build_sun_sky_defaults():
    attrs = build_sun_sky_usd_attrs()
    assert attrs["cycles:sky:model"] == "nishita"
    assert attrs["cycles:sky:elevation"] == pytest.approx(35.0)
    assert attrs["cycles:sky:azimuth"] == pytest.approx(45.0)
    assert attrs["cycles:sky:intensity"] == pytest.approx(1.0)
    assert attrs["cycles:sky:air"] == pytest.approx(1.0)
    assert attrs["cycles:sky:dust"] == pytest.approx(1.0)
    assert attrs["cycles:sky:ozone"] == pytest.approx(1.0)
    assert attrs["cycles:fog:enabled"] is False
    assert attrs["cycles:fog:density"] == pytest.approx(0.01)
    assert attrs["cycles:fog:height"] == pytest.approx(20.0)
    assert attrs["cycles:fog:falloff"] == pytest.approx(0.1)
    assert attrs["cycles:fog:color"] == (0.75, 0.82, 0.9)


def test_build_sun_sky_clamping_and_validation():
    attrs = build_sun_sky_usd_attrs(
        elevation=120.0,
        azimuth=-30.0,
        intensity=-2.0,
        sun_size=-1.0,
        air=25.0,
        dust=-3.0,
        ozone=11.0,
        fog_enabled=True,
        fog_density=-0.5,
        fog_height=-10.0,
        fog_falloff=-1.0,
        fog_color=(-0.2, 0.5, 2.0),
    )
    assert attrs["cycles:sky:elevation"] == pytest.approx(90.0)
    assert attrs["cycles:sky:azimuth"] == pytest.approx(330.0)
    assert attrs["cycles:sky:intensity"] == pytest.approx(0.0)
    assert attrs["cycles:sky:sun_size"] == pytest.approx(0.0)
    assert attrs["cycles:sky:air"] == pytest.approx(10.0)
    assert attrs["cycles:sky:dust"] == pytest.approx(0.0)
    assert attrs["cycles:sky:ozone"] == pytest.approx(10.0)
    assert attrs["cycles:fog:enabled"] is True
    assert attrs["cycles:fog:density"] == pytest.approx(0.0)
    assert attrs["cycles:fog:height"] == pytest.approx(0.0)
    assert attrs["cycles:fog:falloff"] == pytest.approx(0.0)
    assert attrs["cycles:fog:color"] == (0.0, 0.5, 1.0)

    with pytest.raises(ValueError):
        build_sun_sky_usd_attrs(elevation=float("nan"))

    with pytest.raises(ValueError):
        build_sun_sky_usd_attrs(fog_color=(1.0, 0.5))  # type: ignore[arg-type]


def test_apply_cycles_sun_sky_mock_stage_without_and_with_fog():
    stage = MockStage()
    res = apply_cycles_sun_sky(stage, elevation=15.0, azimuth=180.0, intensity=2.5)
    assert res["prim_path"] == DEFAULT_SUN_SKY_PRIM_PATH
    assert res["fog_prim_path"] is None
    prim = stage.GetPrimAtPath(DEFAULT_SUN_SKY_PRIM_PATH)
    assert prim is not None
    assert prim.type_name == "DomeLight"
    values = prim.attr_values()
    assert values["cycles:sky:elevation"] == pytest.approx(15.0)
    assert values["cycles:sky:azimuth"] == pytest.approx(180.0)
    assert values["cycles:sky:intensity"] == pytest.approx(2.5)
    assert values["cycles:fog:enabled"] is False
    assert stage.GetPrimAtPath(f"{DEFAULT_SUN_SKY_PRIM_PATH}_fog") is None

    res_fog = apply_cycles_sun_sky(
        stage,
        prim_path="/lights/sunset_sky",
        fog_prim_path="/volumes/height_fog",
        fog_enabled=True,
        fog_density=0.05,
        fog_height=35.0,
        fog_falloff=0.2,
        fog_color=(0.8, 0.6, 0.5),
    )
    assert res_fog["prim_path"] == "/lights/sunset_sky"
    assert res_fog["fog_prim_path"] is None
    assert res_fog["fog_source_prim_path"] == "/lights/sunset_sky"
    fog_prim = stage.GetPrimAtPath("/volumes/height_fog")
    assert fog_prim is None
    fog_vals = stage.GetPrimAtPath("/lights/sunset_sky").attr_values()
    assert fog_vals["inputs:cycles:fog:enabled"] is True
    assert fog_vals["inputs:cycles:fog:density"] == pytest.approx(0.05)
    assert fog_vals["inputs:cycles:fog:height"] == pytest.approx(35.0)
    assert fog_vals["inputs:cycles:fog:falloff"] == pytest.approx(0.2)
    assert fog_vals["inputs:cycles:fog:color"] == (0.8, 0.6, 0.5)
    apply_cycles_sun_sky(stage, prim_path="/lights/sunset_sky", fog_enabled=False)
    assert stage.GetPrimAtPath("/lights/sunset_sky").attr_values()["inputs:cycles:fog:enabled"] is False


def test_build_world_defaults_and_clamping():
    defaults = build_world_usd_attrs()
    assert defaults["cycles:world:background_color"] == (0.05, 0.05, 0.05)
    assert defaults["cycles:world:strength"] == pytest.approx(1.0)
    assert defaults["cycles:world:texture_path"] == ""
    assert defaults["cycles:world:rotation"] == pytest.approx(0.0)
    assert defaults["cycles:world:volume_density"] == pytest.approx(0.0)

    clamped = build_world_usd_attrs(
        background_color=(-1.0, 0.25, 2.5),
        strength=-4.0,
        texture_path="  op:/obj/cop2net1/OUT  ",
        rotation=450.0,
        volume_density=-0.2,
    )
    assert clamped["cycles:world:background_color"] == (0.0, 0.25, 2.5)
    assert clamped["cycles:world:strength"] == pytest.approx(0.0)
    assert clamped["cycles:world:texture_path"] == "op:/obj/cop2net1/OUT"
    assert clamped["cycles:world:rotation"] == pytest.approx(90.0)
    assert clamped["cycles:world:volume_density"] == pytest.approx(0.0)

    with pytest.raises(ValueError):
        build_world_usd_attrs(strength=float("inf"))

    with pytest.raises(ValueError):
        build_world_usd_attrs(background_color=(0.1, 0.2))  # type: ignore[arg-type]


def test_apply_cycles_world_mock_stage():
    stage = MockStage()
    res = apply_cycles_world(
        stage,
        background_color=(0.1, 0.2, 0.3),
        strength=1.5,
        texture_path="C:/hdris/studio.exr",
        rotation=120.0,
        volume_density=0.02,
    )
    assert res["prim_path"] == DEFAULT_WORLD_PRIM_PATH
    prim = stage.GetPrimAtPath(DEFAULT_WORLD_PRIM_PATH)
    assert prim is not None
    assert prim.type_name == "DomeLight"
    values = prim.attr_values()
    assert values["cycles:world:background_color"] == (0.1, 0.2, 0.3)
    assert values["cycles:world:strength"] == pytest.approx(1.5)
    assert values["cycles:world:texture_path"] == "C:/hdris/studio.exr"
    assert values["cycles:world:rotation"] == pytest.approx(120.0)
    assert values["cycles:world:volume_density"] == pytest.approx(0.02)
    assert values["inputs:color"] == (0.1, 0.2, 0.3)
    assert values["inputs:intensity"] == pytest.approx(1.5)
    assert values["inputs:cycles:world:rotation"] == pytest.approx(120.0)
    assert values["inputs:cycles:lookdev:up_axis"] == "Y"
    apply_cycles_world(stage, texture_path="", volume_density=0.0)
    values = prim.attr_values()
    assert str(values["inputs:texture:file"]) in ("", "@@")
    assert values["inputs:cycles:world:volume_density"] == 0.0

    with pytest.raises(ValueError):
        apply_cycles_world(stage, prim_path="relative/path")


def test_real_usd_lookdev_light_inputs_and_legacy_cube_lifecycle():
    pxr = pytest.importorskip("pxr")
    from pxr import Sdf, Usd, UsdGeom, UsdLux

    stage = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(stage, "Z")
    UsdGeom.SetStageMetersPerUnit(stage, .01)
    cube = UsdGeom.Cube.Define(stage, f"{DEFAULT_SUN_SKY_PRIM_PATH}_fog").GetPrim()
    cube.CreateAttribute("cycles:fog:enabled", Sdf.ValueTypeNames.Bool).Set(True)
    apply_cycles_sun_sky(stage, fog_enabled=True)
    sun = stage.GetPrimAtPath(DEFAULT_SUN_SKY_PRIM_PATH)
    assert sun.HasAPI(UsdLux.LightAPI)
    assert sun.GetAttribute("inputs:cycles:sky:model").Get() == "nishita"
    assert sun.GetAttribute("inputs:cycles:lookdev:up_axis").Get() == "Z"
    assert sun.GetAttribute("inputs:cycles:lookdev:meters_per_unit").Get() == pytest.approx(.01)
    assert not cube.IsActive()
    apply_cycles_sun_sky(stage, fog_enabled=False)
    assert not sun.GetAttribute("inputs:cycles:fog:enabled").Get()
    apply_cycles_world(stage, texture_path="relative.exr", strength=2)
    world = stage.GetPrimAtPath(DEFAULT_WORLD_PRIM_PATH)
    assert UsdLux.DomeLight(world).GetTextureFileAttr().Get().path == "relative.exr"
    assert UsdLux.LightAPI(world).GetIntensityAttr().Get() == 2
    apply_cycles_world(stage, texture_path="", volume_density=0)
    assert not UsdLux.DomeLight(world).GetTextureFileAttr().Get().path


def test_build_cryptomatte_render_vars_and_clamping():
    specs = build_cryptomatte_render_vars(depth=2)
    names = [s["name"] for s in specs]
    assert names == [
        "cryptomatte_object",
        "cryptomatte_object01",
        "cryptomatte_material",
        "cryptomatte_material01",
        "cryptomatte_asset",
        "cryptomatte_asset01",
    ]
    assert all(s["data_type"] == "color4f" for s in specs)

    clamped_low = build_cryptomatte_render_vars(object_aov=True, material_aov=False, asset_aov=False, depth=0)
    assert [s["name"] for s in clamped_low] == ["cryptomatte_object"]

    clamped_high = build_cryptomatte_render_vars(object_aov=False, material_aov=True, asset_aov=False, depth=20)
    assert len(clamped_high) == 8
    assert clamped_high[0]["name"] == "cryptomatte_material"
    assert clamped_high[-1]["name"] == "cryptomatte_material07"


def test_apply_cycles_cryptomatte_mock_stage_and_product():
    stage = MockStage()
    product = stage.DefinePrim("/Render/Products/Main", "RenderProduct")
    product.CreateRelationship("orderedVars", False).SetTargets(["/Render/Vars/beauty"])

    res = apply_cycles_cryptomatte(
        stage,
        product_prim_path="/Render/Products/Main",
        object_aov=True,
        material_aov=True,
        asset_aov=False,
        depth=2,
    )
    assert res["scope_path"] == DEFAULT_CRYPTOMATTE_SCOPE_PATH
    assert res["product_prim_path"] == "/Render/Products/Main"
    assert len(res["render_var_paths"]) == 4

    first_var = stage.GetPrimAtPath(f"{DEFAULT_CRYPTOMATTE_SCOPE_PATH}/cryptomatte_object")
    assert first_var is not None
    assert first_var.type_name == "RenderVar"
    assert first_var.attr_values() == {
        "sourceName": "cryptomatte_object",
        "dataType": "color4f",
        "sourceType": "raw",
    }

    targets = product.rels["orderedVars"].GetTargets()
    assert targets[0] == "/Render/Vars/beauty"
    assert targets[1:] == res["render_var_paths"]
