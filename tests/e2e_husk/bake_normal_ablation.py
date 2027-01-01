#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""CPU self-bake, selected-to-active and invalid-source causal acceptance."""
from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from pathlib import Path

from gate2_causal_ablations import make_env, oiio_diff_metrics, oiio_stats, render, write_scene


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--package-dir', type=Path, required=True)
    parser.add_argument('--out-dir', type=Path, required=True)
    args = parser.parse_args()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    template = (Path(__file__).resolve().parents[1] / 'usd_scenes/bake/normal_projection.usda').read_text()
    dlls = list(args.package_dir.rglob('hdCycles.dll'))
    identity = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in dlls}
    source_setting = 'custom string cycles:bake:sources = "/World/Source"'
    variants = {
        'self': template.replace(source_setting, 'custom string cycles:bake:sources = ""'),
        'projected': template,
        'invalid': template.replace(source_setting, 'custom string cycles:bake:sources = "/World/Missing"'),
    }
    results = {}
    with tempfile.TemporaryDirectory(prefix='hc_bake_') as tmp:
        env = make_env(args.package_dir, Path(tmp))
        env['CYCLES_DEVICE'] = 'CPU'
        for label, body in variants.items():
            usd = write_scene(out / f'{label}.usda', body)
            exr = out / f'{label}.exr'
            ok, ms, error = render(usd, exr, env, res=(64, 64), use_gpu=False,
                                   extra_args=['-s', '/Render/Settings'],
                                   log_path=out / f'{label}.log')
            results[label] = {'rendered': ok, 'elapsed_ms': ms, 'error': error}
            if ok:
                results[label]['center'] = oiio_stats(exr, '8x8+28+28')
        if results['self']['rendered'] and results['projected']['rendered']:
            results['difference'] = oiio_diff_metrics(out / 'self.exr', out / 'projected.exr')
    self_mean = results['self'].get('center', {}).get('mean', [])
    source_mean = results['projected'].get('center', {}).get('mean', [])
    diff = results.get('difference', {})
    # The target is a flat +Z plane with +U along X; tangent-space normal is (0.5, 0.5, 1).
    self_ok = len(self_mean) >= 3 and all(abs(a-b) < 0.08 for a, b in zip(self_mean, (0.5, 0.5, 1.0)))
    # The tilted source produces a different X normal while remaining nearly +Z.
    source_ok = len(source_mean) >= 3 and source_mean[0] < 0.48 and source_mean[2] > 0.9
    invalid_log = (out / 'invalid.log').read_text(encoding='utf-8', errors='replace')
    invalid_rejected = (not results['invalid']['rendered'] and
                        'Cycles bake target or UV snapshot is unavailable' in invalid_log)
    passed = bool(identity and self_ok and source_ok and diff.get('rms_reported') and
                  diff.get('rms_error', 0) > 0.01 and invalid_rejected)
    receipt = {'pass': passed, 'device_requested': 'CPU', 'plugin_sha256': identity,
               'self_normal_ok': self_ok, 'projected_normal_ok': source_ok,
               'invalid_source_rejected': invalid_rejected, 'results': results}
    (out / 'bake_normal_receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(receipt, indent=2))
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
