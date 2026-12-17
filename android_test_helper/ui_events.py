"""Разбор потока ``adb shell uiautomator events`` (AccessibilityEvent).

Основной источник семантики действий: события дают тип действия (клик,
изменение текста, смена окна), класс, текст и content-description,
но не содержат resource-id и границ элементов.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import UiElement

_PREFIX_RE = re.compile(
    r"^(?P<timestamp>\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3})\s+(?P<body>.*)$"
)
_EVENT_TYPE_RE = re.compile(r"EventType:\s*([A-Za-z0-9_]+)")
_PACKAGE_RE = re.compile(r"PackageName:\s*([^;\s\]]+)")
_CLASS_RE = re.compile(r"ClassName:\s*([^;\]]+)")
_TEXT_RE = re.compile(r"Text:\s*\[(.*?)\]", re.S)
_CONTENT_RE = re.compile(r"ContentDescription:\s*([^;\]]*)")
_PASSWORD_RE = re.compile(r"IsPassword:\s*(true|false)", re.I)
_EVENT_TIME_RE = re.compile(r"EventTime:\s*(\d+)")
_ENABLED_RE = re.compile(r"IsEnabled:\s*(true|false)", re.I)

TYPE_VIEW_CLICKED = "TYPE_VIEW_CLICKED"
TYPE_VIEW_LONG_CLICKED = "TYPE_VIEW_LONG_CLICKED"
TYPE_VIEW_TEXT_CHANGED = "TYPE_VIEW_TEXT_CHANGED"
TYPE_VIEW_FOCUSED = "TYPE_VIEW_FOCUSED"
TYPE_WINDOW_STATE_CHANGED = "TYPE_WINDOW_STATE_CHANGED"
TYPE_VIEW_SCROLLED = "TYPE_VIEW_SCROLLED"
TYPE_WINDOW_CONTENT_CHANGED = "TYPE_WINDOW_CONTENT_CHANGED"
TYPE_ANNOUNCEMENT = "TYPE_ANNOUNCEMENT"
TYPE_NOTIFICATION_STATE_CHANGED = "TYPE_NOTIFICATION_STATE_CHANGED"

_KEYBOARD_PACKAGE_MARKERS = (
    "inputmethod",
    "keyboard",
    "gboard",
    "honeyboard",
    "swiftkey",
)


def _clean_value(value: str | None) -> str:
    text = (value or "").strip()
    if not text or text.lower() == "null":
        return ""
    return " ".join(text.split())


@dataclass
class UiEvent:
    event_type: str = ""
    event_time: int = 0
    package: str = ""
    class_name: str = ""
    text: str = ""
    content_desc: str = ""
    is_password: bool = False
    enabled: bool = True
    timestamp: str = ""
    raw_line: str = ""
    resource_id: str = ""
    bounds: tuple[int, int, int, int] = (0, 0, 0, 0)
    clickable: bool = False
    editable: bool = False
    focused: bool = False
    checked: bool = False
    selected: bool = False
    scrollable: bool = False
    window_id: int = 0
    scroll_container: str = ""

    @property
    def short_class(self) -> str:
        return (self.class_name or "").rsplit(".", 1)[-1]

    def to_element(self) -> UiElement:
        return UiElement(
            package=self.package,
            class_name=self.class_name,
            text=self.text,
            content_desc=self.content_desc,
            resource_id=self.resource_id,
            bounds=self.bounds,
            password=self.is_password,
            enabled=self.enabled,
            clickable=self.clickable
            or self.event_type in (TYPE_VIEW_CLICKED, TYPE_VIEW_LONG_CLICKED),
            focused=self.focused or self.event_type == TYPE_VIEW_FOCUSED,
            editable=self.editable,
            checked=self.checked,
            selected=self.selected,
            scrollable=self.scrollable,
        )


def parse_uiautomator_event_line(line: str) -> UiEvent | None:
    """Разобрать одну строку вывода ``uiautomator events``."""
    text = (line or "").strip()
    if not text or "EventType:" not in text:
        return None
    timestamp = ""
    body = text
    prefix = _PREFIX_RE.match(text)
    if prefix:
        timestamp = prefix.group("timestamp")
        body = prefix.group("body")

    event_type_match = _EVENT_TYPE_RE.search(body)
    if not event_type_match:
        return None
    package_match = _PACKAGE_RE.search(body)
    class_match = _CLASS_RE.search(body)
    text_match = _TEXT_RE.search(body)
    content_match = _CONTENT_RE.search(body)
    password_match = _PASSWORD_RE.search(body)
    event_time_match = _EVENT_TIME_RE.search(body)
    enabled_match = _ENABLED_RE.search(body)

    text_value = ""
    if text_match:
        inner = text_match.group(1).strip()
        if inner and inner.lower() != "null":
            text_value = " ".join(inner.split())

    return UiEvent(
        event_type=event_type_match.group(1),
        event_time=int(event_time_match.group(1)) if event_time_match else 0,
        package=_clean_value(package_match.group(1) if package_match else ""),
        class_name=_clean_value(class_match.group(1) if class_match else ""),
        text=text_value,
        content_desc=_clean_value(content_match.group(1) if content_match else ""),
        is_password=bool(
            password_match and password_match.group(1).lower() == "true"
        ),
        enabled=not (enabled_match and enabled_match.group(1).lower() == "false"),
        timestamp=timestamp,
        raw_line=text,
    )


def is_keyboard_package(package: str, target_package: str = "") -> bool:
    package_lower = (package or "").lower()
    if target_package and package_lower == target_package.lower():
        return False
    return any(marker in package_lower for marker in _KEYBOARD_PACKAGE_MARKERS)
