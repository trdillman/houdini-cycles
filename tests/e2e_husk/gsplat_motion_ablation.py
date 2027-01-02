#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""CPU causal renders for each Gaussian-splat motion channel and displayColor."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
from gate2_causal_ablations import make_env, write_scene
from gsplat_gate_support import oiio_diff_metrics, render


def scene(channel: str, enabled: bool) -> str:
    samples = {
        'position': ('point3f[] points', '[(-0.8, 0, 0)]', '[(0, 0, 0)]', '[(0.8, 0, 0)]'),
        'scale': ('vector3f[] primvars:scales', '[(0.55, 0.12, 0.1)]', '[(0.34, 0.34, 0.1)]', '[(0.12, 0.55, 0.1)]'),
        'rotation': ('quatf[] primvars:orientations', '[(0.9238795, 0, 0, -0.3826834)]', '[(1, 0, 0, 0)]', '[(0.9238795, 0, 0, 0.3826834)]'),
        'opacity': ('float[] primvars:opacities', '[0.1]', '[0.9]', '[0.1]'),
        'radiance': ('vector3f[] primvars:radiance:sphericalHarmonicsCoefficients', '[(1.4, -1, -1)]', '[(-1, -1, 1.4)]', '[(1.4, -1, -1)]'),
    }
    lines = []
    for name, (decl, left, middle, right) in samples.items():
        if name == channel and enabled:
            value = f'.timeSamples = {{ 0: {left}, 1: {middle}, 2: {right} }}'
        else:
            value = f' = {middle}'
        lines.append(f'        {decl}{value}')
    if channel == 'displayColor':
        lines = [line for line in lines if 'sphericalHarmonicsCoefficients' not in line]
        color = '(0.9, 0.05, 0.05)' if enabled else '(0.05, 0.05, 0.9)'
        lines.append(f'        color3f[] primvars:displayColor = [{color}] (interpolation = "constant")')
    attrs = '\n'.join(lines)
    return f'''#usda 1.0
(
    defaultPrim = "World"
    startTimeCode = 0
    endTimeCode = 2
    renderSettingsPrimPath = "/Render/Settings"
)
def Xform "World" {{
    def Camera "Camera" {{
        float focalLength = 35
        float horizontalAperture = 24
        double shutter:open = -0.5
        double shutter:close = 0.5
        double3 xformOp:translate = (0, 0, 5)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}
    def Points "Splats" {{
        bool primvars:cycles:gaussian_splats = true (interpolation = "constant")
        int primvars:radiance:sphericalHarmonicsDegree = 0 (interpolation = "constant")
{attrs}
    }}
}}
def Scope "Render" {{
    def RenderSettings "Settings" {{
        rel camera = </World/Camera>
        custom int cycles:samples = 512
        custom token cycles:device_type = "CPU"
        custom bool cycles:use_denoising = false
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
    results = []
    with tempfile.TemporaryDirectory(prefix='hc_gsplat_motion_') as tmp:
        env = make_env(args.package_dir, Path(tmp), device=args.device)
        for channel in ('position', 'scale', 'rotation', 'opacity', 'radiance', 'displayColor'):
            images, errors, commands = [], [], {}
            for enabled in (False, True):
                label = 'animated' if enabled else 'control'
                usd = write_scene(out / f'{channel}_{label}.usda', scene(channel, enabled).replace('cycles:device_type = "CPU"', f'cycles:device_type = "{args.device}"'))
                image = out / f'{channel}_{label}.exr'
                ok, _, error = render(usd, image, env, res=(96, 96), use_gpu=args.device != 'CPU',
                                      extra_args=['-f', '1', '-s', '/Render/Settings'],
                                      log_path=out / f'{channel}_{label}.log')
                images.append(image); errors.append('' if ok else error)
                commands[label] = json.loads((out / f'{channel}_{label}.log.command.json').read_text())
            diff = oiio_diff_metrics(*images) if not any(errors) else {}
            disabled_diff = {}
            if channel != 'displayColor' and not any(errors):
                # The very same animated scene with motion blur disabled must match
                # the static center sample; otherwise the ON difference is not causal.
                disabled_image = out / f'{channel}_motion_disabled.exr'
                ok, _, error = render(out / f'{channel}_animated.usda', disabled_image, env,
                                      res=(96, 96), use_gpu=args.device != 'CPU',
                                      extra_args=['-f', '1', '-s', '/Render/Settings', '--disable-motionblur'],
                                      log_path=out / f'{channel}_motion_disabled.log')
                if ok:
                    disabled_diff = oiio_diff_metrics(images[0], disabled_image)
                else:
                    errors.append(error or 'motion-disabled render failed')
                commands['motion_disabled'] = json.loads((out / f'{channel}_motion_disabled.log.command.json').read_text())
            causal = (channel == 'displayColor' or
                      (disabled_diff.get('rms_reported') and disabled_diff.get('rms_error', 1) < 0.002))
            passed = bool(not any(errors) and causal and diff.get('rms_reported') and
                          diff.get('rms_error', 0) > 0.002)
            results.append({'channel': channel, 'pass': passed, 'errors': errors,
                            'commands': commands,
                            'difference': diff, 'motion_disabled_difference': disabled_diff})
    receipt = {'device_requested': args.device, 'plugin_sha256': identity, 'checks': results}
    (out / 'gsplat_motion_receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(receipt, indent=2))
    return 0 if identity and all(result['pass'] for result in results) else 1


if __name__ == '__main__':
    raise SystemExit(main())
