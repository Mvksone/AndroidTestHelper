"""Модели данных Android Test Helper."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


def now_local() -> datetime:
    """Текущее локальное время с часовым поясом."""
    return datetime.now().astimezone()


@dataclass
class Device:
    """Подключённое ADB-устройство (обычно эмулятор)."""

    serial: str
    state: str
    model: str = ""

    @property
    def is_online(self) -> bool:
        return self.state == "device"

    @property
    def label(self) -> str:
        label = self.serial
        if self.model:
            label += f" — {self.model}"
        if self.state != "device":
            label += f" [{self.state}]"
        return label


@dataclass
class AndroidInfo:
    version: str = ""
    api_level: str = ""
    model: str = ""


@dataclass
class AppInfo:
    package: str = ""
    version_name: str = ""
    version_code: str = ""


@dataclass
class GitInfo:
    repo_path: str = ""
    branch: str = ""
    commit: str = ""
    short_commit: str = ""
    dirty: bool | None = None
    error: str = ""

    @property
    def available(self) -> bool:
        return bool(self.commit)


@dataclass
class TouchConfig:
    """Параметры touch-устройства из ``getevent -p``."""

    device_path: str = ""
    name: str = ""
    x_min: float = 0
    x_max: float = 32767
    y_min: float = 0
    y_max: float = 32767
    x_axis_name: str = "ABS_MT_POSITION_X"
    y_axis_name: str = "ABS_MT_POSITION_Y"


@dataclass
class DisplayInfo:
    """Экран в естественной ориентации и текущий поворот (0..3)."""

    natural_width: int
    natural_height: int
    rotation: int = 0

    @property
    def width(self) -> int:
        return self.natural_height if self.rotation in (1, 3) else self.natural_width

    @property
    def height(self) -> int:
        return self.natural_width if self.rotation in (1, 3) else self.natural_height


@dataclass
class Step:
    """Один шаг сценария."""

    action: str
    description: str
    timestamp: datetime = field(default_factory=now_local)
    screenshot_path: str | None = None
    element: "UiElement | None" = None
    input_text: str = ""
    input_field: str = ""
    raw_only: bool = False
    screen_title: str = ""
    activity: str = ""
    fragment: str = ""
    result: str = ""
    custom_description: str = ""


@dataclass
class UiElement:
    """Элемент интерфейса из иерархии UIAutomator."""

    package: str = ""
    class_name: str = ""
    text: str = ""
    resource_id: str = ""
    content_desc: str = ""
    hint: str = ""
    bounds: tuple[int, int, int, int] = (0, 0, 0, 0)
    clickable: bool = False
    long_clickable: bool = False
    scrollable: bool = False
    focusable: bool = False
    focused: bool = False
    enabled: bool = True
    selected: bool = False
    checked: bool = False
    checkable: bool = False
    password: bool = False
    editable: bool = False
    mode_text: str = ""

    @property
    def left(self) -> int:
        return self.bounds[0]

    @property
    def top(self) -> int:
        return self.bounds[1]

    @property
    def right(self) -> int:
        return self.bounds[2]

    @property
    def bottom(self) -> int:
        return self.bounds[3]

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def area(self) -> int:
        return self.width * self.height

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2

    @property
    def short_class(self) -> str:
        return (self.class_name or "").rsplit(".", 1)[-1]

    @property
    def resource_short(self) -> str:
        value = self.resource_id or ""
        for separator in ("/", ":"):
            if separator in value:
                value = value.rsplit(separator, 1)[-1]
        return value

    @property
    def label(self) -> str:
        """Видимая подпись элемента: текст, content-desc или hint."""
        for value in (self.text, self.content_desc, self.hint):
            text = " ".join((value or "").split())
            if text:
                return text
        return ""

    @property
    def is_editable(self) -> bool:
        if self.editable:
            return True
        short = self.short_class.lower()
        class_lower = (self.class_name or "").lower()
        return (
            "edittext" in short
            or "autocompletetextview" in short
            or "textinput" in class_lower
        )

    @property
    def input_mode(self) -> str:
        """Назначение/режим поля ввода по паролю, подсказке и resource-id."""
        tokens = " ".join(
            value
            for value in (self.resource_short, self.hint, self.content_desc)
            if value
        ).lower()
        if self.password or any(
            token in tokens for token in ("password", "passwd", "pwd", "пароль")
        ):
            return "пароль"
        if any(token in tokens for token in ("email", "e-mail", "mail", "почта")):
            return "email"
        if any(token in tokens for token in ("phone", "tel", "телефон")):
            return "телефон"
        if any(
            token in tokens
            for token in (
                "number",
                "numeric",
                "digit",
                "otp",
                "pin",
                "code",
                "число",
                "цифр",
                "код",
                "номер",
            )
        ):
            return "число"
        if any(token in tokens for token in ("search", "поиск")):
            return "поиск"
        return "текст"

    @property
    def field_mode(self) -> str:
        """Режим поля по кнопке в конце поля (SelectList/Input/другое)."""
        raw = (self.mode_text or "").strip().lower().replace(" ", "")
        if raw:
            if "selectlist" in raw or "список" in raw or "select" in raw:
                return "список"
            if "input" in raw or "ввод" in raw:
                return "ввод"
            if "other" in raw or "другое" in raw:
                return "другое"
            return "другое"
        return self.input_mode

    def contains(self, x: float, y: float) -> bool:
        return self.left <= x <= self.right and self.top <= y <= self.bottom

    def intersects(self, x1: float, y1: float, x2: float, y2: float) -> bool:
        left = min(x1, x2)
        right = max(x1, x2)
        top = min(y1, y2)
        bottom = max(y1, y2)
        return not (self.right < left or self.left > right or self.bottom < top or self.top > bottom)


@dataclass
class ReportMeta:
    """Шапка баг-репорта и дополнительные сведения."""

    title: str = ""
    description: str = ""
    generated_at: datetime = field(default_factory=now_local)
    android_version: str = ""
    api_level: str = ""
    device_model: str = ""
    device_serial: str = ""
    package_name: str = ""
    app_version_name: str = ""
    app_version_code: str = ""
    branch: str = ""
    commit: str = ""
    commit_short: str = ""
    repo_path: str = ""
    working_tree_dirty: bool | None = None
    platform_version: str = ""
    configuration: str = ""
    ib_type: str = ""
    login_password: str = ""
    dt_path: str = ""
    expected_result: str = ""
    actual_result: str = ""
