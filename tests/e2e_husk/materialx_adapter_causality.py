#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Create and evaluate per-original-node MaterialX adapter ablations.

Run authoring with hython.  Render the resulting documents through the corpus
producer, then invoke ``check`` on real native Karma and Cycles render receipts.
Neither authoring nor graph reachability alone is a rendering qualification.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def selected_cases():
    lock = json.loads((ROOT / 'tests/fixtures/materialx/renderables_1_39_3.json').read_text())
    result = [item for item in lock['renderables']
              if item['type'] in ('matrix33', 'matrix44', 'displacementshader')]
    if len(result) != 19 or sum(item['type'] == 'displacementshader' for item in result) != 2:
        raise RuntimeError('Unexpected locked matrix/displacement case inventory')
    return result


def perturb(node, kind):
    """Change only an explicit original operand, failing on unfamiliar cases."""
    category = node.getCategory()
    if kind == 'displacementshader':
        if category != 'displacement':
            raise RuntimeError('Unexpected displacement root: ' + category)
        name = 'scale'
        port = node.getInput(name)
        if not port or float(port.getValueString()) != 1.0:
            raise RuntimeError('Unexpected displacement scale')
        changed = '0.0'
    elif category in ('ifgreater', 'ifequal', 'ifgreatereq'):
        name = 'in1'
        port = node.getInput(name)
        values = [float(v.strip()) for v in port.getValueString().split(',')] if port else []
        expected = 9 if kind == 'matrix33' else 16
        if len(values) != expected or any(v != 1.0 for v in values):
            raise RuntimeError('Unexpected selected conditional matrix')
        a, b = node.getInput('value1'), node.getInput('value2')
        if not a or not b:
            raise RuntimeError('Missing conditional test inputs')
        def val(p):
            x = p.getValueString().lower()
            return {'true': 1.0, 'false': 0.0}.get(x, None) if x in ('true', 'false') else float(x)
        lhs, rhs = val(a), val(b)
        if not {'ifgreater': lhs > rhs, 'ifequal': lhs == rhs, 'ifgreatereq': lhs >= rhs}[category]:
            raise RuntimeError('Ablated branch is not the selected branch')
        changed = ', '.join(['0.25'] * expected)
    elif category == 'creatematrix':
        name = 'in1'
        port = node.getInput(name)
        values = [float(v.strip()) for v in port.getValueString().split(',')] if port else []
        if len(values) not in (3, 4) or values != [1.0] + [0.0] * (len(values) - 1):
            raise RuntimeError('Unexpected create-matrix input')
        changed = ', '.join(['0.25'] + ['0.0'] * (len(values) - 1))
    else:
        raise RuntimeError('Unexpected selected source node: ' + category)
    old = port.getValueString()
    if port.getConnectedNode() or port.getConnectedOutput() or port.getInterfaceName():
        raise RuntimeError('Selected original operand is connected, not a literal')
    port.setValueString(changed)
    return {'node': node.getNamePath(), 'category': category, 'input': name,
            'type': port.getType(), 'before': old, 'after': port.getValueString()}


def tessellate_displacement_scene(scene, steps=2):
    """Refine actual mesh triangles while interpolating face-varying UVs/normals."""
    from pxr import Usd, UsdGeom, Sdf, Vt, Gf
    if steps < 2:
        raise ValueError('Displacement witness requires at least two geometry steps')
    layer = Sdf.Layer.FindOrOpen(str(scene))
    layer.Reload(True)
    stage = Usd.Stage.Open(layer)
    mesh = UsdGeom.Mesh(stage.GetPrimAtPath('/World/TestGeometry'))
    if not mesh:
        raise RuntimeError('Expected native displacement test mesh')
    positions = mesh.GetPointsAttr().Get()
    counts, indices = mesh.GetFaceVertexCountsAttr().Get(), mesh.GetFaceVertexIndicesAttr().Get()
    uv_primvar = UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st')
    uv, normals = uv_primvar.ComputeFlattened(), mesh.GetNormalsAttr().Get()
    if (uv_primvar.GetInterpolation() != UsdGeom.Tokens.faceVarying or
            mesh.GetNormalsInterpolation() != UsdGeom.Tokens.faceVarying or
            len(uv) != len(indices) or len(normals) != len(indices)):
        raise RuntimeError('Unexpected source geometry UV/normal interpolation')
    points_out, uv_out, normal_out, face_indices = [], [], [], []
    position_values = [positions[index] for index in indices]
    offset = 0
    for count in counts:
        if count not in (3, 4):
            raise RuntimeError('Unexpected source polygon size')
        corners = list(range(offset, offset + count))
        offset += count
        for a, b, c in ([(0, 1, 2)] if count == 3 else [(0, 1, 2), (0, 2, 3)]):
            corners3 = [corners[i] for i in (a, b, c)]
            lookup = {}
            for i in range(steps + 1):
                for j in range(steps + 1 - i):
                    weights = ((steps - i - j) / steps, i / steps, j / steps)
                    def blend(values):
                        return sum((values[corners3[k]] * weights[k] for k in range(3)), values[corners3[0]] * 0)
                    points_out.append(Gf.Vec3f(blend(position_values)))
                    uv_out.append(Gf.Vec2f(blend(uv)))
                    normal = Gf.Vec3f(blend(normals))
                    normal.Normalize()
                    normal_out.append(normal)
                    lookup[i, j] = len(points_out) - 1
            for i in range(steps):
                for j in range(steps - i):
                    face_indices.extend((lookup[i, j], lookup[i + 1, j], lookup[i, j + 1]))
                    if i + j < steps - 1:
                        face_indices.extend((lookup[i + 1, j], lookup[i + 1, j + 1], lookup[i, j + 1]))
    mesh.GetPointsAttr().Set(Vt.Vec3fArray(points_out))
    mesh.GetFaceVertexCountsAttr().Set(Vt.IntArray([3] * (len(face_indices) // 3)))
    mesh.GetFaceVertexIndicesAttr().Set(Vt.IntArray(face_indices))
    uv_primvar.SetInterpolation(UsdGeom.Tokens.vertex)
    uv_primvar.Set(Vt.Vec2fArray(uv_out))
    uv_primvar.GetIndicesAttr().Clear()
    mesh.SetNormalsInterpolation(UsdGeom.Tokens.vertex)
    mesh.GetNormalsAttr().Set(Vt.Vec3fArray(normal_out))
    stage.GetRootLayer().Save()
    return {'steps': steps, 'source_faces': len(counts), 'triangles': len(face_indices) // 3,
            'points': len(points_out), 'scene_sha256': digest(scene)}


def check_scene(scene, selected, authored_paths, perturbation):
    """Independently traverse actual USD connectivity and the selected value."""
    from pxr import Usd, UsdShade, Sdf
    layer = Sdf.Layer.FindOrOpen(str(scene))
    layer.Reload(True)
    stage = Usd.Stage.Open(layer)
    material = UsdShade.Material.Get(stage, '/MaterialX/Materials/corpus_material')
    roots = []
    for source in (material.ComputeSurfaceSource('mtlx'), material.ComputeDisplacementSource('mtlx')):
        if source and source[0]:
            roots.append(source[0].GetPrim())
    seen = set()
    def visit(prim):
        if not prim or str(prim.GetPath()) in seen:
            return
        seen.add(str(prim.GetPath()))
        for attribute in prim.GetAttributes():
            for path in attribute.GetConnections():
                visit(stage.GetPrimAtPath(path.GetPrimPath()))
    for root in roots:
        visit(root)
    checked, visited = {}, set()
    def original(node):
        if not node or node.getNamePath() in visited:
            return
        logical = node.getNamePath()
        visited.add(logical)
        path = authored_paths.get(logical)
        prim = stage.GetPrimAtPath(path) if path else None
        shader = UsdShade.Shader(prim) if prim else None
        definition = node.getNodeDef()
        if not shader or path not in seen or not definition or str(shader.GetIdAttr().Get()) != definition.getName():
            raise RuntimeError('Original node not reachable with its NodeDef: ' + logical)
        checked[logical] = path
        for port in node.getInputs():
            upstream = port.getConnectedNode()
            output = port.getConnectedOutput()
            if not upstream and output:
                upstream = output.getConnectedNode()
            if upstream:
                original(upstream)
                attr = shader.GetInput(port.getName())
                connections = attr.GetAttr().GetConnections() if attr else []
                if not any(str(target.GetPrimPath()) == authored_paths.get(upstream.getNamePath()) for target in connections):
                    raise RuntimeError('Original input dependency lost: ' + logical + '/' + port.getName())
    original(selected.getConnectedNode())
    if not checked:
        raise RuntimeError('Original source traversal found no selected nodes')
    target = UsdShade.Shader(stage.GetPrimAtPath(checked[perturbation['node']])).GetInput(perturbation['input'])
    if not target:
        raise RuntimeError('Ablated original input is missing')
    attr = target.GetAttr()
    visited_attrs = set()
    while attr.GetConnections():
        if str(attr.GetPath()) in visited_attrs or len(attr.GetConnections()) != 1:
            raise RuntimeError('Selected literal interface chain is cyclic or ambiguous')
        visited_attrs.add(str(attr.GetPath()))
        attr = stage.GetAttributeAtPath(attr.GetConnections()[0])
        if not attr:
            raise RuntimeError('Selected literal interface target is missing')
    value = attr.Get()
    if value is None:
        raise RuntimeError('Ablated original input has no USD value')
    def flatten(x):
        if isinstance(x, (float, int)):
            return [float(x)]
        return [v for child in x for v in flatten(child)]
    values = flatten(value)
    wanted = [float(v.strip()) for v in perturbation['after'].split(',')]
    if len(values) != len(wanted) or any(abs(a-b) > 1e-6 for a, b in zip(values, wanted)):
        raise RuntimeError('Imported original input value differs from authored value')
    return {'reachable_original_nodes': checked, 'selected_value': values}


def author(args):
    import MaterialX as mx
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    search = mx.FileSearchPath(str(args.corpus_dir.resolve()))
    lock = json.loads((ROOT / 'tests/fixtures/materialx/renderables_1_39_3.json').read_text())
    document_hashes = {item['id']: item['sha256'] for item in lock['documents']}
    producer = None
    if args.producer:
        spec = importlib.util.spec_from_file_location('native_corpus_producer', str(args.producer))
        producer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(producer)
        os.environ['PXR_MTLX_STDLIB_SEARCH_PATHS'] = str(args.corpus_dir / 'libraries')
        scope_lock_path = ROOT / 'tests/fixtures/materialx/custom_scopes_1_39_3.json'
        scope_lock = json.loads(scope_lock_path.read_text())
        scope_documents = {document['id']: document['declarations'] for document in scope_lock['documents']}
        if (scope_lock['revision'] != '3b79bd735036dc96942836a9d076b6af3bd8fbdf' or
                any(scope_documents[item['document']] != [] for item in selected_cases())):
            raise RuntimeError('Adapter batch requires independently locked identical empty custom scopes')
        empty_scope = out / 'empty_custom_scope'
        empty_scope.mkdir()
        os.environ['PXR_MTLX_PLUGIN_SEARCH_PATHS'] = str(empty_scope)
        library = mx.createDocument()
        mx.loadLibraries(['libraries'], search, library)
    results = []
    for item in selected_cases():
        source = args.corpus_dir / item['document']
        if digest(source) != document_hashes.get(item['document']):
            raise RuntimeError('Source differs from locked official document: ' + item['document'])
        case = out / hashlib.sha256(item['id'].encode()).hexdigest()[:20]
        case.mkdir()
        paths = {}
        change = None
        for variant in ('baseline', 'ablation'):
            doc = mx.createDocument()
            mx.readFromXmlFile(doc, str(source), search)
            output = doc.getDescendant(item['element_path'])
            node = output.getConnectedNode() if output else None
            if not node:
                raise RuntimeError('Original selected output is disconnected: ' + item['id'])
            if variant == 'ablation':
                change = perturb(node, item['type'])
            path = case / (variant + '.mtlx')
            mx.writeToXmlFile(doc, str(path))
            paths[variant] = {'document': str(path), 'sha256': digest(path)}
        results.append({'id': item['id'], 'type': item['type'], 'source': str(source),
                        'source_sha256': digest(source), 'selected_output': item['element_path'],
                        'perturbation': change, 'variants': paths})
        if producer:
            case_result = results[-1]
            for variant in ('baseline', 'ablation'):
                doc = mx.createDocument()
                mx.readFromXmlFile(doc, str(source), search)
                doc.setDataLibrary(library)
                selected = doc.getDescendant(item['element_path'])
                scope = producer.prepare_document_scope(doc, source, case / variant, args.corpus_dir)
                if scope['declarations'] != []:
                    raise RuntimeError('Native adapter source differs from locked empty custom scope')
                expectation = dict(change)
                if variant == 'ablation':
                    perturb(selected.getConnectedNode(), item['type'])
                else:
                    expectation['after'] = change['before']
                scene_info = producer.author_selected_document(doc, item['element_path'], source,
                                                                 case / variant, args.corpus_dir, library)
                producer.enrich_scene_evidence(scene_info, library, scope, args.corpus_dir)
                scene_info['authoring_scope'] = {'mode': 'identical_empty_custom_scope_batch',
                    'declarations_sha256': scope['declarations_sha256'], 'scope_lock_sha256': digest(scope_lock_path),
                    'document': item['document'], 'source_pid': os.getpid()}
                scene = Path(scene_info['scene'])
                scene_info['independent_check'] = check_scene(scene, selected,
                    scene_info['source_contract']['authored_paths'], expectation)
                if item['type'] == 'displacementshader':
                    refinement = scene_info.get('geometry_refinement')
                    if refinement is not None:
                        if refinement.get('steps', 0) < 2 or refinement.get('scene_sha256') != digest(scene):
                            raise RuntimeError('Producer geometry refinement evidence is incomplete or stale')
                        scene_info['tessellation'] = dict(refinement)
                    else:
                        scene_info['tessellation'] = tessellate_displacement_scene(scene)
                scene_info['scene_sha256'] = digest(scene)
                case_result['variants'][variant]['native'] = scene_info
    receipt = {'status': 'prepared_not_rendered', 'cases': results,
               'qualification': 'Requires connected native USD, tessellated displacement geometry, and both native renderers.'}
    (out / 'ablation_authoring.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--corpus-dir', type=Path, required=True)
    parser.add_argument('--out-dir', type=Path, required=True)
    parser.add_argument('--producer', type=Path, help='Native normalized corpus author module')
    return author(parser.parse_args())


if __name__ == '__main__':
    raise SystemExit(main())
