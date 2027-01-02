# SPDX-License-Identifier: Apache-2.0
"""Require a native Ptex ablation to fail through reference-image divergence."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('executable', type=Path)
    parser.add_argument('fixtures', type=Path)
    parser.add_argument('ablation', choices=('footprint', 'topology', 'triangle'))
    args = parser.parse_args()
    result = subprocess.run([str(args.executable), str(args.fixtures), '--ablate-'+args.ablation],
                            capture_output=True, text=True)
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    expected = ('CUDA Ptex filter differs from native reference', 'sample=', 'device=', 'native=')
    if result.returncode == 1 and all(marker in result.stderr for marker in expected):
        print('Native Ptex '+args.ablation+' ablation caused expected reference divergence')
        return 0
    print('ERROR: native ablation must fail through reference divergence, not a device/setup error', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
