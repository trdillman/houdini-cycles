#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""CPU causal check: splats behind a camera-visible area light do not affect it."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
from gate2_causal_ablations import make_env, write_scene
from gsplat_gate_support import oiio_diff_metrics, oiio_stats, render
from gsplat_peel_ablation import scene


def variant(with_splats: bool) -> str:
    text = scene(True, 256)
    if not with_splats:
        begin = text.index('    def Points "Splats"')
        end = text.index('    def DomeLight "Black"', begin)
        text = text[:begin] + text[end:]
    return text.replace('    def DomeLight "Black"', '''    def RectLight "Foreground" {
        float inputs:width = 4
        float inputs:height = 4
        float inputs:intensity = 10
        color3f inputs:color = (0.1, 0.8, 0.1)
        float3 xformOp:rotateXYZ = (0, 180, 0)
        double3 xformOp:translate = (0, 0, 1)
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateXYZ"]
    }
    def DomeLight "Black"''')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package-dir', required=True, type=Path)
    parser.add_argument('--out-dir', required=True, type=Path)
    parser.add_argument('--device', choices=('CPU', 'CUDA', 'OPTIX'), default='CPU')
    args = parser.parse_args(); out = args.out_dir.resolve(); out.mkdir(parents=True, exist_ok=True)
    from native_gate_artifacts import renderer_binary_hashes
    identity = renderer_binary_hashes(args.package_dir)
    results = {}
    with tempfile.TemporaryDirectory(prefix='hc_peel_light_') as tmp:
        env = make_env(args.package_dir, Path(tmp), device=args.device)
        for label, enabled in (('control', False), ('splats_behind', True)):
            usd = write_scene(out / f'{label}.usda', variant(enabled).replace('cycles:device_type = "CPU"', f'cycles:device_type = "{args.device}"'))
            ok, _, error = render(usd, out / f'{label}.exr', env, res=(96,96), use_gpu=args.device != 'CPU',
                                  extra_args=['-s','/Render/Settings'], log_path=out / f'{label}.log')
            results[label] = {'rendered': ok, 'error': error,
                              'command': json.loads((out / f'{label}.log.command.json').read_text())}
        if all(v['rendered'] for v in results.values()):
            results['difference'] = oiio_diff_metrics(out / 'control.exr', out / 'splats_behind.exr')
            results['center'] = oiio_stats(out / 'control.exr', '8x8+44+44')
    center = results.get('center', {}).get('mean', [])
    diff = results.get('difference', {})
    passed = bool(identity and len(center)>=3 and center[1] > 0.01 and diff.get('rms_reported') and diff.get('rms_error', 1) < 0.002)
    receipt = {'pass':passed, 'device_requested': args.device, 'plugin_sha256':identity, 'results':results}
    (out / 'gsplat_peel_light_receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
    print(json.dumps(receipt,indent=2)); return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
