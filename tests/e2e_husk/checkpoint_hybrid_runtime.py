#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Causal checkpoint resume with actual CPU+GPU and optional two-GPU masks.

This is a GPU runtime gate. Never dispatch it without an authorized lease.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import sys

import gate2_causal_ablations as metrics
from gate_checkpoint import ROOT, scene, verify_rejected_resume
from runtime_command import run_logged_command
from package_provenance import verify_staged_package
from checkpoint_film_evidence import film_evidence


def active_members(log, expected, mask):
    """Require every actual dispatched MULTI device, not provisional selection."""
    blocks = re.findall(r'HDCYCLES_ACTIVE_RENDER backend=(\w+) shading=(\w+)\s*'
                        r'((?:HDCYCLES_ACTIVE_RENDER_DEVICE type=.*?\n)+)'
                        r'HDCYCLES_ACTIVE_RENDER_DEVICES_END', log)
    headers = re.findall(r'HDCYCLES_ACTIVE_RENDER backend=(\w+) shading=(\w+)', log)
    if (not blocks or len(blocks) != len(headers) or 'fallback=CPU' in log or
            'selected_fallback_device' in log):
        raise RuntimeError('Missing actual device dispatch or observed fallback')
    identities = None
    headers_iter = list(re.finditer(r'HDCYCLES_ACTIVE_RENDER backend=(\w+) shading=(\w+)', log))
    for (backend, shading, lines), header in zip(blocks, headers_iter):
        leaves = re.findall(r'HDCYCLES_ACTIVE_RENDER_DEVICE type=(\w+) id=(.*?) num=(\d+)\n', lines)
        if backend != 'MULTI' or shading != 'SVM' or len(leaves) != len(expected):
            raise RuntimeError('Actual session is not the requested SVM multi-device session')
        requests = list(re.finditer(r'HDCYCLES_GPU_DIAGNOSTICS device_request settingOrEnv=(\S+)',
                                    log[:header.start()]))
        if not requests or requests[-1].group(1) != mask:
            raise RuntimeError('Active session is not bound to the requested mask')
        selection = log[requests[-1].start():header.start()]
        resolved = re.findall(r'HDCYCLES_GPU_DIAGNOSTICS requested_available_device type=(\w+) '
                              r'id=(.*?) description=.*? num=(\d+) ', selection)
        if sorted(resolved) != sorted(leaves):
            raise RuntimeError('Actual session members differ from the renderer-resolved mask')
        remaining = list(leaves)
        for kind, index in expected:
            matches = [entry for entry in remaining if entry[0] == kind]
            if not matches or not matches[0][1].strip():
                raise RuntimeError('Actual dispatch omitted or duplicated requested member')
            remaining.remove(matches[0])
        ids = [(kind, identifier) for kind, identifier, _ in leaves]
        if len(ids) != len(set(ids)):
            raise RuntimeError('A physical device was counted twice')
        current = sorted(leaves)
        if identities is not None and current != identities:
            raise RuntimeError('Active physical device set changed within one render')
        identities = current
    return [{'type': kind, 'id': identifier, 'num': int(index)} for kind, identifier, index in identities]


def compare_images(oiiotool, first, second, log):
    run = run_logged_command([str(oiiotool), '-v', str(first), str(second), '--diff'], log, timeout=60)
    text = Path(run.log_path).read_text(encoding='utf-8', errors='replace')
    match = re.search(r'RMS error\s*=\s*([-+\d.eE]+)', text)
    value = float(match.group(1)) if match else None
    if (run.returncode not in (0, 1, 2) or run.timed_out or run.cleanup['errors'] or
            value is None or not math.isfinite(value)):
        raise RuntimeError('Image comparison failed or produced no finite RMS')
    return {'rms_reported': True, 'rms_error': value, 'command': run.receipt()}


def image_witness(oiiotool, image, log):
    run = run_logged_command([str(oiiotool), '--stats', str(image)], log, timeout=60)
    text = Path(run.log_path).read_text(encoding='utf-8', errors='replace')
    def numbers(label):
        match = re.search(r'Stats ' + label + r':\s*(.*)', text)
        return [float(value) for value in re.findall(r'[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?', match.group(1))] if match else []
    maximum, nans, infs = numbers('Max'), numbers('NanCount'), numbers('InfCount')
    if (run.returncode != 0 or run.timed_out or run.cleanup['errors'] or len(maximum) < 3 or
            not nans or not infs or any(nans) or any(infs) or
            not all(math.isfinite(value) for value in maximum) or max(maximum[:3]) <= .01):
        raise RuntimeError('Reference render lacks finite nonblack pixels')
    return {'max': maximum, 'nan_count': nans, 'inf_count': infs, 'command': run.receipt()}


def sampling_advanced(partial, resumed, reference, saved_samples):
    keys = ('width', 'height', 'pass_stride', 'sample_offset', 'pixel_count')
    return (partial['rendered_samples'] == saved_samples and
            partial['rendered_samples'] < reference['rendered_samples'] and
            resumed['rendered_samples'] == reference['rendered_samples'] and
            partial['raw_pixels_sha256'] != reference['raw_pixels_sha256'] and
            all(partial[key] == reference[key] == resumed[key] for key in keys))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('package-dir', 'out-dir', 'hython', 'husk', 'oiiotool'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--backend', choices=('CUDA', 'OPTIX'), required=True)
    parser.add_argument('--first-index', type=int, default=0)
    parser.add_argument('--second-index', type=int, help='Also require this distinct physically present GPU')
    args = parser.parse_args()
    if args.first_index < 0 or (args.second_index is not None and
            (args.second_index < 0 or args.second_index == args.first_index)):
        parser.error('GPU indexes must be distinct nonnegative integers')
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    receipt = {'gate': 'checkpoint_hybrid', 'status': 'fail', 'backend': args.backend, 'cases': [],
               'two_gpu_requested': args.second_index is not None, 'errors': []}
    try:
        manifest, _, manifest_bytes = verify_staged_package(ROOT, args.package_dir)
        receipt.update(build=manifest['build'], package_manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest())
        cases = [('hybrid', f'{args.backend}:{args.first_index}+CPU', [(args.backend, args.first_index), ('CPU', None)])]
        if args.second_index is not None:
            cases.append(('two_gpu', f'{args.backend}:{args.first_index}+{args.backend}:{args.second_index}',
                          [(args.backend, args.first_index), (args.backend, args.second_index)]))
        metrics.OIIO_EXE = str(args.oiiotool)
        env = metrics.make_env(args.package_dir, out / 'prefs', device='CPU')
        env.update(CYCLES_USE_OSL='0', HOUDINI_NO_ENV_FILE='1', HDCYCLES_GPU_DIAGNOSTICS='1')
        launcher = ROOT / 'tools/render/checkpoint_husk.py'
        for name, mask, expected in cases:
            case_dir = out / name
            case_dir.mkdir()
            result = {'name': name, 'mask': mask, 'status': 'fail', 'runs': []}
            receipt['cases'].append(result)
            source = case_dir / 'scene.usda'
            source.write_text(scene(False).replace('cycles:device_type = "CPU"',
                f'cycles:device_type = "{mask}"').replace('cycles:samples = 512',
                'cycles:samples = 1024'), encoding='utf-8')
            film = case_dir / 'partial.film'
            def render(run_name, checkpoint, *, resume=False, limit=0, source_path=source, reject=False):
                image = case_dir / (run_name + '.exr')
                command = [str(args.hython), str(launcher), str(source_path), '--settings', '/Render/Settings',
                           '--checkpoint', str(checkpoint), '--husk', str(args.husk), '--interval', '0',
                           '--time-limit', str(limit), '--output', str(image)]
                if resume:
                    command.append('--resume')
                before = hashlib.sha256(checkpoint.read_bytes()).hexdigest() if reject else None
                process = run_logged_command(command, case_dir / (run_name + '.log'), env=env, timeout=300)
                log = Path(process.log_path).read_text(encoding='utf-8', errors='replace')
                record = {'name': run_name, **process.receipt(), 'image': str(image),
                          'log_sha256': hashlib.sha256(Path(process.log_path).read_bytes()).hexdigest()}
                result['runs'].append(record)
                if reject:
                    verify_rejected_resume(process, log)
                    after = hashlib.sha256(checkpoint.read_bytes()).hexdigest()
                    record.update(checkpoint_sha256_before=before, checkpoint_sha256_after=after,
                                  checkpoint_unchanged=before == after)
                    if not record['checkpoint_unchanged']:
                        raise RuntimeError('Rejected resume modified checkpoint')
                    return image, log, None
                if (process.returncode != 0 or process.timed_out or process.cleanup['errors'] or
                        not image.is_file() or 'HDCYCLES_RENDER_ERROR' in log or 'Cycles checkpoint:' in log):
                    raise RuntimeError(name + ' ' + run_name + ' failed native rendering')
                devices = active_members(log, expected, mask)
                record['active_devices'] = devices
                record['image_sha256'] = hashlib.sha256(image.read_bytes()).hexdigest()
                retained = case_dir / (run_name + '_retained.film')
                shutil.copyfile(checkpoint, retained)
                record.update(checkpoint_file=retained.name,
                              checkpoint_sha256=hashlib.sha256(retained.read_bytes()).hexdigest(),
                              film=film_evidence(retained))
                return image, log, devices
            _, partial_log, partial_devices = render('partial', film, limit=.01)
            samples = re.findall(r'HDCYCLES_CHECKPOINT saved samples=(\d+)', partial_log)
            if not film.is_file() or not samples or not 0 < int(samples[-1]) < 1024:
                raise RuntimeError('No partial checkpoint was written')
            resumed, resume_log, resumed_devices = render('resumed', film, resume=True)
            if 'HDCYCLES_CHECKPOINT resumed samples=' not in resume_log:
                raise RuntimeError('Resume did not restore accumulated samples')
            reference_film = case_dir / 'reference.film'
            reference, _, reference_devices = render('reference', reference_film)
            if partial_devices != resumed_devices or partial_devices != reference_devices:
                raise RuntimeError('Physical device identity changed across checkpoint runs')
            # Floating point accumulation order can change across independent
            # multi-device schedules, so compare actual images numerically.
            diff = compare_images(args.oiiotool, resumed, reference, case_dir / 'comparison.log')
            witness = image_witness(args.oiiotool, reference, case_dir / 'reference_stats.log')
            result.update(partial_samples=int(samples[-1]), total_samples=1024, image_difference=diff,
                          image_witness=witness,
                          resumed_film_sha256=hashlib.sha256(film.read_bytes()).hexdigest(),
                          reference_film_sha256=hashlib.sha256(reference_film.read_bytes()).hexdigest())
            films = {run['name']: run['film'] for run in result['runs'] if 'film' in run}
            partial, resumed_film, reference_data = (films[key] for key in ('partial', 'resumed', 'reference'))
            result['sampling_advanced'] = sampling_advanced(partial, resumed_film, reference_data, int(samples[-1]))
            if not result['sampling_advanced']:
                raise RuntimeError('Checkpoint did not advance the actual raw sampling and pixel payload')
            if not diff.get('rms_reported') or diff.get('rms_error', 1) > 1e-5:
                raise RuntimeError('Resumed result differs from uninterrupted render')
            changed = case_dir / 'changed.usda'
            changed.write_text(source.read_text().replace('double radius = 1', 'double radius = 0.5'), encoding='utf-8')
            render('wrong_scene', film, resume=True, source_path=changed, reject=True)
            result['status'] = 'pass'
        invalid = out / 'unavailable.usda'
        invalid.write_text(scene(False).replace('cycles:device_type = "CPU"',
            f'cycles:device_type = "{args.backend}:2147483647+CPU"'), encoding='utf-8')
        invalid_film, invalid_image = out / 'unavailable.film', out / 'unavailable.exr'
        process = run_logged_command([str(args.hython), str(launcher), str(invalid), '--settings', '/Render/Settings',
            '--checkpoint', str(invalid_film), '--husk', str(args.husk), '--interval', '0',
            '--output', str(invalid_image)], out / 'unavailable.log', env=env, timeout=300)
        log = Path(process.log_path).read_text(encoding='utf-8', errors='replace')
        rejected = (process.returncode == 1 and not process.timed_out and not process.cleanup['errors'] and
                    ('out of range' in log.lower() or 'unavailable_explicit_device' in log.lower()) and
                    not invalid_film.exists() and not invalid_image.exists() and
                    'HDCYCLES_ACTIVE_RENDER backend=' not in log)
        receipt['unavailable_device'] = {**process.receipt(), 'rejection_verified': rejected,
                                         'log_sha256': hashlib.sha256(Path(process.log_path).read_bytes()).hexdigest(),
                                         'film_created': invalid_film.exists(), 'image_created': invalid_image.exists()}
        if not rejected:
            raise RuntimeError('Unavailable physical GPU index did not fail closed')
        receipt['status'] = 'pass'
    except Exception as error:
        receipt['errors'].append(str(error))
    (out / 'checkpoint_hybrid_receipt.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
    return 0 if receipt['status'] == 'pass' else 1


if __name__ == '__main__':
    raise SystemExit(main())
