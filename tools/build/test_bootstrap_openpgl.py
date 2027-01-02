# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from bootstrap_openpgl import REVISION, check, sha256


class OpenPglReceiptTests(unittest.TestCase):
    def test_sdk_and_static_archive_mutations_invalidate_native_receipt(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            install, sdk = root / "install", root / "sdk"
            install.mkdir()
            sdk.mkdir()
            archive, runtime = install / "openpgl.lib", sdk / "tbb12.dll"
            archive.write_bytes(b"rebuilt oneTBB archive")
            runtime.write_bytes(b"selected SDK runtime")
            receipt = {"revision": REVISION, "houdini_root": str(sdk), "files": [
                {"path": str(path), "sha256": sha256(path)} for path in (archive, runtime)
            ]}
            (install / "openpgl_build_provenance.json").write_text(json.dumps(receipt))
            self.assertEqual(check(install, sdk), receipt)
            runtime.write_bytes(b"different TBB ABI")
            with self.assertRaisesRegex(RuntimeError, "dependency or artifact changed"):
                check(install, sdk)
            runtime.write_bytes(b"selected SDK runtime")
            archive.write_bytes(b"unqualified old archive")
            with self.assertRaisesRegex(RuntimeError, "dependency or artifact changed"):
                check(install, sdk)
            with self.assertRaisesRegex(RuntimeError, "selected SDK"):
                check(install, root / "other-sdk")


if __name__ == "__main__":
    unittest.main()
