from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path


SCRIPT = Path(__file__).with_name("public_payload_inventory.ps1")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class PublicPayloadInventoryTest(unittest.TestCase):
    def test_inventory_maps_and_hash_checks_every_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            root = tmp / "candidate"
            files = {
                "cycles_houdini.json": b"{}",
                "README.md": b"guide",
                "install_cycles_houdini.ps1": b"installer",
                "cycles_houdini/runtime_stage/hydra/hdCycles.dll": b"renderer",
                "cycles_houdini/runtime_stage/lib/kernel_sm_89.cubin.zst": b"kernel",
                "cycles_houdini/runtime_stage/MaterialXCore.dll": b"materialx",
                "cycles_houdini/runtime_stage/bin/aom.dll": b"aom",
                "cycles_houdini/runtime_stage/bin/bz2.dll": b"bzip2",
                "cycles_houdini/runtime_stage/bin/libexpat.dll": b"expat",
                "cycles_houdini/runtime_stage/bin/liblzma.dll": b"xz",
                "cycles_houdini/runtime_stage/bin/openjph.0.25.dll": b"openjph",
                "cycles_houdini/runtime_stage/bin/openjph.0.25d.dll": b"openjph-debug",
                "cycles_houdini/runtime_stage/bin/tbb12.dll": b"onetbb",
                "cycles_houdini/runtime_stage/bin/yaml-cpp.dll": b"yaml",
                "cycles_houdini/runtime_stage/bin/z.dll": b"zlib",
                "cycles_houdini/runtime_stage/bin/zstd.dll": b"zstd",
                "cycles_houdini/runtime_stage/dependency_family_manifest.json": b"{}",
            }
            for relative, payload in files.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(payload)
            manifest = root / "MANIFEST.sha256"
            manifest.write_text(
                "".join(f"{sha256(root / relative)}  {relative}\n" for relative in sorted(files)),
                encoding="utf-8",
            )
            archive = tmp / "candidate.zip"
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as output:
                for path in sorted(root.rglob("*")):
                    if path.is_file():
                        output.write(path, path.relative_to(root).as_posix())
            report = tmp / "inventory.json"
            command = [
                "pwsh",
                "-NoProfile",
                "-File",
                str(SCRIPT),
                "-Root",
                str(root),
                "-Archive",
                str(archive),
                "-Output",
                str(report),
            ]

            result = subprocess.run(command, text=True, capture_output=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(payload["status"], "PASS")
            self.assertEqual(payload["file_count"], 18)
            self.assertEqual(payload["manifest_entries"], 17)
            self.assertEqual(payload["unmapped_count"], 0)
            self.assertEqual(payload["component_count"], 15)

            (root / "README.md").write_bytes(b"changed")
            failed = subprocess.run(command, text=True, capture_output=True, check=False)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("manifest hash mismatch: README.md", failed.stdout)


if __name__ == "__main__":
    unittest.main()
