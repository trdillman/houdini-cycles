"""About and support surface for the installed Cycles for Houdini package.

The package identity comes from the checksummed ``package_manifest.json`` the
installer places beside ``runtime_stage``.  Nothing here downloads, updates,
or contacts a service: the support report is plain text the artist copies.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import sys
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any, Mapping

from .direct_ipr import DIRECT_ROP_TYPE, DIRECT_SETUP_TYPE, DIRECT_TARGET_TYPE, _STATE_PARMS


ABOUT_DIALOG_OBJECT_NAME = "cycles_about_dialog"
PACKAGE_MANIFEST_NAME = "package_manifest.json"
INSTALL_RECEIPT_NAME = ".cycles_houdini.install-receipt.json"
DIRECT_NODE_TYPES = (DIRECT_SETUP_TYPE, DIRECT_TARGET_TYPE, DIRECT_ROP_TYPE)

_ABOUT_DIALOG: Any = None


def _runtime_stage(module_file: str | os.PathLike[str] | None = None) -> Path:
    # <runtime_stage>/houdini/scripts/python/cycles_houdini/about_support.py
    return Path(module_file or __file__).resolve().parents[4]


def _read_json(path: Path) -> Mapping[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, Mapping) else None


def _locate_package(
    module_file: str | os.PathLike[str] | None,
    environ: Mapping[str, str] | None,
) -> tuple[Path, Path, bool] | None:
    """Return ``(manifest_path, runtime_stage, installed_layout)`` for the package.

    The stage is the one the manifest was found beside, so the DSO it records
    is resolved against the same package even when CYCLES_HOUDINI_ROOT and the
    loaded Python disagree.
    """
    env = os.environ if environ is None else environ
    stages = [_runtime_stage(module_file)]
    declared = env.get("CYCLES_HOUDINI_ROOT")
    if declared:
        stages.append(Path(declared).resolve())
    for stage in stages:
        for candidate, installed in (
            (stage.parent / PACKAGE_MANIFEST_NAME, True),
            (stage.parent.parent / PACKAGE_MANIFEST_NAME, False),
        ):
            manifest = _read_json(candidate) if candidate.is_file() else None
            if manifest is not None and isinstance(manifest.get("files"), list):
                return candidate, stage, installed
    return None


def find_package_manifest(
    module_file: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path | None:
    """Return the manifest shipped with the loaded package, if any.

    An installed package keeps it at ``cycles_houdini/package_manifest.json``
    beside ``runtime_stage``; an extracted bundle keeps it one level higher.
    """
    located = _locate_package(module_file, environ)
    return located[0] if located is not None else None


def package_summary(
    module_file: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Summarize the loaded package from its manifest and install receipt."""
    python_stage = _runtime_stage(module_file)
    summary = {
        "status": "unpackaged",
        "runtime_stage": str(python_stage),
        "python_stage": str(python_stage),
        "manifest_path": "",
        "claim": "Source checkout; no package manifest is present",
        "generated_utc": "",
        "installed_utc": "",
        "houdini_build": "",
        "control_commit": "",
        "renderer_commit": "",
        "direct_dso_path": "",
        "direct_dso_sha256": "",
    }
    located = _locate_package(module_file, environ)
    manifest = _read_json(located[0]) if located is not None else None
    if manifest is None or located is None:
        return summary
    manifest_path, stage, installed = located
    control = manifest.get("control") if isinstance(manifest.get("control"), Mapping) else {}
    renderer = manifest.get("renderer") if isinstance(manifest.get("renderer"), Mapping) else {}
    dso_relative = str(renderer.get("direct_dso_path") or "")
    summary.update(
        {
            "status": "packaged",
            "runtime_stage": str(stage),
            "manifest_path": str(manifest_path),
            "claim": str(manifest.get("claim") or ""),
            "generated_utc": str(manifest.get("generated_utc") or ""),
            "houdini_build": str(manifest.get("houdini_build") or ""),
            "control_commit": str(control.get("selected_commit") or ""),
            "renderer_commit": str(renderer.get("selected_commit") or ""),
            "direct_dso_path": str(stage / dso_relative) if dso_relative else "",
            "direct_dso_sha256": str(renderer.get("direct_dso_sha256") or "").upper(),
        }
    )
    # Only the installed layout has the installer's receipt in packages/;
    # above an extracted bundle it would belong to some other install.
    receipt = _read_json(manifest_path.parent.parent / INSTALL_RECEIPT_NAME) if installed else None
    if receipt is not None:
        summary["installed_utc"] = str(receipt.get("installed_utc") or "")
    return summary


def display_time(value: str, tz: tzinfo | None = None) -> str:
    """Render a manifest/receipt UTC timestamp in the artist's local time.

    Text that is not ISO 8601 is returned unchanged, so a malformed record
    stays visible instead of being hidden.
    """
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    local = moment.astimezone(tz)
    offset = local.strftime("%z")
    return f"{local:%Y-%m-%d %H:%M} (UTC{offset[:3]}:{offset[3:]})"


def verify_direct_dso(summary: Mapping[str, str]) -> str:
    """Compare the loaded package's direct DSO with its recorded hash."""
    path_text = summary.get("direct_dso_path") or ""
    expected = (summary.get("direct_dso_sha256") or "").upper()
    if not path_text or not expected:
        return "not recorded"
    path = Path(path_text)
    if not path.is_file():
        return "missing"
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
    except OSError as exc:
        # A locked or access-denied DSO must not cost the whole support report.
        return f"unreadable: {exc}"
    return "matches manifest" if digest.hexdigest().upper() == expected else "DIFFERS from manifest"


def _registered_node_types(hou: Any) -> dict[str, bool]:
    categories = getattr(hou, "nodeTypeCategories", lambda: {})()
    found = set()
    for category in dict(categories).values():
        try:
            found.update(name for name in category.nodeTypes() if name in DIRECT_NODE_TYPES)
        except Exception:
            continue
    return {name: name in found for name in DIRECT_NODE_TYPES}


def _direct_rop_states(hou: Any) -> list[tuple[str, dict[str, str]]]:
    # Every instance, so ROPs inside ropnets under /out or /obj are included.
    node_type = hou.nodeType(hou.ropNodeTypeCategory(), DIRECT_ROP_TYPE)
    instances = list(node_type.instances()) if node_type is not None else []
    states: list[tuple[str, dict[str, str]]] = []
    for node in instances:
        values: dict[str, str] = {}
        for name in _STATE_PARMS:
            parm = node.parm(name)
            if parm is None:
                values[name] = "<missing>"
                continue
            try:
                values[name] = str(parm.evalAsString())
            except Exception as exc:  # one bad expression must not abort the report
                values[name] = f"<error: {exc}>"
        states.append((str(node.path()), values))
    return sorted(states)


def support_report(hou: Any, summary: Mapping[str, str] | None = None) -> str:
    """Return the plain-text report an artist attaches to a support request."""
    info = dict(summary or package_summary())
    version = getattr(hou, "applicationVersionString", lambda: "unknown")()
    lines = [
        "Cycles for Houdini support report",
        "",
        "[Package]",
        f"status: {info['status']}",
        f"claim: {info['claim']}",
        f"manifest: {info['manifest_path'] or '<none>'}",
        f"generated_utc: {info['generated_utc'] or '<unknown>'}",
        f"installed_utc: {info['installed_utc'] or '<unknown>'}",
        f"control_commit: {info['control_commit'] or '<unknown>'}",
        f"renderer_commit: {info['renderer_commit'] or '<unknown>'}",
        f"runtime_stage: {info['runtime_stage']}",
        f"python_loaded_from: {info.get('python_stage') or info['runtime_stage']}",
        f"direct_dso: {info['direct_dso_path'] or '<unknown>'}",
        f"direct_dso_sha256: {info['direct_dso_sha256'] or '<unknown>'}",
        f"direct_dso_check: {verify_direct_dso(info)}",
        "",
        "[Host]",
        f"houdini_running: {version}",
        f"houdini_required: {info['houdini_build'] or '<unknown>'}",
        f"platform: {platform.platform()}",
        f"python: {sys.version.split()[0]}",
        f"CYCLES_HOUDINI_ROOT: {os.environ.get('CYCLES_HOUDINI_ROOT', '<unset>')}",
        "",
        "[Node types]",
    ]
    lines.extend(
        f"{name}: {'registered' if present else 'NOT REGISTERED'}"
        for name, present in _registered_node_types(hou).items()
    )
    lines.extend(["", "[Direct output ROPs]"])
    states = _direct_rop_states(hou)
    if not states:
        lines.append("none in the scene")
    for path, values in states:
        lines.append(path)
        lines.extend(f"  {name}: {value}" for name, value in values.items())
    return "\n".join(lines) + "\n"


def copy_support_report(hou_module: Any | None = None) -> str:
    """Copy the support report to the clipboard and return it."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    report = support_report(hou)
    hou.ui.copyTextToClipboard(report)
    hou.ui.setStatusMessage("Copied the Cycles support report to the clipboard")
    return report


def show_about(hou_module: Any | None = None) -> Any:
    """Show the modeless About Cycles for Houdini window."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    try:
        from PySide6 import QtCore, QtWidgets
    except ImportError:
        from PySide2 import QtCore, QtWidgets  # type: ignore[no-redef]
    from . import artist_tools

    summary = package_summary()

    class AboutDialog(QtWidgets.QDialog):
        def __init__(self) -> None:
            super().__init__(hou.qt.mainWindow() if hasattr(hou, "qt") else None)
            self.setWindowTitle("About Cycles for Houdini")
            self.setObjectName(ABOUT_DIALOG_OBJECT_NAME)
            self.setProperty("cycles_package_manifest", summary["manifest_path"])
            self.setAttribute(QtCore.Qt.WA_DeleteOnClose, True)
            self.setMinimumWidth(520)
            form = QtWidgets.QFormLayout()
            rows = (
                ("Package", summary["claim"]),
                ("Built for Houdini", summary["houdini_build"] or "unknown"),
                ("Control commit", summary["control_commit"][:12] or "unknown"),
                ("Renderer commit", summary["renderer_commit"][:12] or "unknown"),
                ("Built", display_time(summary["generated_utc"]) or "unknown"),
                ("Installed", display_time(summary["installed_utc"]) or "unknown"),
            )
            for label, value in rows:
                field = QtWidgets.QLabel(value)
                field.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
                field.setWordWrap(True)
                form.addRow(label, field)
            # A path has no spaces to wrap at, so QLabel breaks it after the
            # drive letter; a read-only field keeps it whole and copyable.
            manifest = QtWidgets.QLineEdit(summary["manifest_path"] or "none")
            manifest.setReadOnly(True)
            manifest.setFrame(False)
            manifest.setCursorPosition(0)
            manifest.setToolTip(summary["manifest_path"])
            form.addRow("Manifest", manifest)
            note = QtWidgets.QLabel(
                "Renderer options live on the Cycles Render Setup and Render Target. "
                "Updates are installed from a new checksummed package."
            )
            note.setWordWrap(True)
            buttons = QtWidgets.QDialogButtonBox()
            copy_button = buttons.addButton("Copy Support Report", QtWidgets.QDialogButtonBox.ActionRole)
            limits_button = buttons.addButton("Known Limitations", QtWidgets.QDialogButtonBox.HelpRole)
            close_button = buttons.addButton(QtWidgets.QDialogButtonBox.Close)
            copy_button.clicked.connect(self._copy_report)
            limits_button.clicked.connect(lambda: artist_tools.open_cycles_help("limitations"))
            close_button.clicked.connect(self.close)
            layout = QtWidgets.QVBoxLayout(self)
            layout.addLayout(form)
            layout.addWidget(note)
            layout.addWidget(buttons)

        def _copy_report(self) -> None:
            try:
                copy_support_report(hou)
            except Exception as exc:
                hou.ui.displayMessage(str(exc), severity=hou.severityType.Error)

    global _ABOUT_DIALOG
    if _ABOUT_DIALOG is not None:
        try:
            _ABOUT_DIALOG.close()
        except Exception:
            pass
    _ABOUT_DIALOG = AboutDialog()
    _ABOUT_DIALOG.show()
    _ABOUT_DIALOG.raise_()
    _ABOUT_DIALOG.activateWindow()
    return _ABOUT_DIALOG
