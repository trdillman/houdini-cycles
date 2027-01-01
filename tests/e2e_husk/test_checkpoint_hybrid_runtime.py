# SPDX-License-Identifier: Apache-2.0
import pytest
from checkpoint_hybrid_runtime import active_members


HYBRID = '''HDCYCLES_ACTIVE_RENDER backend=MULTI shading=SVM
HDCYCLES_ACTIVE_RENDER_DEVICE type=CUDA id=GPU-one num=0
HDCYCLES_ACTIVE_RENDER_DEVICE type=CPU id=CPU num=0
HDCYCLES_ACTIVE_RENDER_DEVICES_END
'''


def test_requires_exact_actual_dispatch_members():
    expected = [('CUDA', 0), ('CPU', None)]
    assert len(active_members(HYBRID, expected)) == 2
    for corrupt in (HYBRID.replace('type=CUDA', 'type=CPU'),
                    HYBRID.replace('backend=MULTI', 'backend=CPU'),
                    HYBRID.replace('shading=SVM', 'shading=OSL'),
                    HYBRID.replace('num=0', 'num=1', 1),
                    HYBRID.replace('HDCYCLES_ACTIVE_RENDER_DEVICES_END', ''),
                    HYBRID + '\nHDCYCLES_ACTIVE_RENDER backend=CPU shading=SVM\n',
                    HYBRID + '\nfallback=CPU\n',
                    HYBRID + HYBRID.replace('GPU-one', 'GPU-other')):
        with pytest.raises(RuntimeError):
            active_members(corrupt, expected)


def test_two_physical_gpus_cannot_be_one_duplicated_gpu():
    two = HYBRID.replace('type=CPU id=CPU num=0', 'type=CUDA id=GPU-two num=1')
    expected = [('CUDA', 0), ('CUDA', 1)]
    assert len(active_members(two, expected)) == 2
    with pytest.raises(RuntimeError):
        active_members(two.replace('GPU-two', 'GPU-one'), expected)
