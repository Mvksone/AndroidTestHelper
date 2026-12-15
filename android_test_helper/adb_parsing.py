"""Разбор текстового вывода adb (чистые функции, удобные для тестов)."""

from __future__ import annotations

import re

from .models import AppInfo, Device, TouchConfig

_KNOWN_DEVICE_STATES = {
    "device",
    "offline",
    "unauthorized",
    "recovery",
    "sideload",
    "bootloader",
    "authorizing",
    "connecting",
}

_DEVICE_BLOCK_RE = re.compile(r"^\s*add device\s+\d+:\s*(?P<path>/dev/input/event\d+)\s*$")
_DEVICE_NAME_RE = re.compile(r'^\s*name:\s*"(?P<name>.*)"\s*$')
_ABS_LINE_RE = re.compile(
    r"^\s*(?:ABS\s*\(0003\):\s*)?"
    r"(?P<code>ABS_MT_POSITION_X|ABS_MT_POSITION_Y|ABS_X|ABS_Y)"
    r"\s*:\s*value\s+-?\d+,\s*min\s+(?P<min>-?\d+),\s*max\s+(?P<max>-?\d+)"
)


def parse_devices(output: str) -> list[Device]:
    devices: list[Device] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        if state not in _KNOWN_DEVICE_STATES:
            continue
        attrs: dict[str, str] = {}
        for token in parts[2:]:
            if ":" in token:
                key, value = token.split(":", 1)
                attrs[key] = value
        devices.append(Device(serial=serial, state=state, model=attrs.get("model", "")))
    return devices


def parse_wm_size(output: str) -> tuple[int, int] | None:
    override = re.search(r"Override size:\s*(\d+)x(\d+)", output)
    if override:
        return int(override.group(1)), int(override.group(2))
    physical = re.search(r"Physical size:\s*(\d+)x(\d+)", output)
    if physical:
        return int(physical.group(1)), int(physical.group(2))
    return None


def parse_surface_orientation(output: str) -> int:
    match = re.search(r"SurfaceOrientation:\s*(\d+)", output)
    if match:
        return int(match.group(1)) % 4
    match = re.search(r"mCurrentRotation=ROTATION_(\d+)", output)
    if match:
        return int(match.group(1)) % 4
    match = re.search(r"rotation=ROTATION_(\d+)", output)
    if match:
        return int(match.group(1)) % 4
    return 0


def parse_getevent_capabilities(output: str) -> TouchConfig | None:
    """Выбрать touch-устройство и диапазоны его осей из вывода ``getevent -p``."""
    blocks: list[dict] = []
    current: dict | None = None
    for raw_line in output.splitlines():
        line = raw_line.rstrip()
        block_match = _DEVICE_BLOCK_RE.match(line)
        if block_match:
            current = {"path": block_match.group("path"), "name": "", "axes": {}, "direct": False}
            blocks.append(current)
            continue
        if current is None:
            continue
        name_match = _DEVICE_NAME_RE.match(line)
        if name_match:
            current["name"] = name_match.group("name")
            continue
        if "INPUT_PROP_DIRECT" in line:
            current["direct"] = True
        axis_match = _ABS_LINE_RE.match(line)
        if axis_match:
            current["axes"][axis_match.group("code")] = (
                int(axis_match.group("min")),
                int(axis_match.group("max")),
            )

    best: tuple[int, dict, str, str] | None = None
    for block in blocks:
        axes = block["axes"]
        if "ABS_MT_POSITION_X" in axes and "ABS_MT_POSITION_Y" in axes:
            x_name, y_name = "ABS_MT_POSITION_X", "ABS_MT_POSITION_Y"
        elif "ABS_X" in axes and "ABS_Y" in axes:
            x_name, y_name = "ABS_X", "ABS_Y"
        else:
            continue
        x_min, x_max = axes[x_name]
        y_min, y_max = axes[y_name]
        if x_max <= x_min or y_max <= y_min:
            continue
        score = 10
        if x_name.startswith("ABS_MT"):
            score += 4
        name_lower = block["name"].lower()
        if "touch" in name_lower or "ts" == name_lower or "tp" == name_lower:
            score += 6
        if block["direct"]:
            score += 2
        if best is None or score > best[0]:
            best = (score, block, x_name, y_name)

    if best is None:
        return None
    _, block, x_name, y_name = best
    x_min, x_max = block["axes"][x_name]
    y_min, y_max = block["axes"][y_name]
    return TouchConfig(
        device_path=block["path"],
        name=block["name"],
        x_min=x_min,
        x_max=x_max,
        y_min=y_min,
        y_max=y_max,
        x_axis_name=x_name,
        y_axis_name=y_name,
    )


def parse_package_dump(output: str, package: str) -> AppInfo:
    """Достать versionName/versionCode из ``dumpsys package <package>``."""
    header = re.search(r"Package\s+\[" + re.escape(package) + r"\]", output)
    if not header:
        raise ValueError(
            f"Приложение «{package}» не найдено на устройстве. "
            "Проверьте имя пакета (например, com.example.app)."
        )
    version_name = re.search(r"\bversionName=([^\s]+)", output)
    version_code = re.search(r"\bversionCode=(\d+)", output)
    if not version_name and not version_code:
        raise ValueError(f"Не удалось определить версию приложения «{package}».")
    return AppInfo(
        package=package,
        version_name=version_name.group(1) if version_name else "",
        version_code=version_code.group(1) if version_code else "",
    )


def parse_packages(output: str) -> list[str]:
    packages: set[str] = set()
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("package:"):
            package = line[len("package:") :].strip()
            if package:
                packages.add(package)
    return sorted(packages)
