#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Render each Hydra implicit primitive against a hidden-geometry control on CPU."""
from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from pathlib import Path

from gate2_causal_ablations import make_env, oiio_diff_metrics, render, write_scene


def scene(kind: str, visible: bool) -> str:
    visibility = "inherited" if visible else "invisible"
    orientation = ('float3 xformOp:rotateXYZ = (90, 0, 0)\n'
                   '        uniform token[] xformOpOrder = ["xformOp:rotateXYZ"]') if kind == 'Plane' else ''
    return f'''#usda 1.0
(
    defaultPrim = "World"
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/settings"
)
def Xform "World" {{
    def Camera "Camera" {{
        float focalLength = 35
        float horizontalAperture = 24
        double3 xformOp:translate = (0, 0, 6)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}
    def {kind} "Shape" (prepend apiSchemas = ["MaterialBindingAPI"]) {{
        token visibility = "{visibility}"
        {orientation}
        rel material:binding = </World/Looks/Mat>
    }}
    def Scope "Looks" {{
        def Material "Mat" {{
            token outputs:surface.connect = </World/Looks/Mat/Preview.outputs:surface>
            def Shader "Preview" {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:emissiveColor = (1, 0.2, 0.1)
                token outputs:surface
            }}
        }}
    }}
}}
def Scope "Render" {{
    def RenderSettings "settings" {{
        rel camera = </World/Camera>
    }}
}}
'''


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--package-dir', type=Path, required=True)
    parser.add_argument('--out-dir', type=Path, required=True)
    args = parser.parse_args()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    dlls = list(args.package_dir.rglob('hdCycles.dll'))
    identity = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in dlls}
    results = []
    with tempfile.TemporaryDirectory(prefix='hc_implicit_') as tmp:
        env = make_env(args.package_dir, Path(tmp))
        env['CYCLES_DEVICE'] = 'CPU'
        for kind in ('Sphere', 'Cube', 'Cone', 'Cylinder', 'Capsule', 'Plane'):
            images, errors = [], []
            for visible in (True, False):
                label = 'visible' if visible else 'hidden'
                usd = write_scene(out / f'{kind}_{label}.usda', scene(kind, visible))
                exr = out / f'{kind}_{label}.exr'
                ok, _, error = render(usd, exr, env, use_gpu=False,
                                      extra_args=['-s', '/Render/settings'],
                                      log_path=out / f'{kind}_{label}.log')
                images.append(exr)
                errors.append('' if ok else error)
            metrics = oiio_diff_metrics(*images) if not any(errors) else {}
            passed = bool(metrics.get('rms_reported')) and metrics.get('rms_error', 0) > 0.005
            results.append({'shape': kind, 'pass': passed, 'errors': errors, 'metrics': metrics})
    receipt = {'device_requested': 'CPU', 'plugin_sha256': identity, 'checks': results}
    (out / 'implicit_geometry_receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(receipt, indent=2))
    return 0 if identity and all(r['pass'] for r in results) else 1


if __name__ == '__main__':
    raise SystemExit(main())
