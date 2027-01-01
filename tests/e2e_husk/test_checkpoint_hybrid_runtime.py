# SPDX-License-Identifier: Apache-2.0
import pytest
import checkpoint_hybrid_runtime as gate
from checkpoint_hybrid_runtime import active_members


HYBRID = '''HDCYCLES_GPU_DIAGNOSTICS device_request settingOrEnv=CUDA:0+CPU
HDCYCLES_GPU_DIAGNOSTICS requested_available_device type=CUDA id=GPU-one description=GPU num=0 display=false
HDCYCLES_GPU_DIAGNOSTICS requested_available_device type=CPU id=CPU description=CPU num=0 display=false
HDCYCLES_ACTIVE_RENDER backend=MULTI shading=SVM
HDCYCLES_ACTIVE_RENDER_DEVICE type=CUDA id=GPU-one num=0
HDCYCLES_ACTIVE_RENDER_DEVICE type=CPU id=CPU num=0
HDCYCLES_ACTIVE_RENDER_DEVICES_END
'''


def test_requires_exact_actual_dispatch_members():
    expected = [('CUDA', 0), ('CPU', None)]
    assert len(active_members(HYBRID, expected, 'CUDA:0+CPU')) == 2
    for corrupt in (HYBRID.replace('type=CUDA', 'type=CPU'),
                    HYBRID.replace('backend=MULTI', 'backend=CPU'),
                    HYBRID.replace('shading=SVM', 'shading=OSL'),
                    HYBRID.replace('num=0', 'num=1', 1),
                    HYBRID.replace('HDCYCLES_ACTIVE_RENDER_DEVICES_END', ''),
                    HYBRID + '\nHDCYCLES_ACTIVE_RENDER backend=CPU shading=SVM\n',
                    HYBRID + '\nfallback=CPU\n',
                    HYBRID + HYBRID.replace('GPU-one', 'GPU-other')):
        with pytest.raises(RuntimeError):
            active_members(corrupt, expected, 'CUDA:0+CPU')
    # DeviceInfo.num is the physical CUDA ordinal, which can differ from the
    # filtered backend catalog index used in the requested mask.
    assert active_members(HYBRID.replace('num=0', 'num=4', 1).replace('GPU-one num=0', 'GPU-one num=4'),
                          expected, 'CUDA:0+CPU')[1]['num'] == 4


def test_two_physical_gpus_cannot_be_one_duplicated_gpu():
    two = (HYBRID.replace('settingOrEnv=CUDA:0+CPU', 'settingOrEnv=CUDA:0+CUDA:1')
           .replace('type=CPU id=CPU description=CPU num=0', 'type=CUDA id=GPU-two description=GPU num=1')
           .replace('type=CPU id=CPU num=0', 'type=CUDA id=GPU-two num=1'))
    expected = [('CUDA', 0), ('CUDA', 1)]
    assert len(active_members(two, expected, 'CUDA:0+CUDA:1')) == 2
    with pytest.raises(RuntimeError):
        active_members(two.replace('GPU-two', 'GPU-one'), expected, 'CUDA:0+CUDA:1')


def test_reference_image_must_be_finite_and_nonblack(tmp_path, monkeypatch):
    class Result:
        returncode, timed_out, cleanup = 0, False, {'errors': []}
        def __init__(self, log):
            self.log_path = str(log)
        def receipt(self):
            return {'returncode': 0, 'timed_out': False, 'cleanup': self.cleanup}
    def fake(maximum, nan):
        def run(command, log, **kwargs):
            log.write_text(f'Stats Max: {maximum} {maximum} {maximum} 1\nStats NanCount: {nan} 0 0 0\nStats InfCount: 0 0 0 0\n')
            return Result(log)
        return run
    log = tmp_path / 'stats.log'
    monkeypatch.setattr(gate, 'run_logged_command', fake('.5', '0'))
    assert gate.image_witness('oiio', tmp_path / 'image.exr', log)['max'][0] == .5
    for maximum, nan in (('0', '0'), ('.5', '1')):
        monkeypatch.setattr(gate, 'run_logged_command', fake(maximum, nan))
        with pytest.raises(RuntimeError):
            gate.image_witness('oiio', tmp_path / 'image.exr', log)


def test_sampling_requires_actual_pixel_change_and_matching_layout():
    base = {'width': 10, 'height': 8, 'pass_stride': 4, 'sample_offset': 0, 'pixel_count': 320,
            'rendered_samples': 20, 'raw_pixels_sha256': 'partial'}
    final = dict(base, rendered_samples=1024, raw_pixels_sha256='final')
    assert gate.sampling_advanced(base, final, final, 20)
    assert not gate.sampling_advanced(base, final, dict(final, raw_pixels_sha256='partial'), 20)
    assert not gate.sampling_advanced(base, final, dict(final, pass_stride=5), 20)
    assert not gate.sampling_advanced(base, final, final, 19)
