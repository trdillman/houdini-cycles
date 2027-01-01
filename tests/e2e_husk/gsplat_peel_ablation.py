#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""CPU proof of depth peeling against stochastic splats and sample count."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
from gate2_causal_ablations import make_env, write_scene
from gsplat_gate_support import oiio_diff_metrics, oiio_stats, render


def scene(peeling: bool, samples: int) -> str:
    flag = 'true' if peeling else 'false'
    return f'''#usda 1.0
(
    defaultPrim = "World"
    renderSettingsPrimPath = "/Render/Settings"
)
def Xform "World" {{
    def Camera "Camera" {{
        float focalLength = 35
        float horizontalAperture = 24
        double shutter:open = 0
        double shutter:close = 0
        double3 xformOp:translate = (0, 0, 5)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}
    def Points "Splats" {{
        point3f[] points = [(0, 0, 0.3), (0, 0, -0.3)]
        bool primvars:cycles:gaussian_splats = true (interpolation = "constant")
        vector3f[] primvars:scales = [(0.8, 0.8, 0.15), (0.8, 0.8, 0.15)] (interpolation = "vertex")
        quatf[] primvars:orientations = [(1, 0, 0, 0), (1, 0, 0, 0)] (interpolation = "vertex")
        float[] primvars:opacities = [0.5, 0.5] (interpolation = "vertex")
        int primvars:radiance:sphericalHarmonicsDegree = 0 (interpolation = "constant")
        vector3f[] primvars:radiance:sphericalHarmonicsCoefficients = [(1.77245, -1.77245, -1.77245), (-1.77245, -1.77245, 1.77245)] (interpolation = "vertex")
    }}
    def DomeLight "Black" {{
        float inputs:intensity = 0
    }}
}}
def Scope "Render" {{
    def RenderSettings "Settings" {{
        rel camera = </World/Camera>
        custom int cycles:samples = {samples}
        custom token cycles:device_type = "CPU"
        custom bool cycles:use_denoising = false
        custom bool cycles:integrator:use_gsplat_peeling = {flag}
    }}
}}
'''


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package-dir', type=Path, required=True)
    parser.add_argument('--out-dir', type=Path, required=True)
    parser.add_argument('--device', choices=('CPU', 'CUDA', 'OPTIX'), default='CPU')
    args = parser.parse_args()
    out = args.out_dir.resolve(); out.mkdir(parents=True, exist_ok=True)
    from native_gate_artifacts import renderer_binary_hashes
    identity = renderer_binary_hashes(args.package_dir)
    results = {}
    with tempfile.TemporaryDirectory(prefix='hc_peel_') as tmp:
        env = make_env(args.package_dir, Path(tmp), device=args.device)
        for label, enabled, samples in (('peel_low', True, 16), ('peel_high', True, 256), ('stochastic', False, 256)):
            usd = write_scene(out / f'{label}.usda', scene(enabled, samples).replace('cycles:device_type = "CPU"', f'cycles:device_type = "{args.device}"'))
            image = out / f'{label}.exr'
            ok, _, error = render(usd, image, env, res=(96, 96), use_gpu=args.device != 'CPU',
                                  extra_args=['-s', '/Render/Settings'], log_path=out / f'{label}.log')
            results[label] = {'rendered': ok, 'error': error,
                              'command': json.loads((out / f'{label}.log.command.json').read_text())}
            if ok: results[label]['center'] = oiio_stats(image, '8x8+44+44')
        if all(r['rendered'] for r in results.values()):
            results['on_off'] = oiio_diff_metrics(out / 'peel_high.exr', out / 'stochastic.exr')
            results['sampling'] = oiio_diff_metrics(out / 'peel_low.exr', out / 'peel_high.exr')
    center = results['peel_high'].get('center', {}).get('mean', [])
    # Two 50%-opaque splats over black, red in front of blue: encoded
    # compositing yields red-dominant, nonzero blue in the center.
    center_ok = len(center) >= 3 and center[0] > center[2] > 0.01 and center[1] < 0.02
    onoff = results.get('on_off', {}); sampling = results.get('sampling', {})
    passed = bool(identity and center_ok and onoff.get('rms_reported') and onoff.get('rms_error', 0) > 0.002 and
                  sampling.get('rms_reported') and sampling.get('rms_error', 1) < 0.04)
    receipt = {'pass': passed, 'device_requested': args.device, 'plugin_sha256': identity,
               'center_ok': center_ok, 'results': results}
    (out / 'gsplat_peel_receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(receipt, indent=2))
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
