from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from tools.package.build_production_alpha_installer import build_installer


def digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest().upper()


class ProductionAlphaInstallerTest(unittest.TestCase):
    def test_builds_deterministic_complete_archive_and_rejects_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            package = root / "package"
            payload = {
                "cycles_houdini.json": b'{"path":"./cycles_houdini"}\n',
                "cycles_houdini/runtime_stage/hydra/hdCycles.dll": b"renderer",
            }
            for relative, data in payload.items():
                path = package / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            (package / "package_manifest.json").write_text(
                json.dumps(
                    {
                        "files": [
                            {
                                "path": relative,
                                "bytes": len(data),
                                "sha256": digest(data),
                            }
                            for relative, data in sorted(payload.items())
                        ]
                    }
                ),
                encoding="utf-8",
            )
            guide = root / "guide.md"
            guide.write_text("# Install\n", encoding="utf-8")
            install_script = root / "install_cycles_houdini.ps1"
            install_script.write_text("Write-Output 'install'\n", encoding="utf-8")

            first = root / "first.zip"
            second = root / "second.zip"
            build_installer(package, guide, install_script, first)
            build_installer(package, guide, install_script, second)
            self.assertEqual(first.read_bytes(), second.read_bytes())

            with zipfile.ZipFile(first) as archive:
                names = set(archive.namelist())
                self.assertEqual(
                    names,
                    {
                        "README.md",
                        "MANIFEST.sha256",
                        "install_cycles_houdini.ps1",
                        "cycles_houdini.json",
                        "package_manifest.json",
                        "cycles_houdini/runtime_stage/hydra/hdCycles.dll",
                    },
                )
                manifest = archive.read("MANIFEST.sha256").decode("utf-8")
                self.assertIn(f"{digest(b'renderer')}  cycles_houdini/", manifest)

            (package / "cycles_houdini.json").write_text("changed", encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "package manifest mismatch"):
                build_installer(package, guide, install_script, root / "drifted.zip")


if __name__ == "__main__":
    unittest.main()
