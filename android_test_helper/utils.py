"""Вспомогательные функции, не зависящие от Tkinter."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

# Не показывать консольные окна дочерних процессов на Windows.
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def hidden_subprocess_kwargs() -> dict:
    if CREATE_NO_WINDOW:
        return {"creationflags": CREATE_NO_WINDOW}
    return {}


def format_datetime(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.astimezone()
    base = value.strftime("%d.%m.%Y %H:%M:%S")
    offset = value.utcoffset()
    if offset is not None:
        total = int(offset.total_seconds())
        sign = "+" if total >= 0 else "-"
        total = abs(total)
        return f"{base} UTC{sign}{total // 3600:02d}:{(total % 3600) // 60:02d}"
    zone = value.tzname()
    return f"{base} {zone}".strip() if zone else base


def format_time(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.astimezone()
    return value.strftime("%H:%M:%S")


def format_elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def safe_filename(value: str, fallback: str = "report") -> str:
    """Безопасное имя папки/файла для Windows и Unix."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value or "").strip("._-")
    return (cleaned or fallback)[:64]


def open_path(path: str | os.PathLike[str]) -> None:
    """Открыть файл или папку системным приложением."""
    target = str(path)
    if sys.platform.startswith("win"):
        os.startfile(target)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target])


def plural_ru(number: int, one: str, few: str, many: str) -> str:
    mod10 = number % 10
    mod100 = number % 100
    if mod10 == 1 and mod100 != 11:
        return one
    if 2 <= mod10 <= 4 and not 12 <= mod100 <= 14:
        return few
    return many


def steps_word(number: int) -> str:
    return plural_ru(number, "шаг", "шага", "шагов")


def default_export_parent() -> Path:
    documents = Path.home() / "Documents"
    if documents.is_dir():
        return documents / "AndroidTestHelper"
    return Path.home() / "AndroidTestHelper"


def ensure_directory(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path
