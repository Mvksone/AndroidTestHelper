"""Разбор потока ``adb shell getevent -lt`` в человекочитаемые шаги.

Поддерживаются multi-touch protocol B (ABS_MT_SLOT / ABS_MT_TRACKING_ID),
protocol A (SYN_MT_REPORT) и простые одно-касательные устройства
(ABS_X / ABS_Y + BTN_TOUCH).
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass

from .models import DisplayInfo, TouchConfig
from .utils import plural_ru

# Linux input event types.
EV_SYN = 0x00
EV_KEY = 0x01
EV_ABS = 0x03

# Коды осей и синхронизации.
ABS_X = 0x00
ABS_Y = 0x01
ABS_MT_SLOT = 0x2F
ABS_MT_POSITION_X = 0x35
ABS_MT_POSITION_Y = 0x36
ABS_MT_TRACKING_ID = 0x39
BTN_TOUCH = 0x14A
SYN_REPORT = 0x00
SYN_MT_REPORT = 0x02

# Навигационные и служебные клавиши, которые имеет смысл фиксировать как шаг.
KEY_LABELS = {
    "KEY_BACK": "Назад",
    "KEY_HOME": "Домой",
    "KEY_APP_SWITCH": "Недавние приложения",
    "KEY_MENU": "Меню",
    "KEY_SEARCH": "Поиск",
    "KEY_ENTER": "Enter",
    "KEY_SPACE": "Пробел",
    "KEY_DELETE": "Delete",
    "KEY_ESC": "Escape",
    "KEY_DPAD_UP": "Вверх",
    "KEY_DPAD_DOWN": "Вниз",
    "KEY_DPAD_LEFT": "Влево",
    "KEY_DPAD_RIGHT": "Вправо",
    "KEY_VOLUMEUP": "Громкость +",
    "KEY_VOLUMEDOWN": "Громкость −",
    "KEY_POWER": "Питание",
    "KEY_CAMERA": "Камера",
}

_KEYCODE_ALIASES = {
    "KEYCODE_APP_SWITCH": "KEY_APP_SWITCH",
    "KEYCODE_ESCAPE": "KEY_ESC",
    "KEYCODE_VOLUME_UP": "KEY_VOLUMEUP",
    "KEYCODE_VOLUME_DOWN": "KEY_VOLUMEDOWN",
}


def key_label_for_code(code: str) -> str:
    """Человекочитаемая подпись для KEY_* или KEYCODE_* из getevent/logcat."""
    key = (code or "").strip()
    if key in ("KEY_SPACE", "KEYCODE_SPACE", "KEYCODE_DEL"):
        # Пробел/Backspace — это текст, а не служебная кнопка.
        return ""
    if key in KEY_LABELS:
        return KEY_LABELS[key]
    alias = _KEYCODE_ALIASES.get(key)
    if alias is not None:
        return KEY_LABELS.get(alias, "")
    if key.startswith("KEYCODE_"):
        return KEY_LABELS.get("KEY_" + key[len("KEYCODE_"):], "")
    return ""

_SHIFT_KEYS = {"KEY_LEFTSHIFT", "KEY_RIGHTSHIFT"}

# Пары «обычный символ / символ с Shift» для аппаратной клавиатуры.
_SYMBOL_KEYS: dict[str, tuple[str, str]] = {
    "KEY_1": ("1", "!"),
    "KEY_2": ("2", "@"),
    "KEY_3": ("3", "#"),
    "KEY_4": ("4", "$"),
    "KEY_5": ("5", "%"),
    "KEY_6": ("6", "^"),
    "KEY_7": ("7", "&"),
    "KEY_8": ("8", "*"),
    "KEY_9": ("9", "("),
    "KEY_0": ("0", ")"),
    "KEY_MINUS": ("-", "_"),
    "KEY_EQUAL": ("=", "+"),
    "KEY_LEFTBRACE": ("[", "{"),
    "KEY_RIGHTBRACE": ("]", "}"),
    "KEY_SEMICOLON": (";", ":"),
    "KEY_APOSTROPHE": ("'", '"'),
    "KEY_GRAVE": ("`", "~"),
    "KEY_BACKSLASH": ("\\", "|"),
    "KEY_COMMA": (",", "<"),
    "KEY_DOT": (".", ">"),
    "KEY_SLASH": ("/", "?"),
}

_TIMESTAMP_RE = re.compile(r"^\[\s*(?P<ts>\d+(?:\.\d+)?)\s*\]\s*")
_DEVICE_PREFIX_RE = re.compile(r"^/dev/input/event\d+:\s*")
_VALUES = {"UP": 0, "DOWN": 1, "REPEAT": 2}
_LINE_RE = re.compile(
    r"^(?P<type>EV_[A-Z0-9_]+)\s+(?P<code>[A-Z0-9_]+)\s+"
    r"(?P<first>[0-9a-fA-F]+|[A-Z]+)"
    r"(?:\s+(?P<second>[-+]?\d+|[A-Z]+))?\s*$"
)


@dataclass
class Gesture:
    """Готовый шаг, выделенный из потока событий."""

    action: str
    description: str
    start: tuple[int, int] | None = None
    end: tuple[int, int] | None = None
    text: str = ""
    duration: float = 0.0
    fingers: int = 1
    event_time: float = 0.0


@dataclass
class _Finger:
    start_ts: float
    end_ts: float | None = None
    start_x: float = 0.0
    start_y: float = 0.0
    last_x: float = 0.0
    last_y: float = 0.0
    max_distance: float = 0.0
    initialized: bool = False


def parse_getevent_line(line: str) -> tuple[str, str, int, float | None] | None:
    """Разобрать одну строку ``getevent -lt``.

    Возвращает ``(тип, код, значение, timestamp)`` или ``None`` для служебных
    строк (список устройств, сообщения об ошибках).
    """
    text = line.strip()
    if not text:
        return None
    ts: float | None = None
    match = _DEVICE_PREFIX_RE.match(text)
    if match:
        text = text[match.end() :]
    match = _TIMESTAMP_RE.match(text)
    if match:
        ts = float(match.group("ts"))
        text = text[match.end() :]
    match = _DEVICE_PREFIX_RE.match(text)
    if match:
        text = text[match.end() :]
    match = _LINE_RE.match(text)
    if not match:
        return None

    event_type = match.group("type").upper()
    code = match.group("code").upper()
    first = match.group("first")
    second = match.group("second")
    if second is not None:
        if second.lstrip("+-").isdigit():
            value = int(second)
        elif second.upper() in _VALUES:
            value = _VALUES[second.upper()]
        else:
            return None
    elif first.upper() in _VALUES:
        value = _VALUES[first.upper()]
    else:
        value = int(first, 16)
        if value >= 0x80000000:
            value -= 0x100000000
    return event_type, code, value, ts


class GetEventParser:
    """Потоковый парсер событий touch-экрана и клавиш."""

    LONG_PRESS_SECONDS = 0.7

    def __init__(self, display: DisplayInfo, touch: TouchConfig | None = None) -> None:
        self.display = display
        self.touch = touch or TouchConfig()
        if touch is None:
            self._mode: str | None = None
        else:
            self._mode = "mt" if self.touch.x_axis_name.startswith("ABS_MT") else "single"
        self._mt_protocol = "b"

        self._now = 0.0
        self._gesture: list[_Finger] = []
        self._active: dict[int, _Finger] = {}
        self._slot = 0
        self._slot_x: dict[int, float] = {}
        self._slot_y: dict[int, float] = {}
        self._slot_fresh: set[int] = set()

        # Protocol A.
        self._a_current_x = 0.0
        self._a_current_y = 0.0
        self._a_frame: list[tuple[float, float]] = []
        self._a_active: list[_Finger] = []

        # Простое одно-касательное устройство.
        self._single_x = 0.0
        self._single_y = 0.0
        self._single_finger: _Finger | None = None

        # Ввод с аппаратной клавиатуры.
        self._shift = False
        self._text_buffer = ""

    # ------------------------------------------------------------------ публичный интерфейс
    def feed(self, line: str) -> list[Gesture]:
        parsed = parse_getevent_line(line)
        if parsed is None:
            return []
        event_type, code, value, ts = parsed
        self._now = ts if ts is not None else time.monotonic()
        now = self._now

        if event_type == "EV_SYN":
            gestures = self._handle_syn(code)
        elif event_type == "EV_KEY":
            gestures = self._handle_key(code, value, now)
        elif event_type == "EV_ABS":
            gestures = self._handle_abs(code, value)
        else:
            gestures = []
        for gesture in gestures:
            if not gesture.event_time:
                gesture.event_time = now
        return gestures

    # ------------------------------------------------------------------ обработчики
    def _handle_syn(self, code: str) -> list[Gesture]:
        if code == "SYN_MT_REPORT":
            if self._mode is None:
                self._mode = "mt"
            if self._mode != "mt":
                return []
            self._mt_protocol = "a"
            self._a_frame.append((self._a_current_x, self._a_current_y))
            return []
        if code == "SYN_REPORT":
            if self._mode == "single":
                self._update_single_finger()
                return []
            if self._mode == "mt":
                if self._mt_protocol == "a":
                    return self._finish_a_frame()
                return self._finish_b_frame()
            return []
        return []

    def _handle_key(self, code: str, value: int, now: float) -> list[Gesture]:
        if code == "BTN_TOUCH":
            if self._mode is None:
                self._mode = "single"
            if self._mode != "single":
                return []
            if value == 1:
                if self._single_finger is not None:
                    return []
                x, y = self._map(self._single_x, self._single_y)
                finger = _Finger(start_ts=now, initialized=True, start_x=x, start_y=y, last_x=x, last_y=y)
                self._single_finger = finger
                self._gesture.append(finger)
            elif value == 0 and self._single_finger is not None:
                self._update_single_finger()
                finger = self._single_finger
                self._single_finger = None
                finger.end_ts = now
                return self._finish_if_idle()
            return []
        if code in _SHIFT_KEYS:
            if value == 1:
                self._shift = True
            elif value == 0:
                self._shift = False
            return []
        if code == "KEY_TAB":
            # Tab переводит фокус между полями, а не является действием сценария.
            # Буфер текста сбрасываем, чтобы значения разных полей не склеились.
            if value == 1:
                self._text_buffer = ""
                return [Gesture("tab", "Tab")]
            return []
        if code == "KEY_BACKSPACE":
            if not self._text_buffer:
                return []
            if value == 1:
                self._text_buffer = self._text_buffer[:-1]
                return [self._text_gesture()]
            return []
        char = self._char_for_key(code, value)
        if char is not None:
            self._text_buffer += char
            return [self._text_gesture()]
        label = KEY_LABELS.get(code)
        if label and value == 1:
            # Служебная клавиша завершает текущую порцию текста.
            self._text_buffer = ""
            return [Gesture("key", f"Нажата кнопка: {label}")]
        return []

    def _char_for_key(self, code: str, value: int) -> str | None:
        if value not in (1, 2):
            return None
        if code == "KEY_SPACE":
            return " "
        if len(code) == 5 and code.startswith("KEY_") and code[4].isalpha():
            letter = code[4].lower()
            return letter.upper() if self._shift else letter
        if code in _SYMBOL_KEYS:
            normal, shifted = _SYMBOL_KEYS[code]
            return shifted if self._shift else normal
        return None

    def _text_gesture(self) -> Gesture:
        return Gesture(
            "input",
            f"Ввод текста: «{self._text_buffer}»",
            text=self._text_buffer,
        )

    def _handle_abs(self, code: str, value: int) -> list[Gesture]:
        if code in ("ABS_MT_POSITION_X", "ABS_MT_POSITION_Y", "ABS_MT_SLOT", "ABS_MT_TRACKING_ID"):
            if self._mode is None:
                self._mode = "mt"
            if self._mode != "mt":
                return []
            if code == "ABS_MT_SLOT":
                self._slot = value
            elif code == "ABS_MT_POSITION_X":
                self._slot_x[self._slot] = float(value)
                self._a_current_x = float(value)
                self._slot_fresh.add(self._slot)
            elif code == "ABS_MT_POSITION_Y":
                self._slot_y[self._slot] = float(value)
                self._a_current_y = float(value)
                self._slot_fresh.add(self._slot)
            elif code == "ABS_MT_TRACKING_ID":
                if value >= 0:
                    old = self._active.get(self._slot)
                    if old is not None:
                        old.end_ts = self._now
                    finger = _Finger(start_ts=self._now)
                    self._active[self._slot] = finger
                    self._gesture.append(finger)
                else:
                    finger = self._active.pop(self._slot, None)
                    if finger is not None:
                        finger.end_ts = self._now
            return []
        if code in ("ABS_X", "ABS_Y"):
            if self._mode is None:
                self._mode = "single"
            if self._mode != "single":
                return []
            if code == "ABS_X":
                self._single_x = float(value)
            else:
                self._single_y = float(value)
            return []
        return []

    # ------------------------------------------------------------------ кадры multi-touch
    def _finish_b_frame(self) -> list[Gesture]:
        for slot, finger in self._active.items():
            if slot not in self._slot_fresh:
                continue
            raw_x = self._slot_x.get(slot)
            raw_y = self._slot_y.get(slot)
            if raw_x is None or raw_y is None:
                continue
            x, y = self._map(raw_x, raw_y)
            if finger.initialized:
                self._move_finger(finger, x, y)
            else:
                self._init_finger(finger, x, y)
        self._slot_fresh.clear()
        if not self._active and self._gesture:
            return self._finish_if_idle()
        return []

    def _finish_a_frame(self) -> list[Gesture]:
        frame = self._a_frame
        self._a_frame = []
        if frame:
            for index, (raw_x, raw_y) in enumerate(frame):
                x, y = self._map(raw_x, raw_y)
                if index < len(self._a_active):
                    self._move_finger(self._a_active[index], x, y)
                else:
                    finger = _Finger(start_ts=self._now)
                    self._init_finger(finger, x, y)
                    self._a_active.append(finger)
                    self._gesture.append(finger)
            if len(self._a_active) > len(frame):
                for finger in self._a_active[len(frame) :]:
                    finger.end_ts = self._now
                self._a_active = self._a_active[: len(frame)]
        else:
            for finger in self._a_active:
                finger.end_ts = self._now
            self._a_active = []
        if not self._a_active and self._gesture:
            return self._finish_if_idle()
        return []

    def _update_single_finger(self) -> None:
        if self._single_finger is None:
            return
        x, y = self._map(self._single_x, self._single_y)
        if self._single_finger.initialized:
            self._move_finger(self._single_finger, x, y)
        else:
            self._init_finger(self._single_finger, x, y)

    def _finish_if_idle(self) -> list[Gesture]:
        gesture = self._finalize_gesture()
        return [gesture] if gesture is not None else []

    # ------------------------------------------------------------------ работа с пальцами
    @staticmethod
    def _init_finger(finger: _Finger, x: float, y: float) -> None:
        finger.start_x = x
        finger.start_y = y
        finger.last_x = x
        finger.last_y = y
        finger.max_distance = 0.0
        finger.initialized = True

    @staticmethod
    def _move_finger(finger: _Finger, x: float, y: float) -> None:
        finger.last_x = x
        finger.last_y = y
        distance = math.hypot(x - finger.start_x, y - finger.start_y)
        if distance > finger.max_distance:
            finger.max_distance = distance

    def _map(self, raw_x: float, raw_y: float) -> tuple[float, float]:
        touch = self.touch
        x_span = touch.x_max - touch.x_min
        y_span = touch.y_max - touch.y_min
        nx = 0.5 if x_span <= 0 else (raw_x - touch.x_min) / x_span
        ny = 0.5 if y_span <= 0 else (raw_y - touch.y_min) / y_span
        nx = min(1.0, max(0.0, nx))
        ny = min(1.0, max(0.0, ny))

        max_x = max(0, self.display.natural_width - 1)
        max_y = max(0, self.display.natural_height - 1)
        natural_x = nx * max_x
        natural_y = ny * max_y
        rotation = self.display.rotation % 4
        if rotation == 1:
            x, y = natural_y, max_x - natural_x
        elif rotation == 2:
            x, y = max_x - natural_x, max_y - natural_y
        elif rotation == 3:
            x, y = max_y - natural_y, natural_x
        else:
            x, y = natural_x, natural_y
        x = min(self.display.width - 1, max(0.0, x))
        y = min(self.display.height - 1, max(0.0, y))
        return x, y

    # ------------------------------------------------------------------ классификация
    def _finalize_gesture(self) -> Gesture | None:
        # Касание завершает порцию ввода с аппаратной клавиатуры.
        self._text_buffer = ""
        fingers = [finger for finger in self._gesture if finger.initialized]
        self._gesture = []
        self._active.clear()
        self._a_active = []
        if not fingers:
            return None

        if len(fingers) == 1:
            finger = fingers[0]
            start_x = round(finger.start_x)
            start_y = round(finger.start_y)
            end_x = round(finger.last_x)
            end_y = round(finger.last_y)
            start_x, start_y, end_x, end_y = self._clamp_points(start_x, start_y, end_x, end_y)
            duration = max(0.0, (finger.end_ts or finger.start_ts) - finger.start_ts)
            end_distance = math.hypot(finger.last_x - finger.start_x, finger.last_y - finger.start_y)
            movement = max(finger.max_distance, end_distance)
            slop = max(24.0, min(self.display.width, self.display.height) * 0.025)

            if movement > slop:
                return Gesture(
                    "swipe",
                    f"Свайп: ({start_x}, {start_y}) → ({end_x}, {end_y})",
                    start=(start_x, start_y),
                    end=(end_x, end_y),
                    duration=duration,
                )
            if duration >= self.LONG_PRESS_SECONDS:
                duration_text = f"{duration:.1f}".replace(".", ",")
                return Gesture(
                    "long_press",
                    f"Долгое нажатие: ({start_x}, {start_y}), {duration_text} с",
                    start=(start_x, start_y),
                    end=(start_x, start_y),
                    duration=duration,
                )
            return Gesture(
                "tap",
                f"Тап: ({start_x}, {start_y})",
                start=(start_x, start_y),
                end=(start_x, start_y),
                duration=duration,
            )

        center_start_x = round(sum(f.start_x for f in fingers) / len(fingers))
        center_start_y = round(sum(f.start_y for f in fingers) / len(fingers))
        center_end_x = round(sum(f.last_x for f in fingers) / len(fingers))
        center_end_y = round(sum(f.last_y for f in fingers) / len(fingers))
        center_start_x, center_start_y, center_end_x, center_end_y = self._clamp_points(
            center_start_x, center_start_y, center_end_x, center_end_y
        )
        word = plural_ru(len(fingers), "палец", "пальца", "пальцев")
        return Gesture(
            "multi",
            f"Мультитач ({len(fingers)} {word}): центр ({center_start_x}, {center_start_y}) → "
            f"({center_end_x}, {center_end_y})",
            start=(center_start_x, center_start_y),
            end=(center_end_x, center_end_y),
            duration=max(0.0, max((f.end_ts or f.start_ts) for f in fingers) - min(f.start_ts for f in fingers)),
            fingers=len(fingers),
        )

    def _clamp_points(self, sx: int, sy: int, ex: int, ey: int) -> tuple[int, int, int, int]:
        width = max(1, self.display.width)
        height = max(1, self.display.height)
        return (
            min(width - 1, max(0, sx)),
            min(height - 1, max(0, sy)),
            min(width - 1, max(0, ex)),
            min(height - 1, max(0, ey)),
        )
