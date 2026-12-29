from pathlib import Path
import re


def test_delegate_uses_local_hydra_class_definitions():
    """The engine headers define smaller classes under the same namespace."""
    root = Path(__file__).resolve().parents[2] / "src" / "hdCycles"
    for path in [*root.glob("*.cpp"), *root.glob("*.h")]:
        assert not re.search(r'^\s*#\s*include\s*[<"]hydra/', path.read_text(encoding="utf-8"), re.M), path
