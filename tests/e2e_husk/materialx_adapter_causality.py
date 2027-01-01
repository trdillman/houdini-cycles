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
import json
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
    stage = Usd.Stage.Open(str(scene))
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


def author(args):
    import MaterialX as mx
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    search = mx.FileSearchPath(str(args.corpus_dir.resolve()))
    lock = json.loads((ROOT / 'tests/fixtures/materialx/renderables_1_39_3.json').read_text())
    document_hashes = {item['id']: item['sha256'] for item in lock['documents']}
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
    receipt = {'status': 'prepared_not_rendered', 'cases': results,
               'qualification': 'Requires connected native USD, tessellated displacement geometry, and both native renderers.'}
    (out / 'ablation_authoring.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--corpus-dir', type=Path, required=True)
    parser.add_argument('--out-dir', type=Path, required=True)
    return author(parser.parse_args())


if __name__ == '__main__':
    raise SystemExit(main())
