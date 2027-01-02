# SPDX-License-Identifier: Apache-2.0
"""Preserve Cycles ramp interpolation using Houdini's HUSD extension API.

Only Cycles nodes use this translator. All shader, connection, closure and
non-ramp parameter authoring remains in Houdini's standard translator.
"""
import hou
from husd import shadertranslator, shaderutils
from pxr import Sdf, UsdShade


class CyclesRampParmTranslator(shadertranslator.RampParmTranslator):
    def createBasisAttrib(self, usd_shader):
        return shaderutils.createUsdInputAttrib(
            usd_shader, self.basisAttribName(), Sdf.ValueTypeNames.TokenArray
        )

    def rampBasisValue(self, ramp_val):
        names = {
            hou.rampBasis.Constant: "constant",
            hou.rampBasis.Linear: "linear",
            hou.rampBasis.CatmullRom: "catmull-rom",
            hou.rampBasis.MonotoneCubic: "monotonecubic",
            hou.rampBasis.Bezier: "bezier",
            hou.rampBasis.BSpline: "bspline",
            hou.rampBasis.Hermite: "hermite",
        }
        try:
            return [names[basis] for basis in ramp_val.basis()]
        except KeyError as error:
            raise ValueError(f"Unsupported Cycles ramp interpolation: {error}") from error

    def setCustomDataOnAttrib(self, usd_attrib):
        shaderutils.usdSetRampComponentsInfoOnAttrib(
            usd_attrib,
            UsdShade.Tokens.inputs + self.attribName(),
            True,
            UsdShade.Tokens.inputs + self.basisAttribName(),
            UsdShade.Tokens.inputs + self.keysAttribName(),
            UsdShade.Tokens.inputs + self.valuesAttribName(),
        )


class CyclesShaderTranslatorHelper(shadertranslator.ShaderTranslatorHelper):
    def rampParameterTranslator(self, parm_tuple):
        if parm_tuple.node().type().name().startswith("cycles::"):
            return CyclesRampParmTranslator(parm_tuple)
        return super().rampParameterTranslator(parm_tuple)


class CyclesShaderTranslator(shadertranslator.ShaderTranslator):
    def matchesRenderMask(self, render_mask):
        return render_mask == "cycles"

    def shaderTranslatorHelper(
        self, translator_id, usd_stage, usd_material_path, usd_time_code
    ):
        return CyclesShaderTranslatorHelper(
            translator_id, usd_stage, usd_material_path, usd_time_code
        )
