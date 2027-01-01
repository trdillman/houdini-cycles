# SPDX-License-Identifier: Apache-2.0
"""Houdini's public shader-translator discovery entry point for Cycles."""
from cycles_houdini.usd_shader_translator import CyclesShaderTranslator


def usdShaderTranslator():
    return CyclesShaderTranslator()
