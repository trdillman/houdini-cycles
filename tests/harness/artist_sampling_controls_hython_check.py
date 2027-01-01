# SPDX-License-Identifier: Apache-2.0
"""Run with hython: native artist sampling/denoising authoring and migration proof."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import runpy
import sys


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo-root', type=Path, required=True)
    parser.add_argument('--previous-bridge', type=Path, required=True)
    parser.add_argument('--out-dir', type=Path, required=True)
    args = parser.parse_args()
    import hou
    from pxr import Sdf
    repo = args.repo_root.resolve()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(repo/'houdini/python3.11libs'))
    from cycles_houdini import render_settings_bridge as bridge, render_setup, product_graph, render_target_graph
    assert bridge.CYCLES_RENDER_SETTINGS_CONTROLS_VERSION == '11'
    previous = load_module('previous_artist_bridge', args.previous_bridge)
    assert previous.CYCLES_RENDER_SETTINGS_CONTROLS_VERSION == '9'
    hou.hipFile.clear(suppress_save_prompt=True)
    otls = out/'otls'
    otls.mkdir(exist_ok=True)
    builder = runpy.run_path(str(repo/'tools/package/build_solaris_hdas.py'))
    builder['build_rendersettings_hda'](otls)
    library = otls/'lop_cycles_rendersettings.hda'
    hou.hda.installFile(str(library), force_use_assets=True)
    node = hou.node('/stage').createNode('cycles::rendersettings::1.0', 'sampling_asset')
    assert node.parm('cycles_material_override') is not None
    for enabled, training in ((False, 128), (True, 64), (True, 256), (False, 256)):
        node.parm('cycles_use_guiding').set(enabled)
        node.parm('cycles_guiding_training_samples').set(training)
        prim = node.stage().GetPrimAtPath(node.evalParm('primpath'))
        assert prim.GetAttribute('cycles:use_guiding').Get() == enabled
        assert prim.GetAttribute('cycles:guiding_training_samples').Get() == training
    for denoising, denoiser, disabled in ((False, 0, True), (True, 1, True), (True, 0, False)):
        node.parm('cycles_use_denoising').set(denoising)
        node.parm('cycles_denoiser').set(denoiser)
        node.updateParmStates()
        assert node.parm('cycles_denoising_temporal').isDisabled() == disabled
    node.parm('cycles_denoising_temporal').set(True)
    node.parm('cycles_denoising_history_id').set(7)
    node.parm('cycles_denoise_aovs').set('diffuse_direct KeyLPE')
    prim = node.stage().GetPrimAtPath(node.evalParm('primpath'))
    assert prim.GetAttribute('cycles:denoising_temporal').Get() is True
    assert prim.GetAttribute('cycles:denoising_history_id').Get() == 7
    assert list(prim.GetAttribute('cycles:denoise_aovs').Get()) == ['diffuse_direct', 'KeyLPE']
    render_rop = hou.node("/stage").createNode("usdrender_rop", "controls_render_rop")
    migrated = []
    for expression in (False, True):
        standard = hou.node('/stage').createNode('rendersettings', 'migrate_expression' if expression else 'migrate_mask')
        previous.install_cycles_render_settings_controls(standard, hou_module=hou)
        standard.parm('cycles_samples').set(73)
        standard.parm('cycles_device_control').set('set')
        standard.parm('cycles_device').set('CUDA+CPU')
        standard.parm('cycles_device_id_control').set('set')
        if expression:
            standard.parm('cycles_device').setExpression("'HIP'", language=hou.exprLanguage.Python)
            standard.parm('cycles_device_id').setExpression("'0,2'", language=hou.exprLanguage.Python)
        else:
            standard.parm('cycles_device_id').set('0,2')
        before_expression = standard.parm('cycles_device_id').expression() if expression else None
        bridge.install_cycles_render_settings_controls(standard, hou_module=hou)
        assert standard.parm('cycles_samples').eval() == 73
        assert standard.parm('cycles_device').evalAsString() == ('HIP' if expression else 'CUDA+CPU')
        assert standard.parm('cycles_device_id').evalAsString() == '0,2'
        assert 'HIP' in standard.parm('cycles_device').parmTemplate().menuItems()
        if expression:
            assert standard.parm('cycles_device_id').expression() == before_expression
            assert standard.parm('cycles_device').expression() == "'HIP'"
        values = {'use_guiding': True, 'guiding_training_samples': 96,
                  'denoising_temporal': True, 'denoising_history_id': 11,
                  'denoise_aovs': 'diffuse_direct KeyLPE'}
        # Public payload bridge must reach typed USD properties, not just spare knobs.
        result = bridge.apply_artist_render_settings(render_rop, {**values, "renderer": None, "frame_increment": None}, render_settings_node=standard)
        assert not result.missing and not result.unsupported, result.as_dict()
        prims = [p for p in standard.stage().Traverse() if p.GetAttribute('cycles:use_guiding').HasAuthoredValueOpinion()]
        assert len(prims) == 1
        prim = prims[0]
        assert prim.GetAttribute('cycles:use_guiding').Get() is True
        assert prim.GetAttribute('cycles:guiding_training_samples').Get() == 96
        assert prim.GetAttribute('cycles:denoising_temporal').Get() is True
        assert prim.GetAttribute('cycles:denoising_history_id').Get() == 11
        assert prim.GetAttribute('cycles:denoise_aovs').GetTypeName() == Sdf.ValueTypeNames.StringArray
        assert list(prim.GetAttribute('cycles:denoise_aovs').Get()) == ['diffuse_direct', 'KeyLPE']
        migrated.append((standard.path(), expression, before_expression))
    # Reproduce the complete persisted v10 control metadata, then upgrade in place.
    type_migration = hou.node('/stage').createNode('rendersettings', 'migrate_v10_array_type')
    bridge.install_cycles_render_settings_controls(type_migration, hou_module=hou)
    group = type_migration.parmTemplateGroup()
    template = group.find('cycles_denoise_aovs')
    tags = template.tags()
    tags['usdvaluetype'] = 'string'
    template.setTags(tags)
    group.replace('cycles_denoise_aovs', template)
    type_migration.setParmTemplateGroup(group)
    type_migration.setUserData(bridge.CYCLES_RENDER_SETTINGS_CONTROLS_MARKER, '10')
    type_migration.parm('cycles_samples').set(73)
    type_migration.parm('cycles_denoise_aovs_control').set('set')
    type_migration.parm('cycles_denoise_aovs').setExpression("'diffuse_direct KeyLPE'", language=hou.exprLanguage.Python)
    legacy_stage = type_migration.stage()
    legacy_prim = next(p for p in legacy_stage.Traverse() if p.GetAttribute('cycles:denoise_aovs').HasAuthoredValueOpinion())
    assert legacy_prim.GetAttribute('cycles:denoise_aovs').GetTypeName() == Sdf.ValueTypeNames.String
    bridge.install_cycles_render_settings_controls(type_migration, hou_module=hou)
    assert type_migration.parm('cycles_samples').eval() == 73
    assert type_migration.parm('cycles_denoise_aovs').expression() == "'diffuse_direct KeyLPE'"
    upgraded_stage = type_migration.stage()
    upgraded_prim = next(p for p in upgraded_stage.Traverse() if p.GetAttribute('cycles:denoise_aovs').HasAuthoredValueOpinion())
    assert upgraded_prim.GetAttribute('cycles:denoise_aovs').GetTypeName() == Sdf.ValueTypeNames.StringArray
    assert list(upgraded_prim.GetAttribute('cycles:denoise_aovs').Get()) == ['diffuse_direct', 'KeyLPE']
    # Real LOP composition: the standard bridge overrides the raw HDA on the same prim.
    composed = hou.node('/stage').createNode('rendersettings', 'composed_aov_lists')
    composed.setInput(0, node)
    bridge.install_cycles_render_settings_controls(composed, hou_module=hou)
    composed.parm('primpath').set(node.evalParm('primpath'))
    composed.parm('cycles_denoise_aovs_control').set('set')
    composed.parm('cycles_denoise_aovs').set('emission OtherLPE')
    composed_stage = composed.stage()
    composed_attr = composed_stage.GetPrimAtPath(node.evalParm('primpath')).GetAttribute('cycles:denoise_aovs')
    assert composed_attr.GetTypeName() == Sdf.ValueTypeNames.StringArray
    assert list(composed_attr.Get()) == ['emission', 'OtherLPE']
    assert not composed.errors(), composed.errors()
    assert not composed.warnings(), composed.warnings()
    setup_result = render_setup.build_cycles_render_setup_hda(otls/'lop_cycles_render_setup.hda', hou_module=hou)
    setup = hou.node(setup_result['node_path'])
    internal = hou.node(setup_result['render_settings_path'])
    for name, value in values.items():
        parm = 'cycles_' + name
        setup.parm(parm).set(value)
        assert internal.parm(parm).eval() == value
    prims = [p for p in internal.stage().Traverse() if p.GetAttribute('cycles:use_guiding').HasAuthoredValueOpinion()]
    assert len(prims) == 1
    assert prims[0].GetAttribute('cycles:guiding_training_samples').Get() == 96
    assert prims[0].GetAttribute('cycles:denoising_history_id').Get() == 11
    forwarded = product_graph._legacy_public_settings(setup, bridge.RenderSettings()).to_mapping()
    for name, value in values.items():
        assert forwarded[name] == value, (name, forwarded[name], value)
    graph_library = otls/'cycles_render_target_graph.hda'
    render_target_graph.build_render_target_graph_hdas(graph_library, hou_module=hou)
    render_target_graph.package_hda_path = lambda: graph_library
    target = render_target_graph.create_render_target_graph(hou_module=hou)
    render_target_graph.apply_render_target_settings(target, bridge.RenderSettings.from_mapping(values).validate())
    roundtrip = render_target_graph.read_render_target_settings(target).to_mapping()
    for name, value in values.items():
        assert roundtrip[name] == value, (name, roundtrip[name], value)
    for invalid in ({'guiding_training_samples': 0}, {'denoising_history_id': -1},
                    {'use_guiding': 'true'}, {'denoising_temporal': 1}):
        try:
            bridge.RenderSettings.from_mapping(invalid).validate()
        except ValueError:
            pass
        else:
            raise AssertionError(('invalid value accepted', invalid))
    target_path = target.path()
    scene = out/'artist_sampling_controls.hip'
    hou.hipFile.save(str(scene))
    hou.hipFile.load(str(scene), suppress_save_prompt=True, ignore_load_warnings=True)
    for path, expression, before_expression in migrated:
        standard = hou.node(path)
        assert standard.parm('cycles_samples').eval() == 73
        assert standard.parm('cycles_device').evalAsString() == ('HIP' if expression else 'CUDA+CPU')
        assert standard.parm('cycles_device_id').evalAsString() == '0,2'
        if expression:
            assert standard.parm('cycles_device_id').expression() == before_expression
            assert standard.parm('cycles_device').expression() == "'HIP'"
        assert standard.parm('cycles_guiding_training_samples').eval() == 96
        assert standard.parm('cycles_denoising_history_id').eval() == 11
    roundtrip = render_target_graph.read_render_target_settings(hou.node(target_path)).to_mapping()
    for name, value in values.items():
        assert roundtrip[name] == value
    source_paths = [repo/'tools/package/build_solaris_hdas.py'] + [repo/'houdini/python3.11libs/cycles_houdini'/name
        for name in ('render_settings_bridge.py', 'render_setup.py', 'product_graph.py', 'render_target_graph.py')]
    receipt = {'source_sha256': {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in source_paths},
               'previous_bridge_sha256': hashlib.sha256(args.previous_bridge.read_bytes()).hexdigest(),
               'houdini_version' : hou.applicationVersionString(), 'previous_version': '9', 'new_version': '11',
               'hda_guiding_cook_roundtrips': 4, 'typed_temporal_and_aov_authoring': True, 'composed_string_array': True, 'v10_type_migration_preserved_expression': True, 'temporal_disabled_without_optix_denoising': True,
               'render_setup_forwarding': True, 'product_graph_forwarding': True,
               'render_target_graph_roundtrip': True, 'invalid_controls_rejected': 4,
               'saved_device_mask_and_expression_preserved': True, 'hip_save_reopen': True,
               'preserved_material_override': True, 'hda_sha256': hashlib.sha256(library.read_bytes()).hexdigest(),
               'proof_scope': 'native artist controls and USD authoring; no renderer guiding or temporal image proof'}
    (out/'native_receipt.json').write_text(json.dumps(receipt, indent=2)+'\n')
    print(json.dumps(receipt))


if __name__ == '__main__':
    main()


