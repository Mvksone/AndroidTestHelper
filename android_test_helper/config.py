"""Настройки приложения и поиск adb."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from dataclasses import asdict, dataclass, fields
from pathlib import Path


@dataclass
class AppConfig:
    adb_path: str = ""
    device_serial: str = ""
    package_name: str = ""
    project_path: str = ""
    export_dir: str = ""
    platform_version: str = ""
    configuration: str = ""
    ib_type: str = ""
    login_password: str = ""
    dt_path: str = ""


def default_config_path() -> Path:
    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "AndroidTestHelper" / "settings.json"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "AndroidTestHelper" / "settings.json"


def load_config(path: str | os.PathLike[str] | None = None) -> AppConfig:
    config_path = Path(path) if path else default_config_path()
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return AppConfig()
    if not isinstance(raw, dict):
        return AppConfig()
    known = {item.name for item in fields(AppConfig)}
    values = {key: str(value) for key, value in raw.items() if key in known and value is not None}
    return AppConfig(**values)


def save_config(config: AppConfig, path: str | os.PathLike[str] | None = None) -> Path:
    config_path = Path(path) if path else default_config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = config_path.with_name(config_path.name + ".tmp")
    tmp_path.write_text(json.dumps(asdict(config), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, config_path)
    return config_path


def _adb_candidate(path: Path) -> str | None:
    try:
        if path.is_dir():
            for name in ("adb.exe", "adb"):
                candidate = path / name
                if candidate.is_file():
                    return str(candidate)
            return None
        if path.is_file():
            return str(path)
    except OSError:
        return None
    return None


def resolve_adb(value: str | None) -> str | None:
    """Проверить конкретный путь к adb (или имя команды в PATH)."""
    if not value:
        return None
    text = str(value).strip().strip('"')
    if not text:
        return None
    expanded = Path(os.path.expandvars(os.path.expanduser(text)))
    found = _adb_candidate(expanded)
    if found:
        return found
    if os.name == "nt" and expanded.suffix == "":
        found = _adb_candidate(expanded.with_suffix(".exe"))
        if found:
            return found
    if not expanded.is_absolute():
        which = shutil.which(text)
        if which:
            return which
    return None


def _android_studio_sdk_roots() -> list[Path]:
    """Пути к SDK из настроек Android Studio (AndroidStudio*/options/android.sdk.path.xml)."""
    roots: list[Path] = []
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return roots
    google_dir = Path(appdata) / "Google"
    try:
        configs = sorted(google_dir.glob("AndroidStudio*/options/android.sdk.path.xml"))
    except OSError:
        return roots
    for config in configs:
        try:
            text = config.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        match = re.search(r'androidSdkAbsolutePath"\s+value="([^"]+)"', text)
        if match:
            roots.append(Path(match.group(1)))
    return roots


def find_adb() -> str | None:
    """Найти adb в PATH, переменных Android SDK и типичных местах установки."""
    candidates: list[str] = []
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        root = os.environ.get(var)
        if root:
            candidates.append(str(Path(root) / "platform-tools" / ("adb.exe" if os.name == "nt" else "adb")))
    which = shutil.which("adb")
    if which:
        candidates.append(which)

    home = Path.home()
    local_appdata = os.environ.get("LOCALAPPDATA")
    common_roots: list[Path] = []
    if local_appdata:
        common_roots.append(Path(local_appdata) / "Android" / "Sdk")
    common_roots.extend(_android_studio_sdk_roots())
    common_roots.extend(
        [
            home / "AppData" / "Local" / "Android" / "Sdk",
            home / "Android" / "Sdk",
            Path("C:/Android/Sdk"),
            Path("C:/Android"),
            Path("C:/ProgramData/chocolatey/bin"),
        ]
    )
    for root in common_roots:
        for name in ("platform-tools/adb.exe", "platform-tools/adb", "adb.exe", "adb"):
            candidates.append(str(root / name))

    for candidate in candidates:
        resolved = resolve_adb(candidate)
        if resolved:
            return resolved
    return None
