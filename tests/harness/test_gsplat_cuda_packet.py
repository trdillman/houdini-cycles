# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
from types import SimpleNamespace

import run_parity_gates as runner


def test_cuda_packet_dispatches_all_real_cuda_splat_witnesses(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, 'houdini_executable', lambda name: '/hfs/bin/' + name)
    monkeypatch.setattr(runner, 'materialx_execution_budget', lambda *_: {'per_render_seconds': 300, 'timeout_seconds': 3600})
    args = SimpleNamespace(package_dir=tmp_path / 'package', out_dir=tmp_path / 'out',
        gallery_assets=tmp_path / 'assets', catalog=tmp_path / 'catalog',
        materialx_corpus_dir=tmp_path / 'corpus', aces_config=tmp_path / 'aces',
        hfs=tmp_path / 'hfs', backend='CUDA')
    entries = runner.command_plan(args, 'windows', Path('renderer'), Path('verifier'), Path('generator'), '1' * 40)
    entries = {entry['name']: entry for entry in entries}
    for name in ('splats_CUDA', 'splats_peel_CUDA', 'splats_light_occlusion_CUDA',
                 'splats_motion_edges_CUDA', 'splats_dense_CUDA'):
        command = entries[name]['command']
        assert command[command.index('--device') + 1] == 'CUDA'
    command = entries['lightgroups_GPU']['command']
    assert command[command.index('--kind') + 1] == 'all'
    assert command[command.index('--device') + 1] == 'CUDA'
