# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path

import gsplat_gate_support as gate


def test_attests_exact_active_backend_and_cleanup(monkeypatch, tmp_path):
    log = tmp_path / 'run.log'
    image = tmp_path / 'image.exr'
    class FakeResult:
        def __init__(self, backend, cleanup):
            self.backend, self.cleanup = backend, cleanup
        def receipt(self):
            return {'returncode': 0, 'timed_out': False, 'cleanup': {'errors': self.cleanup},
                    'elapsed_seconds': 0.1}
    def fake(backend, cleanup):
        def execute(command, log_path, **kwargs):
            assert '--gpu' in command
            assert kwargs['env']['CYCLES_USE_OSL'] == '0'
            Path(log_path).write_text('HDCYCLES_ACTIVE_RENDER backend=' + backend + ' shading=SVM\n')
            image.write_bytes(b'image')
            return FakeResult(backend, cleanup)
        return execute
    for backend, cleanup, expected in [('CUDA', [], True), ('CPU', [], False), ('CUDA', ['cleanup failed'], False)]:
        monkeypatch.setattr(gate, 'run_logged_command', fake(backend, cleanup))
        passed, _, _ = gate.render(tmp_path / 'scene.usda', image, {'CYCLES_DEVICE': 'CUDA'},
                                   use_gpu=True, log_path=log)
        assert passed is expected
        record = json.loads(Path(str(log) + '.command.json').read_text())
        assert record['active_backend_verified'] is (backend == 'CUDA')
