"""Контекст открытого экрана: Activity, фрагмент, заголовок и разбор logcat."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass

from .ui_hierarchy import (
    UiSnapshot,
    detect_screen_title,
    element_key,
    field_name,
    looks_like_hint,
)

_COMPONENT_RE = re.compile(
    r"(?<![\w.])([A-Za-z][\w]*(?:\.[\w]+)+)/(\.[A-Za-z0-9_$.]+|[A-Za-z0-9_$.]+)"
)
_THREADTIME_RE = re.compile(
    r"^\s*\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+\s+\d+\s+\d+\s+"
    r"([VDIWEF])\s+(.*?)\s*:\s?(.*)$"
)
_SHORT_RE = re.compile(r"^([VDIWEF])/([^:]+):\s?(.*)$")
_FRAGMENT_RE = re.compile(r"\b([A-Z][A-Za-z0-9_$]*Fragment)\b")
_TOUCH_EVENT_RE = re.compile(
    r"MotionEvent\s*\{\s*action=(ACTION_[A-Z_]+).*?"
    r"\bx\[0\]=(-?\d+(?:\.\d+)?),\s*y\[0\]=(-?\d+(?:\.\d+)?)"
)
_EVENT_TIME_RE = re.compile(r"\beventTime=(\d+)")
_KEY_EVENT_RE = re.compile(
    r"KeyEvent\s*\{\s*action=(ACTION_[A-Z_]+).*?"
    r"\bkeyCode=(KEYCODE_[A-Z0-9_]+).*?\beventTime=(\d+)"
)

_NOISY_TAG_PARTS = (
    "opengl",
    "egl",
    "gralloc",
    "surfaceflinger",
    "bluetooth",
    "wifi",
    "telephony",
    "audioflinger",
    "cameraservice",
    "chatty",
    "statsd",
    "gpu",
    "vulkan",
    "hwui",
    "binder",
)


@dataclass
class ScreenContext:
    title: str = ""
    activity: str = ""
    fragment: str = ""

    @property
    def label(self) -> str:
        return format_context(self.title, self.activity, self.fragment)

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.title, self.activity, self.fragment)


@dataclass
class LogcatEvent:
    """Извлечённые из одной строки logcat сведения."""

    activity: str = ""
    fragment: str = ""
    error: str = ""
    level: str = ""
    tag: str = ""
    message: str = ""


@dataclass
class TouchMotion:
    """Строка MotionEvent из logcat (если приложение её пишет)."""

    action: str
    x: float
    y: float
    event_time: int = 0


@dataclass
class KeyLogEvent:
    """Событие KeyEvent из logcat."""

    action: str
    key_code: str
    event_time: int = 0


def parse_touch_motion(line: str) -> TouchMotion | None:
    """Выделить ACTION_* и координаты первого пальца из строки MotionEvent."""
    match = _TOUCH_EVENT_RE.search(line or "")
    if match is None:
        return None
    try:
        x = float(match.group(2))
        y = float(match.group(3))
    except ValueError:
        return None
    time_match = _EVENT_TIME_RE.search(line or "")
    try:
        event_time = int(time_match.group(1)) if time_match else 0
    except ValueError:
        event_time = 0
    return TouchMotion(action=match.group(1), x=x, y=y, event_time=event_time)


def parse_key_event(line: str) -> KeyLogEvent | None:
    """Выделить KeyEvent (action, keyCode, eventTime) из строки logcat."""
    match = _KEY_EVENT_RE.search(line or "")
    if match is None:
        return None
    try:
        event_time = int(match.group(3))
    except ValueError:
        event_time = 0
    return KeyLogEvent(
        action=match.group(1),
        key_code=match.group(2),
        event_time=event_time,
    )


def activity_short(activity: str) -> str:
    text = (activity or "").strip()
    if not text:
        return ""
    if "/" in text:
        text = text.split("/", 1)[1]
    text = text.lstrip(".")
    return text.rsplit(".", 1)[-1].rsplit("$", 1)[-1]


def fragment_short(fragment: str) -> str:
    text = (fragment or "").strip()
    if not text:
        return ""
    return text.rsplit(".", 1)[-1].rsplit("$", 1)[-1]


def format_context(title: str = "", activity: str = "", fragment: str = "") -> str:
    parts: list[str] = []
    if title:
        parts.append(f"Экран «{title}»")
    elif activity:
        parts.append(f"Экран «{activity_short(activity)}»")
    if fragment:
        parts.append(f"Фрагмент «{fragment_short(fragment)}»")
    return " • ".join(parts)


def step_group_label(step) -> str:
    return format_context(
        getattr(step, "screen_title", ""),
        getattr(step, "activity", ""),
        getattr(step, "fragment", ""),
    )


def _extract_component(text: str, package: str = "") -> str:
    matches = _COMPONENT_RE.findall(text)
    if not matches:
        return ""
    if package:
        for left, right in matches:
            if left == package:
                return f"{left}/{right}"
    for left, right in matches:
        if right.startswith(".") or "Activity" in right:
            return f"{left}/{right}"
    left, right = matches[0]
    return f"{left}/{right}"


def parse_activity_from_dumpsys(output: str, package: str = "") -> str:
    if not output:
        return ""
    precedence = (
        "mResumedActivity",
        "topResumedActivity",
        "ResumedActivity",
        "mFocusedApp",
    )
    for marker in precedence:
        for line in output.splitlines():
            if marker not in line:
                continue
            component = _extract_component(line, package)
            if component:
                return component
    for line in output.splitlines():
        if "ActivityRecord" in line:
            component = _extract_component(line, package)
            if component:
                return component
    return ""


def _is_noisy_tag(tag: str) -> bool:
    lowered = (tag or "").lower()
    if not lowered:
        return False
    return any(part in lowered for part in _NOISY_TAG_PARTS)


def parse_logcat_line(line: str, package: str = "") -> LogcatEvent:
    """Выделить из строки logcat переход экрана, фрагмент и ошибки."""
    text = (line or "").strip()
    if not text:
        return LogcatEvent()
    level = ""
    tag = ""
    message = ""
    match = _THREADTIME_RE.match(text)
    if match:
        level, tag, message = match.group(1), match.group(2).strip(), match.group(3).strip()
    else:
        short = _SHORT_RE.match(text)
        if short:
            level, tag, message = short.group(1), short.group(2).strip(), short.group(3).strip()
        else:
            message = text

    activity = ""
    lowered_message = message.lower()
    if any(
        marker in text
        for marker in (
            "Displayed",
            "START u0",
            "ActivityRecord",
            "mResumedActivity",
            "topResumedActivity",
            "ResumedActivity",
            "mFocusedApp",
        )
    ):
        activity = _extract_component(text, package)

    fragment = ""
    if "fragment" in text.lower():
        fragments = _FRAGMENT_RE.findall(text)
        if fragments:
            fragment = fragments[-1]

    error = ""
    if message:
        is_error = level in ("E", "F") or "fatal exception" in lowered_message
        if is_error and not _is_noisy_tag(tag):
            error = f"{tag}: {message}" if tag else message

    return LogcatEvent(
        activity=activity,
        fragment=fragment,
        error=error,
        level=level,
        tag=tag,
        message=message,
    )


def _normalized_labels(snapshot: UiSnapshot | None) -> set[str]:
    if snapshot is None:
        return set()
    labels: set[str] = set()
    for element in snapshot.elements:
        label = " ".join((element.label or "").split())
        if label:
            labels.add(label)
    return labels


def detect_new_message(
    pre: UiSnapshot | None,
    post: UiSnapshot | None,
    exclude: str = "",
) -> str:
    """Найти новое сообщение/заголовок диалога, появившееся после действия."""
    if post is None:
        return ""
    previous = _normalized_labels(pre)
    markers = (
        "message",
        "error",
        "alert",
        "dialog",
        "snackbar",
        "toast",
        "error_text",
        "textinput_error",
    )
    text_markers = (
        "ошибк",
        "неверн",
        "не удалось",
        "недопустим",
        "обязательн",
        "заполните",
        "коррект",
        "попробуйте",
        "повторите",
        "пожалуйста",
        "не так",
        "неполн",
        "не найден",
        "не может",
        "отсутств",
        "не поддержив",
        "коротк",
        "длинн",
        "проверьте",
        "существует",
        "error",
        "failed",
        "invalid",
        "required",
        "incorrect",
        "denied",
        "something went wrong",
        "try again",
        "not found",
        "unsupported",
        "too short",
        "too long",
    )
    for element in post.elements:
        label = " ".join((element.label or "").split())
        if not label or label in previous or element.is_editable:
            continue
        if exclude and label == exclude:
            continue
        resource_lower = (element.resource_id or "").lower()
        class_lower = (element.class_name or "").lower()
        label_lower = label.lower()
        if not (
            any(marker in resource_lower for marker in markers)
            or any(marker in class_lower for marker in ("dialog", "snackbar", "toast"))
            or any(marker in label_lower for marker in text_markers)
        ):
            continue
        short = element.short_class.lower()
        if any(marker in short for marker in ("button", "checkbox", "switch")):
            continue
        return label
    return ""


def detect_new_elements(
    pre: UiSnapshot | None,
    post: UiSnapshot | None,
    limit: int = 3,
) -> list[str]:
    """Найти новые видимые элементы, появившиеся после предыдущего снимка."""
    if post is None:
        return []
    previous = _normalized_labels(pre)
    ignored_packages = (
        "systemui",
        "inputmethod",
        "keyboard",
        "gboard",
        "honeyboard",
        "swiftkey",
    )
    labels: list[str] = []
    for element in post.elements:
        if element.is_editable:
            continue
        label = " ".join((element.label or "").split())
        if not label or label in previous:
            continue
        package_lower = (element.package or "").lower()
        class_lower = (element.class_name or "").lower()
        if any(marker in package_lower for marker in ignored_packages):
            continue
        if any(marker in class_lower for marker in ignored_packages):
            continue
        if label not in labels:
            labels.append(label)
        if len(labels) >= limit:
            break
    return labels


def detect_new_dialog(pre: UiSnapshot | None, post: UiSnapshot | None) -> str:
    """Найти заголовок нового диалога/модального окна из разницы снимков."""
    if post is None:
        return ""
    previous = _normalized_labels(pre)
    markers = ("dialog", "alert", "popup", "sheet", "modal")
    previous_keys = {element_key(element) for element in (pre.elements if pre else [])}
    new_elements = [
        element
        for element in post.elements
        if element_key(element) not in previous_keys
    ]
    has_dialog_marker = any(
        marker in (element.resource_id or "").lower()
        or marker in (element.class_name or "").lower()
        for element in new_elements
        for marker in markers
    )
    has_dialog_button = any(
        (element.resource_id or "").lower().rsplit("/", 1)[-1]
        in ("button1", "button2", "button3")
        for element in post.elements
        if element_key(element) not in previous_keys
    )
    message = detect_new_message(pre, post)
    if not has_dialog_marker and not (message and has_dialog_button):
        return ""
    candidates = [
        element
        for element in post.elements
        if not element.is_editable
        and not element.clickable
        and " ".join((element.label or "").split())
        and " ".join((element.label or "").split()) not in previous
    ]
    if not candidates:
        return "Диалог"
    preferred = [
        element
        for element in candidates
        if any(
            marker
            in (
                (element.resource_id or "")
                + " "
                + (element.class_name or "")
            ).lower()
            for marker in markers + ("title", "message")
        )
    ]
    chosen = preferred[0] if preferred else candidates[0]
    return " ".join((chosen.label or "").split())


def _field_hint(element) -> str:
    hint = " ".join((element.hint or "").split())
    if hint:
        return hint
    text = " ".join((element.text or "").split())
    if text and looks_like_hint(text):
        return text
    return ""


def detect_form_change(pre: UiSnapshot | None, post: UiSnapshot | None) -> str:
    """Описать изменение формы: режим поля или подсказка изменились."""
    if pre is None or post is None:
        return ""
    pre_fields = pre.editable_elements()
    post_fields = post.editable_elements()
    if not pre_fields and not post_fields:
        return ""
    if len(pre_fields) != len(post_fields):
        def identity(field):
            if field.resource_id:
                return ("id", field.resource_id)
            return (
                "key",
                field.class_name,
                field.content_desc,
                field.hint,
                field.bounds,
            )

        pre_ids = {identity(field) for field in pre_fields}
        post_ids = {identity(field) for field in post_fields}
        added = [
            field for field in post_fields if identity(field) not in pre_ids
        ]
        removed = [
            field for field in pre_fields if identity(field) not in post_ids
        ]
        parts: list[str] = []
        if added:
            names = list(dict.fromkeys(field_name(field) for field in added))
            if len(names) == 1:
                parts.append(f"появилось поле «{names[0]}»")
            else:
                shown = ", ".join(f"«{name}»" for name in names[:5])
                parts.append(f"появились поля: {shown}")
        if removed:
            names = list(dict.fromkeys(field_name(field) for field in removed))
            if len(names) == 1:
                parts.append(f"исчезло поле «{names[0]}»")
            else:
                shown = ", ".join(f"«{name}»" for name in names[:5])
                parts.append(f"исчезли поля: {shown}")
        return "; ".join(parts) or "состав полей формы изменился"
    # Сопоставляем поля по resource-id, иначе по порядку.
    post_by_id = {
        field.resource_id: field for field in post_fields if field.resource_id
    }
    for index, pre_field in enumerate(pre_fields):
        if pre_field.resource_id and pre_field.resource_id in post_by_id:
            post_field = post_by_id[pre_field.resource_id]
        elif index < len(post_fields):
            post_field = post_fields[index]
        else:
            continue
        old_mode = pre_field.field_mode
        new_mode = post_field.field_mode
        if old_mode != new_mode:
            name = field_name(post_field) or field_name(pre_field)
            return f"у поля «{name}»: режим «{old_mode}» → «{new_mode}»"
        old_hint = _field_hint(pre_field)
        new_hint = _field_hint(post_field)
        if old_hint != new_hint:
            value_typed = bool((post_field.text or "").strip()) and not new_hint
            if value_typed:
                continue
            name = field_name(post_field) or field_name(pre_field)
            if new_hint:
                if old_hint:
                    return (
                        f"у поля «{name}»: подсказка "
                        f"«{old_hint}» → «{new_hint}»"
                    )
                return f"у поля «{name}»: появилась подсказка «{new_hint}»"
            return f"у поля «{name}»: подсказка убрана"
        old_input = pre_field.input_mode
        new_input = post_field.input_mode
        if old_input != new_input:
            name = field_name(post_field) or field_name(pre_field)
            return f"у поля «{name}»: тип ввода «{old_input}» → «{new_input}»"
    return ""


def describe_ui_change(
    pre_snapshot: UiSnapshot | None,
    post_snapshot: UiSnapshot | None,
    pre_context: ScreenContext,
    post_context: ScreenContext,
) -> str:
    """Кратко описать, что изменилось на экране после действия."""
    changes = describe_ui_changes(
        pre_snapshot, post_snapshot, pre_context, post_context
    )
    return changes[0] if changes else ""


def describe_ui_changes(
    pre_snapshot: UiSnapshot | None,
    post_snapshot: UiSnapshot | None,
    pre_context: ScreenContext,
    post_context: ScreenContext,
) -> list[str]:
    """Перечислить все заметные изменения экрана после действия."""
    if post_snapshot is None:
        return []
    changes: list[str] = []
    dialog = detect_new_dialog(pre_snapshot, post_snapshot)
    if dialog:
        changes.append(f"открылся диалог «{dialog}»")
    else:
        if post_context.title and post_context.title != pre_context.title:
            changes.append(f"открылся экран «{post_context.title}»")
        if (
            post_context.fragment
            and post_context.fragment != pre_context.fragment
        ):
            changes.append(
                f"открылся фрагмент «{fragment_short(post_context.fragment)}»"
            )
        if (
            post_context.activity
            and post_context.activity != pre_context.activity
        ):
            changes.append(
                f"открылась активность «{activity_short(post_context.activity)}»"
            )
        form_change = detect_form_change(pre_snapshot, post_snapshot)
        if form_change:
            changes.append(form_change)
    message = detect_new_message(pre_snapshot, post_snapshot, exclude=dialog)
    if message:
        changes.append(f"появилось сообщение «{message}»")
    return changes


def merge_result_text(existing: str, addition: str) -> str:
    """Дописать новый результат шага, не повторяя уже записанные детали."""
    first = (existing or "").strip()
    second = (addition or "").strip()
    if not first:
        return second
    if not second:
        return first
    parts = [part.strip() for part in first.split("; ") if part.strip()]
    seen = {part.lower() for part in parts}
    for detail in second.split("; "):
        detail = detail.strip()
        if not detail or detail.lower() in seen:
            continue
        parts.append(detail)
        seen.add(detail.lower())
    return "; ".join(parts)


class ScreenTracker:
    """Потокобезопасное состояние открытого экрана/фрагмента."""

    def __init__(self, package: str = "") -> None:
        self._package = (package or "").strip()
        self._lock = threading.RLock()
        self._context = ScreenContext()

    def reset(self) -> None:
        with self._lock:
            self._context = ScreenContext()

    def context(self) -> ScreenContext:
        with self._lock:
            return ScreenContext(
                title=self._context.title,
                activity=self._context.activity,
                fragment=self._context.fragment,
            )

    def update_from_ui(self, snapshot: UiSnapshot, display=None) -> str:
        title = detect_screen_title(snapshot, display, self._package)
        if title:
            with self._lock:
                self._context.title = title
        return title

    def set_activity(self, activity: str) -> None:
        if not activity:
            return
        with self._lock:
            if activity != self._context.activity:
                self._context.activity = activity
                self._context.fragment = ""

    def set_title(self, title: str) -> None:
        value = " ".join((title or "").split())
        if not value:
            return
        with self._lock:
            self._context.title = value

    def apply_event(self, event: LogcatEvent) -> None:
        with self._lock:
            if event.activity and event.activity != self._context.activity:
                self._context.activity = event.activity
                self._context.fragment = ""
            if event.fragment:
                self._context.fragment = event.fragment

    def feed_logcat(self, line: str) -> LogcatEvent:
        event = parse_logcat_line(line, self._package)
        self.apply_event(event)
        return event
