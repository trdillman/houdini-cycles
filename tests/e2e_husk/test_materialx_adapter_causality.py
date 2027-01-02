# SPDX-License-Identifier: Apache-2.0
"""Negative controls for source-node translation evidence."""
from materialx_adapter_causality_runtime import translated_original_graph


def test_original_node_and_dependency_required(tmp_path):
    native = {'source_contract': {
        'authored_paths': {'original': '/M/source', 'downstream': '/M/result'},
        'nodes': [{'logical_path': 'original', 'identifier': 'ND_original'},
                  {'logical_path': 'downstream', 'identifier': 'ND_result'}],
        'edges': [{'from': 'original', 'to': 'downstream', 'input': 'in', 'output': 'out'}]}}
    log = tmp_path / 'render.log'
    run = {'nodes': [{'path': '/M/source', 'identifier': 'ND_original'},
                     {'path': '/M/result', 'identifier': 'ND_result'}],
           'command': {'log_path': str(log)}}
    log.write_text('HDCYCLES_MATERIAL_EDGE material=/M from=/M/source output=out to=/M/result input=in phase=translation\n')
    assert translated_original_graph(run, native)
    log.write_text('')
    assert not translated_original_graph(run, native)
    log.write_text('HDCYCLES_MATERIAL_EDGE material=/M from=/M/source output=out to=/M/result input=in phase=translation\n')
    run['nodes'].pop()
    assert not translated_original_graph(run, native)
