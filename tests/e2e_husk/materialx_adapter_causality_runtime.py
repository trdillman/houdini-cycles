#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Render paired, independently authored adapter scenes on both delegates.

Authoring and independent source-to-USD checks run inside this gate.  This is
not a substitute for the full corpus identity and graph-closure gates.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path

from gate2_causal_ablations import make_env
from materialx_adapter_causality import selected_cases, digest
from materialx_corpus_runtime import command, image_diff, render, verified_corpus, verify_translation
from texture_runtime import identities, sha


def translated_original_graph(run, native):
    proof = verify_translation(native, run)
    run['translation_evidence'] = proof
    contract = native['source_contract']
    paths = contract['authored_paths']
    nodes = {(entry['node'], entry['identifier']) for entry in run['nodes']
             if entry.get('material') == native['usd_material_path']}
    expected = {(paths[node['logical_path']], node['identifier']) for node in contract['nodes']}
    verified = bool(proof['pass'] and expected and expected.issubset(nodes))
    run['original_source_verified'] = verified
    return verified


def retain_definition_sources(case, corpus_dir, case_dir, corpus_assets):
    """Retain actual resolved library documents, bound to independent Git assets."""
    allowed = {item['path']: item for item in corpus_assets}
    retained = {}
    for variant in case['variants'].values():
        identities = []
        for node in variant['native']['expected_nodes']:
            identities += [node['expected_definition']] + node.get('expected_implementations', [])
        for operand in variant['native']['source_contract'].get('literals', []):
            identities += (operand.get('unit_conversion') or {}).get('definitions', [])
        for identity in identities:
            source = Path(identity['source_uri']).resolve()
            relative = source.relative_to(corpus_dir.resolve()).as_posix()
            content = source.read_bytes()
            observed_sha = hashlib.sha256(content).hexdigest()
            git_sha = hashlib.sha1(b'blob ' + str(len(content)).encode() + b'\0' + content).hexdigest()
            pinned = allowed.get(relative, {})
            if (pinned.get('git_blob_sha1') != git_sha or pinned.get('bytes') != len(content) or
                    pinned.get('sha256') != observed_sha or identity['document_sha256'] != observed_sha):
                raise RuntimeError('Resolved standard definition differs from official source: ' + relative)
            if relative not in retained:
                target = case_dir / 'definition_sources' / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
                retained[relative] = dict(source_asset=relative, path=str(target), sha256=observed_sha,
                                          git_blob_sha1=git_sha, bytes=len(content))
    return [retained[key] for key in sorted(retained)]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('package-dir', 'corpus-dir', 'hython', 'husk', 'oiiotool', 'out-dir'):
        p.add_argument('--' + name, type=Path, required=True)
    p.add_argument('--device', choices=('CPU', 'CUDA', 'OPTIX', 'HIP', 'METAL'), required=True)
    p.add_argument('--timeout-seconds', type=int, default=300)
    args = p.parse_args()
    if not 1 <= args.timeout_seconds <= 600:
        p.error('timeout must be between 1 and 600 seconds')
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    receipt = {'status': 'fail', 'device': args.device, 'cases': [], 'errors': [],
               'renderer_sha256': identities(args.package_dir),
               'kernel_sha256': identities(args.package_dir, True),
               'husk_sha256': sha(args.husk), 'gate_sha256': sha(Path(__file__))}
    try:
        if not receipt['renderer_sha256'] or not receipt['kernel_sha256']:
            raise RuntimeError('Packaged renderer/kernel provenance is missing')
        receipt['corpus'] = verified_corpus(args)
        env = make_env(args.package_dir, out / 'prefs_author', device='CPU')
        author = Path(__file__).with_name('materialx_adapter_causality.py')
        producer = Path(__file__).with_name('materialx_corpus_author.py')
        author_dir = out / 'authoring'
        run = command([args.hython, author, '--corpus-dir', args.corpus_dir, '--out-dir', author_dir,
                       '--producer', producer], out / 'authoring.log', 1800, env)
        receipt['authoring'] = run
        if run['returncode'] != 0 or run['timed_out'] or run['cleanup']['errors']:
            raise RuntimeError('Native paired scene authoring or independent USD verification failed')
        manifest = json.loads((author_dir / 'ablation_authoring.json').read_text(encoding='utf-8'))
        locked = {case['id']: case for case in selected_cases()}
        cases = manifest['cases']
        if len(cases) != len(locked) or {c['id'] for c in cases} != set(locked):
            raise RuntimeError('Scene manifest does not contain exactly the 19 locked cases')
        for case in cases:
            original = Path(case['source'])
            if not original.is_file() or digest(original) != case['source_sha256']:
                raise RuntimeError('Original locked source changed: ' + case['id'])
            retained_original = author_dir / hashlib.sha256(case['id'].encode()).hexdigest()[:20] / 'original_source.mtlx'
            shutil.copy2(original, retained_original)
            case['original_source_artifact'] = str(retained_original)
            case['definition_source_artifacts'] = retain_definition_sources(case, args.corpus_dir,
                retained_original.parent, receipt['corpus']['assets'])
            scenes = {}
            for variant in ('baseline', 'ablation'):
                entry = case['variants'][variant]['native']
                path = Path(entry['scene'])
                if not path.is_file() or digest(path) != entry['scene_sha256']:
                    raise RuntimeError('Scene is missing or changed: ' + case['id'])
                if not entry['independent_check']['reachable_original_nodes']:
                    raise RuntimeError('Source graph traversal did not visit the selected computation')
                if locked[case['id']]['type'] == 'displacementshader' and entry['tessellation']['steps'] < 2:
                    raise RuntimeError('Displacement geometry was not refined')
                scenes[variant] = path
            if digest(scenes['baseline']) == digest(scenes['ablation']):
                raise RuntimeError('Ablated scene is identical to baseline: ' + case['id'])
            case_out = out / hashlib.sha256(case['id'].encode()).hexdigest()[:20]
            case_out.mkdir()
            result = {'id': case['id'], 'status': 'fail', 'source': case, 'delegates': {}}
            receipt['cases'].append(result)
            delegates = [('karma', 'CPU', 'SVM'), ('cycles_CPU_SVM', 'CPU', 'SVM'),
                         ('cycles_CPU_OSL', 'CPU', 'OSL')]
            if args.device != 'CPU':
                delegates.append(('cycles_' + args.device + '_SVM', args.device, 'SVM'))
            if args.device == 'OPTIX':
                delegates.append(('cycles_OPTIX_OSL', 'OPTIX', 'OSL'))
            for delegate, backend, shading in delegates:
                env = make_env(args.package_dir, case_out / ('prefs_' + delegate), device=backend)
                env['CYCLES_USE_OSL'] = '1' if shading == 'OSL' else '0'
                env['CYCLES_OPTIX_OSL'] = '1' if backend == 'OPTIX' and shading == 'OSL' else '0'
                env['HDCYCLES_MATERIAL_DIAGNOSTICS'] = '1'
                env['PXR_MTLX_STDLIB_SEARCH_PATHS'] = str(args.corpus_dir / 'libraries')
                runs = {}
                for variant, scene_name in (('baseline', 'baseline'), ('repeat', 'baseline'), ('ablation', 'ablation')):
                    native = case['variants'][scene_name]['native']
                    scope = native['custom_library']
                    if (native.get('authoring_process_scope_verified') is not True or
                            not Path(scope['directory']).is_dir() or
                            not Path(scope['path']).is_file() or sha(Path(scope['path'])) != scope['sha256']):
                        raise RuntimeError('Native isolated custom scope is missing or changed: ' + case['id'])
                    env['PXR_MTLX_PLUGIN_SEARCH_PATHS'] = str(scope['directory'])
                    runs[variant] = render(args, scenes[scene_name], case_out / (delegate + '_' + variant + '.exr'),
                                           env, backend, shading, karma=(delegate == 'karma'))
                    if not runs[variant]['pass'] or (delegate != 'karma' and not runs[variant]['translated']):
                        raise RuntimeError('Native render failed: ' + case['id'] + ' ' + delegate + ' ' + variant)
                    if delegate != 'karma' and not translated_original_graph(
                            runs[variant], case['variants'][scene_name]['native']):
                        raise RuntimeError('Original nodes or dependencies not consumed by translator: ' +
                                           case['id'] + ' ' + delegate + ' ' + variant)
                noise = image_diff(args, Path(runs['baseline']['image']), Path(runs['repeat']['image']),
                                   case_out / (delegate + '_noise.log'))
                signal = image_diff(args, Path(runs['baseline']['image']), Path(runs['ablation']['image']),
                                    case_out / (delegate + '_signal.log'))
                threshold = max(.005, 3.0 * noise.get('rms', float('inf')))
                passed = bool(noise.get('valid') and signal.get('valid') and signal['rms'] > threshold)
                result['delegates'][delegate] = {'backend': backend, 'shading': shading,
                                                 'runs': runs, 'noise': noise, 'signal': signal,
                                                 'minimum_rms': threshold, 'pass': passed}
                if not passed:
                    raise RuntimeError('No causal image difference above repeat noise: ' + case['id'] + ' ' + delegate)
            karma_runs = result['delegates']['karma']['runs']
            for delegate, entry in result['delegates'].items():
                if delegate == 'karma':
                    continue
                entry['karma_comparisons'] = {}
                for variant in ('baseline', 'ablation'):
                    actual, reference = entry['runs'][variant], karma_runs[variant]
                    difference = image_diff(args, Path(actual['image']), Path(reference['image']),
                                            case_out / (delegate + '_' + variant + '_karma.log'))
                    scale = max(.05, max(abs(value) for value in reference['stats']['avg'][:3]))
                    relative = difference.get('rms', float('inf')) / scale
                    entry['karma_comparisons'][variant] = {'difference': difference, 'reference_scale': scale,
                        'relative_rms': relative if difference.get('valid') else None, 'max_relative_rms': .15}
                    if not difference.get('valid') or not relative <= .15:
                        raise RuntimeError('Original-operand result differs from independent Karma: ' +
                                           case['id'] + ' ' + delegate + ' ' + variant)
            result['status'] = 'pass'
        receipt['status'] = 'pass'
    except Exception as error:
        receipt['errors'].append(str(error))
    (out / 'adapter_causality_receipt.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
    return 0 if receipt['status'] == 'pass' else 1


if __name__ == '__main__':
    raise SystemExit(main())
