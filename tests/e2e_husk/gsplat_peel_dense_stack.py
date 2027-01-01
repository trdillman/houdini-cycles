#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verify peeling reaches an emitting splat behind more than 64 full batches."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
from gate2_causal_ablations import make_env, write_scene
from gsplat_gate_support import oiio_diff_metrics, render
from gsplat_peel_ablation import scene


def variant(count: int, bright: bool) -> str:
    # Each front splat has alpha just above the engine's 1/255 collection floor.
    # A very bright rear splat makes the tiny remaining transmittance measurable.
    text = scene(True, 256).replace('float horizontalAperture = 24',
                                    'token projection = "orthographic"\n        float horizontalAperture = 2\n        float verticalAperture = 2')
    points = ', '.join(f'(0, 0, {0.9 - 1.8*i/count:.9f})' for i in range(count))
    scales = ', '.join(['(2, 2, 0.001)'] * count)
    quats = ', '.join(['(1, 0, 0, 0)'] * count)
    opacity = ', '.join(['0.004'] * (count-1) + ['0.99'])
    black = '(-1.77245385, -1.77245385, -1.77245385)'
    rear = '(3544905, -1.77245385, -1.77245385)' if bright else black
    coeffs = ', '.join([black] * (count-1) + [rear])
    substitutions = {
        '[(0, 0, 0.3), (0, 0, -0.3)]':f'[{points}]',
        '[(0.8, 0.8, 0.15), (0.8, 0.8, 0.15)]':f'[{scales}]',
        '[(1, 0, 0, 0), (1, 0, 0, 0)]':f'[{quats}]',
        '[0.5, 0.5]':f'[{opacity}]',
        '[(1.77245, -1.77245, -1.77245), (-1.77245, -1.77245, 1.77245)]':f'[{coeffs}]',
    }
    for old, new in substitutions.items():
        if old not in text: raise RuntimeError('source fixture changed: '+old)
        text = text.replace(old, new, 1)
    return text.replace('custom bool cycles:integrator:use_gsplat_peeling = true',
                        'custom bool cycles:integrator:use_gsplat_peeling = true\n        custom float cycles:integrator:gsplat_peel_transmittance_min = 0')


def main() -> int:
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--package-dir',type=Path,required=True);ap.add_argument('--out-dir',type=Path,required=True)
    ap.add_argument('--device',choices=('CPU','CUDA','OPTIX'),default='CPU')
    args=ap.parse_args();out=args.out_dir.resolve();out.mkdir(parents=True,exist_ok=True)
    count=4200 if args.device=='CPU' else 1600
    from native_gate_artifacts import renderer_binary_hashes
    identity = renderer_binary_hashes(args.package_dir)
    results={}
    with tempfile.TemporaryDirectory(prefix='hc_peel_stack_') as tmp:
        env=make_env(args.package_dir,Path(tmp),device=args.device)
        for label,bright in (('control',False),('rear_bright',True)):
            usd=write_scene(out/f'{label}.usda',variant(count,bright))
            text=usd.read_text().replace('cycles:device_type = "CPU"',f'cycles:device_type = "{args.device}"')
            usd.write_text(text)
            ok,_,error=render(usd,out/f'{label}.exr',env,res=(32,32),use_gpu=args.device!='CPU',
                              extra_args=['-s','/Render/Settings'],log_path=out/f'{label}.log')
            log_text=(out/f'{label}.log').read_text(errors='replace') if (out/f'{label}.log').exists() else ''
            active=f'HDCYCLES_ACTIVE_RENDER backend={args.device} ' in log_text
            results[label]={'rendered':ok, 'active_backend_verified':active, 'error':error,
                            'command':json.loads((out/f'{label}.log.command.json').read_text())}
        if all(item['rendered'] and item['active_backend_verified'] for item in results.values()):
            results['difference']=oiio_diff_metrics(out/'control.exr',out/'rear_bright.exr')
    diff=results.get('difference',{})
    passed=bool(identity and diff.get('rms_reported') and diff.get('rms_error',0)>0.00001)
    receipt={'pass':passed,'device_requested':args.device,'stack_count':count,'front_opacity':0.004,'camera_projection':'orthographic', 'horizontal_aperture':2, 'plugin_sha256':identity,'results':results}
    (out/'gsplat_peel_stack_receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
    print(json.dumps(receipt,indent=2));return 0 if passed else 1


if __name__=='__main__':
    raise SystemExit(main())
