"""Lazy Qt binding selection for supported Houdini builds."""

from __future__ import annotations

from typing import Any


def qt_core() -> Any:
    try:
        from PySide2 import QtCore
    except ImportError:
        from PySide6 import QtCore
    return QtCore


def qt_widgets() -> Any:
    try:
        from PySide2 import QtWidgets
    except ImportError:
        from PySide6 import QtWidgets
    return QtWidgets


def qt_core_widgets() -> tuple[Any, Any]:
    try:
        from PySide2 import QtCore, QtWidgets
    except ImportError:
        from PySide6 import QtCore, QtWidgets
    return QtCore, QtWidgets
