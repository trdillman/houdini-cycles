#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Owned-process render and actual backend attestation for splat gates."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

from gate2_causal_ablations import HUSK_EXE, OIIO_EXE
from runtime_command import run_logged_command


def render(scene, out_exr, env, res=(160, 90), extra_args=None, use_gpu=True, *, log_path):
    requested = env['CYCLES_DEVICE']
    if requested not in ('CPU', 'CUDA', 'OPTIX') or use_gpu != (requested != 'CPU'):
        raise ValueError('Splat backend and GPU invocation disagree')
    out_exr.parent.mkdir(parents=True, exist_ok=True)
    if out_exr.exists():
        out_exr.unlink()
    command = [HUSK_EXE, '-R', 'HdCyclesPlugin']
    if use_gpu:
        command.append('--gpu')
    command += ['-r', str(res[0]), str(res[1]), '-o', str(out_exr)]
    command += list(extra_args or []) + [str(scene)]
    run_env = env.copy()
    run_env['CYCLES_USE_OSL'] = '0'
    run = run_logged_command(command, log_path, timeout=120, env=run_env).receipt()
    text = Path(log_path).read_text(encoding='utf-8', errors='replace')
    active = re.findall(r'HDCYCLES_ACTIVE_RENDER backend=(\w+) shading=(\w+)', text)
    attested = bool(active and all(item == (requested, 'SVM') for item in active))
    run['device_requested'] = requested
    run['active_render'] = active
    run['active_backend_verified'] = attested
    Path(str(log_path) + '.command.json').write_text(json.dumps(run, indent=2) + '\n', encoding='utf-8')
    passed = (run['returncode'] == 0 and not run['timed_out'] and not run['cleanup']['errors']
              and out_exr.is_file() and attested)
    return passed, run['elapsed_seconds'] * 1000, '' if passed else 'render, cleanup, or active backend attestation failed'


def _oiio(command, log, accepted=(0,)):
    run = run_logged_command(command, log, timeout=60).receipt()
    Path(str(log) + '.command.json').write_text(json.dumps(run, indent=2) + '\n', encoding='utf-8')
    if run['returncode'] not in accepted or run['timed_out'] or run['cleanup']['errors']:
        raise RuntimeError('Image analysis failed or did not clean up: ' + str(log))
    return Path(log).read_text(encoding='utf-8', errors='replace')


def oiio_diff_metrics(first, second, diff_out=None):
    if diff_out is not None:
        raise ValueError('Splat gate does not request a diff image')
    log = first.with_name(first.stem + '_vs_' + second.stem + '.diff.log')
    output = _oiio([OIIO_EXE, '-v', str(first), str(second), '--diff'], log, (0, 1, 2))
    result = {}
    for label in ('Mean', 'Max', 'RMS'):
        match = re.search(rf'{label} error\s*=\s*([-+\d.eE]+)', output)
        result[label.lower() + '_error'] = float(match.group(1)) if match else 0.0
        if label == 'RMS':
            result['rms_reported'] = bool(match)
    if not all(math.isfinite(result[k]) for k in ('mean_error', 'max_error', 'rms_error')):
        raise RuntimeError('Image difference contains a non-finite metric')
    result['diff_exr'] = ''
    return result


def oiio_stats(image, cut=None):
    target = image
    if cut:
        target = image.with_name(image.stem + '_cut.exr')
        _oiio([OIIO_EXE, str(image), '--cut', cut, '-o', str(target)], image.with_suffix('.cut.log'))
    text = _oiio([OIIO_EXE, '--stats', str(target)], image.with_suffix('.stats.log'))
    result = {'mean': [], 'max': [], 'min': [], 'stddev': [], 'finite': None, 'raw_rc': 0}
    for label, key in (('Avg', 'mean'), ('Max', 'max'), ('Min', 'min'), ('StdDev', 'stddev')):
        match = re.search(rf'Stats {label}:\s*(.*)', text)
        if match:
            result[key] = [float(x) for x in re.findall(r'[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?', match.group(1))]
    return result
