# SPDX-License-Identifier: Apache-2.0
"""Bind artist runtime evidence to the exact staged or archived package bytes."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
import tempfile
import zipfile

from phase2_artist_qualification import artifact_errors as phase2_artifact_errors
from package_provenance import HOUDINI_CONFIG


def classic_package_errors(data, directory, package_files):
    try:
        hashes = {name.replace("\\", "/").casefold(): entry["sha256"] for name, entry in package_files.items()}
        errors = []
        catalog = HOUDINI_CONFIG + "/cycles_node_catalog.json"
        if hashes.get(catalog) != data["catalog_sha256"]:
            errors.append("classic artist gate catalog differs from the delivered package")
        for render in data["renders"]:
            record = json.loads((Path(directory) / render["case"] / "fixture_receipt.json").read_bytes())
            runtime = record["runtime"].replace("\\", "/").rstrip("/") + "/"
            for definition in record["definitions"]:
                path = definition["path"].replace("\\", "/")
                if not path.casefold().startswith(runtime.casefold()):
                    raise ValueError("actual generated HDA is outside the attested runtime")
                relative = PurePosixPath(path[len(runtime):])
                if relative.is_absolute() or ".." in relative.parts or relative.suffix.lower() != ".hda":
                    raise ValueError("actual generated HDA path escaped the payload")
                if hashes.get("cycles/runtime_stage/" + relative.as_posix().casefold()) != definition["sha256"]:
                    errors.append("classic actual generated HDA differs from the package manifest: " + str(relative))
        return errors
    except (OSError, KeyError, ValueError, TypeError) as error:
        return ["classic package evidence is missing or malformed: " + str(error)]


def phase2_zip_errors(data, directory, archive_path, package_files):
    """Extract only the two attested code artifacts; never follow recorded paths."""
    try:
        observed = json.loads((Path(directory) / "artist_observations.json").read_bytes())
        original = data["package_dir"].replace("\\", "/").rstrip("/") + "/"
        identities = observed["identity"]
        paths = ((identities["renderer_binary"]["path"], identities["renderer_binary"]["sha256"]),
                 (identities["mixer_implementation"], identities["mixer_sha256"]))
        with tempfile.TemporaryDirectory(prefix="cycles-artist-package-") as temporary:
            package = Path(temporary)
            with zipfile.ZipFile(archive_path) as archive:
                for recorded, expected in paths:
                    recorded = recorded.replace("\\", "/")
                    if not recorded.casefold().startswith(original.casefold()):
                        raise ValueError("actual GUI implementation is outside the original candidate package")
                    relative = PurePosixPath(recorded[len(original):])
                    if relative.is_absolute() or ".." in relative.parts:
                        raise ValueError("attested implementation path escaped package")
                    name = relative.as_posix()
                    if package_files.get(name, {}).get("sha256") != expected:
                        raise ValueError("GUI implementation differs from the ZIP package manifest")
                    content = archive.read(name)
                    if hashlib.sha256(content).hexdigest() != expected:
                        raise ValueError("GUI implementation bytes differ from the ZIP")
                    target = package / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(content)
            return phase2_artifact_errors(data, directory, package)
    except (OSError, KeyError, ValueError, TypeError, zipfile.BadZipFile) as error:
        return ["Phase2 retained package binding failed: " + str(error)]
