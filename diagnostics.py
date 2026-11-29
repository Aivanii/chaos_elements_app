from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import TextIO


def diagnostic_log_candidates() -> list[Path]:
    candidates: list[Path] = []
    if sys.platform == "darwin":
        candidates.append(Path.home() / "Library" / "Logs" / "ChaosElements" / "chaos_elements.log")
    elif os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            candidates.append(Path(local_app_data) / "ChaosElements" / "Logs" / "chaos_elements.log")
        candidates.append(Path(tempfile.gettempdir()) / "ChaosElements" / "Logs" / "chaos_elements.log")
        candidates.append(Path.home() / "ChaosElements" / "Logs" / "chaos_elements.log")
    else:
        candidates.append(Path.home() / ".chaos_elements" / "chaos_elements.log")

    candidates.append(Path(tempfile.gettempdir()) / "ChaosElements" / "Logs" / "chaos_elements.log")
    candidates.append(Path.home() / "ChaosElements" / "Logs" / "chaos_elements.log")

    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = os.path.normcase(str(path))
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def open_diagnostic_log() -> tuple[Path | None, TextIO | None, list[str]]:
    errors: list[str] = []
    for path in diagnostic_log_candidates():
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            stream = path.open("a", encoding="utf-8", buffering=1)
            return path, stream, errors
        except OSError as exc:
            errors.append(f"{path}: {type(exc).__name__}: {exc}")
    return None, None, errors


def diagnostic_log_path() -> Path:
    path, stream, _errors = open_diagnostic_log()
    if stream is not None:
        stream.close()
    if path is not None:
        return path
    return Path(tempfile.gettempdir()) / "ChaosElements" / "Logs" / "chaos_elements.log"
