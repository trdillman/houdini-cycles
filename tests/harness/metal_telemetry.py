# SPDX-License-Identifier: Apache-2.0
"""Activate the native renderer's per-PID Metal allocation publisher for one run."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
import threading
from typing import Iterator, Mapping, MutableMapping

ENVIRONMENT_KEY = "HC_METAL_TELEMETRY_DIR"
_environment_lock = threading.RLock()


def _is_metal(env: Mapping[str, str]) -> bool:
    return env.get("CYCLES_DEVICE", "").upper().split(":", 1)[0].split("+", 1)[0] == "METAL"


def configure_metal_telemetry(env: MutableMapping[str, str], run_directory: Path) -> Path | None:
    """Create a fresh retained packet directory only for an explicit Metal job.

    The engine writes <owning-renderer-pid>.json atomically. Reusing an ambient
    directory could accept an earlier PID's packet, so every invocation gets a
    new directory beneath its receipt directory. The caller retains it with the
    run evidence; this helper never deletes files or directories.
    """
    if not _is_metal(env):
        return None
    run_directory = Path(run_directory).resolve()
    run_directory.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="metal-telemetry-", dir=run_directory))
    env[ENVIRONMENT_KEY] = str(directory)
    return directory


@contextmanager
def metal_telemetry_context(env: Mapping[str, str]) -> Iterator[Path | None]:
    """Give the external sampler the child's packet directory, then restore it.

    The existing sampler reads os.environ. Keep the child environment explicit
    and serialize scopes in this process so simultaneous scopes cannot point a
    sampler at another run. Missing, foreign-PID, future and >2s-old packets are
    still rejected by vram_tracker; activating publication does not qualify it.
    """
    directory = env.get(ENVIRONMENT_KEY)
    if not directory or not _is_metal(env):
        yield None
        return
    with _environment_lock:
        previous = os.environ.get(ENVIRONMENT_KEY)
        os.environ[ENVIRONMENT_KEY] = directory
        try:
            yield Path(directory)
        finally:
            if previous is None:
                os.environ.pop(ENVIRONMENT_KEY, None)
            else:
                os.environ[ENVIRONMENT_KEY] = previous
