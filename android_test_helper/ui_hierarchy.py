"""Разбор иерархии интерфейса из ``uiautomator dump``.

Модуль содержит только чистые функции без обращений к adb, поэтому его
удобно использовать и в записи шагов, и в тестах.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from .models import UiElement

_BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
_NODE_RE = re.compile(r"<node\b([^>]*?)/?>", re.IGNORECASE)
_ATTR_RE = re.compile(r'([A-Za-z_][\w:.-]*)\s*=\s*"([^"]*)"')
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")

_GENERIC_ID_TOKENS = {
    "et",
    "edit",
    "edittext",
    "btn",
    "button",
    "tv",
    "text",
    "iv",
    "image",
    "img",
    "rl",
    "ll",
    "fl",
    "layout",
    "view",
    "id",
    "fragment",
    "screen",
    "activity",
    "field",
    "input",
    "root",
    "content",
}

_ID_WORD_MAP = {
    "login": "Логин",
    "signin": "Вход",
    "username": "Логин",
    "user": "Пользователь",
    "email": "Email",
    "mail": "Email",
    "password": "Пароль",
    "passwd": "Пароль",
    "pwd": "Пароль",
    "phone": "Телефон",
    "number": "Номер",
    "search": "Поиск",
    "name": "Имя",
    "title": "Заголовок",
    "signup": "Регистрация",
    "registration": "Регистрация",
    "submit": "Отправить",
    "cancel": "Отмена",
    "ok": "ОК",
    "next": "Далее",
    "back": "Назад",
    "save": "Сохранить",
    "delete": "Удалить",
    "settings": "Настройки",
    "profile": "Профиль",
    "home": "Главная",
    "menu": "Меню",
    "code": "Код",
    "confirm": "Подтвердить",
    "continue": "Продолжить",
    "skip": "Пропустить",
    "close": "Закрыть",
}

_TECH_LABEL_MAP = {
    "select_list": "Выбор из списка",
    "input": "Ввод",
    "confirm": "Подтвердить",
    "create_new": "Создать",
    "elements list": "Список элементов",
    "task queue list": "Очереди задач",
    "bottom panel": "Нижняя панель",
}

_GENERIC_CONTAINER_CLASSES = {
    "viewgroup",
    "linearlayout",
    "framelayout",
    "constraintlayout",
    "view",
    "cardview",
    "materialcardview",
}


def humanize_control_label(value: str | None) -> str:
    """Перевести технические подписи кнопок/полей в понятные пользователю."""
    text = _clean(value)
    if not text:
        return ""
    return _TECH_LABEL_MAP.get(text.lower(), text)


def parse_ui_bounds(value: str) -> tuple[int, int, int, int] | None:
    """Преобразовать ``[l,t][r,b]`` в кортеж чисел."""
    match = _BOUNDS_RE.search(value or "")
    if not match:
        return None
    left, top, right, bottom = (int(part) for part in match.groups())
    if right < left or bottom < top:
        return None
    return left, top, right, bottom


def _truthy(attrs: dict[str, str], key: str) -> bool:
    return (attrs.get(key) or "").strip().lower() == "true"


def _element_from_attrs(attrs: dict[str, str]) -> UiElement | None:
    bounds = parse_ui_bounds(attrs.get("bounds", ""))
    if bounds is None:
        return None
    return UiElement(
        package=attrs.get("package", "") or "",
        class_name=attrs.get("class", "") or "",
        text=attrs.get("text", "") or "",
        resource_id=attrs.get("resource-id", "") or "",
        content_desc=attrs.get("content-desc", "") or "",
        hint=attrs.get("hint", "") or attrs.get("hintText", "") or "",
        bounds=bounds,
        clickable=_truthy(attrs, "clickable"),
        long_clickable=_truthy(attrs, "long-clickable"),
        scrollable=_truthy(attrs, "scrollable"),
        focusable=_truthy(attrs, "focusable"),
        focused=_truthy(attrs, "focused"),
        enabled=attrs.get("enabled", "true").strip().lower() != "false",
        selected=_truthy(attrs, "selected"),
        checked=_truthy(attrs, "checked"),
        checkable=_truthy(attrs, "checkable"),
        password=_truthy(attrs, "password"),
        editable=_truthy(attrs, "editable"),
    )


def _extract_xml(text: str) -> str:
    """Вырезать XML из вывода ``uiautomator dump`` (иногда с служебным текстом)."""
    start = text.find("<")
    end = text.rfind(">")
    if start < 0 or end < start:
        return ""
    return _CONTROL_RE.sub("", text[start : end + 1])


def _parse_with_elementtree(xml_text: str) -> list[UiElement] | None:
    try:
        root = ET.fromstring(xml_text)
    except (ET.ParseError, ValueError):
        return None
    elements: list[UiElement] = []
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1].lower() != "node":
            continue
        element = _element_from_attrs(dict(node.attrib))
        if element is not None:
            elements.append(element)
    return elements


def _parse_with_regex(xml_text: str) -> list[UiElement]:
    elements: list[UiElement] = []
    for match in _NODE_RE.finditer(xml_text):
        attrs = {
            name: html.unescape(value) for name, value in _ATTR_RE.findall(match.group(1))
        }
        element = _element_from_attrs(attrs)
        if element is not None:
            elements.append(element)
    return elements


def parse_ui_elements(xml_text: str) -> list[UiElement]:
    """Разобрать XML из ``uiautomator dump`` в список элементов интерфейса."""
    if not xml_text or not xml_text.strip():
        return []
    xml = _extract_xml(xml_text)
    if not xml:
        return []
    elements = _parse_with_elementtree(xml)
    if elements is None:
        elements = _parse_with_regex(xml)
    result = [element for element in elements if element.width > 0 and element.height > 0]
    _attach_mode_buttons(result)
    return result


def _attach_mode_buttons(elements: list[UiElement]) -> None:
    """Связать поле editTextBottomPanel с состоянием кнопки buttonBottomPanel.

    Кнопка в конце поля показывает режим поля: ``SelectList``, ``Input`` или
    другое значение. Оно сохраняется в ``UiElement.mode_text``.
    """
    mode_buttons: list[tuple[UiElement, str]] = []
    for element in elements:
        resource = (element.resource_short or "").lower()
        if "buttonbottompanel" not in resource and not (
            "button" in resource and "bottompanel" in resource
        ):
            continue
        label = element.label
        if not label:
            inner_labels = [
                inner.label
                for inner in elements
                if inner is not element
                and inner.label
                and not inner.is_editable
                and inner.left >= element.left
                and inner.top >= element.top
                and inner.right <= element.right
                and inner.bottom <= element.bottom
            ]
            label = inner_labels[0] if inner_labels else ""
        if label:
            mode_buttons.append((element, label))
    if not mode_buttons:
        return
    for element in elements:
        if not element.is_editable:
            continue
        resource = (element.resource_short or "").lower()
        candidates = mode_buttons
        if "edittextbottompanel" in resource:
            specific = [
                item
                for item in mode_buttons
                if "buttonbottompanel" in (item[0].resource_short or "").lower()
            ]
            if specific:
                candidates = specific

        def distance(item: tuple[UiElement, str]) -> int:
            button = item[0]
            return abs(
                (button.top + button.bottom) // 2 - (element.top + element.bottom) // 2
            ) + abs(
                (button.left + button.right) // 2 - (element.left + element.right) // 2
            )

        _, label = min(candidates, key=distance)
        element.mode_text = label


def element_key(element: UiElement) -> str:
    """Стабильный ключ поля/элемента для сопоставления между снимками."""
    left, top, right, bottom = element.bounds
    return (
        f"{element.package}|{element.class_name}|{element.resource_id}|"
        f"{left},{top},{right},{bottom}"
    )


def field_key(element: UiElement) -> str:
    """Ключ поля ввода, не зависящий от изменения его границ (например, при клавиатуре)."""
    base = (
        f"{element.package}|{element.class_name}|{element.resource_id}|"
        f"{element.hint}|{element.content_desc}|{element.input_mode}|"
        f"{element.field_mode}|{element.mode_text}"
    )
    if element.resource_id:
        return base
    return f"{base}|{element.bounds}"


def element_kind(element: UiElement) -> str:
    """Человекочитаемый тип элемента управления."""
    short = element.short_class.lower()
    if "imagebutton" in short or short in ("button", "materialbutton"):
        return "кнопка"
    if "button" in short:
        return "кнопка"
    if "edittext" in short or "autocompletetextview" in short or "textinput" in short:
        return "поле ввода"
    if "checkbox" in short:
        return "флажок"
    if "switch" in short or "togglebutton" in short or "radiobutton" in short:
        return "переключатель"
    if "textview" in short:
        return "текст"
    if "imageview" in short:
        return "изображение"
    if "recyclerview" in short or "listview" in short or "gridview" in short:
        return "список"
    if "scrollview" in short:
        return "область прокрутки"
    if "tablayout" in short or "tabwidget" in short:
        return "вкладка"
    if "toolbar" in short or "actionbar" in short:
        return "панель"
    if "viewpager" in short:
        return "страница"
    if short in _GENERIC_CONTAINER_CLASSES:
        return "элемент"
    return element.short_class or "элемент"


def _clean(value: str) -> str:
    return " ".join((value or "").split())


_HINT_PREFIXES = (
    "введите",
    "введи",
    "выберите",
    "выбери",
    "укажите",
    "заполните",
    "enter ",
    "select ",
    "choose ",
    "input ",
    "scan ",
)


def looks_like_hint(text: str) -> bool:
    """Похож ли текст на подсказку/placeholder поля ввода."""
    value = _clean(text).lower()
    if not value or len(value) > 100:
        return False
    return any(value.startswith(prefix) for prefix in _HINT_PREFIXES)


def describe_element(element: UiElement) -> str:
    """Описание элемента для шага баг-репорта (без координат)."""
    kind = element_kind(element)
    if element.is_editable:
        # В text у EditText находится введённое значение; для описания поля
        # используем hint/content-desc, а при отсутствии resource-id — text.
        label = _clean(element.hint) or _clean(element.content_desc)
        if not label and not element.resource_id:
            label = _clean(element.text)
    else:
        label = _clean(element.label)
    if label:
        text = f"{kind} «{label}»"
    elif element.resource_id:
        text = kind
    else:
        text = kind
    if element.resource_id:
        text += f" (resource-id: {element.resource_id})"
    if not label and not element.resource_id:
        # Совсем «безымянный» элемент — хотя бы тип и класс.
        if element.short_class and element.short_class.lower() not in kind.lower():
            text += f" ({element.short_class})"
    return text


def field_name(element: UiElement) -> str:
    """Короткое имя поля ввода для описания ввода текста."""
    if element.is_editable:
        # У EditText в text лежит введённое значение, поэтому для имени поля
        # сначала используем hint, content-desc и resource-id.
        for value in (element.hint, element.content_desc):
            label = humanize_control_label(value)
            if label:
                return _ID_WORD_MAP.get(label.lower(), label)
        if element.resource_short:
            label = humanize_control_label(
                humanize_resource_name(element.resource_short)
            )
            if label:
                return label
        mode = element.input_mode
        mode_names = {
            "пароль": "Пароль",
            "email": "Email",
            "телефон": "Телефон",
            "число": "Число",
            "поиск": "Поиск",
        }
        if mode in mode_names:
            return mode_names[mode]
        return element_kind(element)
    label = humanize_control_label(element.label)
    if label:
        return label
    if element.resource_short:
        return humanize_resource_name(element.resource_short) or element.resource_short
    return element_kind(element)


def humanize_resource_name(value: str) -> str:
    """Превратить технический ``resource-id`` в человеческое имя."""
    text = (value or "").strip()
    if not text:
        return ""
    for separator in ("/", ":"):
        if separator in text:
            text = text.rsplit(separator, 1)[-1]
    spaced = _CAMEL_RE.sub(" ", text)
    tokens = [token for token in re.split(r"[^A-Za-z0-9А-Яа-яЁё]+", spaced) if token]
    meaningful: list[str] = []
    for token in tokens:
        lower = token.lower()
        if lower in _GENERIC_ID_TOKENS:
            continue
        if lower in _ID_WORD_MAP:
            meaningful.append(_ID_WORD_MAP[lower])
        elif token.isdigit():
            meaningful.append(token)
        else:
            meaningful.append(token[:1].upper() + token[1:])
    if meaningful:
        return " ".join(meaningful)
    fallback = " ".join(tokens)
    return fallback[:1].upper() + fallback[1:] if fallback else ""


def detect_screen_title(
    snapshot: "UiSnapshot",
    display=None,
    package: str = "",
) -> str:
    """Попытаться определить заголовок открытого экрана по иерархии."""
    best_label = ""
    best_score = 0
    height = getattr(display, "height", 0) or max(
        (element.bottom for element in snapshot.elements), default=0
    )
    width = getattr(display, "width", 0) or max(
        (element.right for element in snapshot.elements), default=0
    )
    for element in snapshot.elements:
        label = _clean(element.label)
        if not label or len(label) > 120 or element.is_editable:
            continue
        if not element.enabled:
            continue
        if (
            element.right <= 0
            or element.bottom <= 0
            or element.left >= width
            or element.top >= height
        ):
            continue
        package_lower = (element.package or "").lower()
        if "systemui" in package_lower:
            continue
        if package and package_lower and package_lower != package.lower():
            continue
        short = element.short_class.lower()
        if any(
            marker in short
            for marker in (
                "button",
                "checkbox",
                "switch",
                "radiobutton",
                "togglebutton",
                "edittext",
                "spinner",
            )
        ):
            continue
        resource_lower = (element.resource_id or "").lower()
        score = 0
        if any(
            marker in resource_lower
            for marker in ("title", "toolbar", "action_bar", "actionbar", "header", "appbar")
        ):
            score += 6
        if any(
            marker in resource_lower
            for marker in ("spinner", "dropdown", "hint", "placeholder", "error", "message")
        ):
            score -= 6
        if "title" in resource_lower:
            score += 2
        if "textview" in short:
            score += 2
        if "toolbar" in short or "actionbar" in short:
            score += 3
        if not element.clickable:
            score += 1
        if height:
            ratio = element.top / max(1, height)
            if ratio <= 0.35:
                score += 2
            elif ratio >= 0.6:
                score -= 2
        if element.selected:
            score -= 2
        if score > best_score:
            best_score = score
            best_label = label
    return best_label if best_score >= 4 else ""


def input_description(element: UiElement | None, text: str) -> str:
    """Описание шага ввода/изменения текста."""
    if element is None:
        name = "Ввод текста"
        suffix = ""
    else:
        field = field_name(element)
        if field and field != element_kind(element):
            mode = element.field_mode
            mode_suffix = (
                f" (режим: {mode})"
                if mode != "текст" and field.lower() != mode.lower()
                else ""
            )
            name = f"Ввод текста в поле «{field}»{mode_suffix}"
        else:
            name = "Ввод текста"
        suffix = f" (resource-id: {element.resource_id})" if element.resource_id else ""
    if text:
        return f"{name}{suffix}: «{text}»"
    return f"{name}{suffix}: поле очищено" if element is not None else "Поле ввода очищено"


@dataclass
class UiSnapshot:
    """Снимок иерархии интерфейса в один момент времени."""

    elements: list[UiElement]

    @classmethod
    def from_xml(cls, xml_text: str) -> "UiSnapshot":
        return cls(parse_ui_elements(xml_text))

    @property
    def is_empty(self) -> bool:
        return not self.elements

    def find_at(self, x: float, y: float) -> UiElement | None:
        """Найти наиболее подходящий элемент в точке экрана."""
        candidates = [
            element
            for element in self.elements
            if element.width > 0 and element.height > 0 and element.contains(x, y)
        ]
        if not candidates:
            return None
        clickable_meaningful = [
            element
            for element in candidates
            if element.clickable and (element.label or element.resource_id or element.is_editable)
        ]
        if clickable_meaningful:
            return min(clickable_meaningful, key=lambda element: (element.area, not element.is_editable))
        meaningful = [
            element for element in candidates if element.label or element.resource_id
        ]
        if meaningful:
            return min(meaningful, key=lambda element: element.area)
        clickable = [element for element in candidates if element.clickable]
        if clickable:
            return min(clickable, key=lambda element: element.area)
        # Безымянные некликабельные контейнеры (корневой FrameLayout и т. п.)
        # не несут полезной информации — лучше оставить координатный шаг.
        return None

    def find_scrollable_containing(
        self, x1: float, y1: float, x2: float, y2: float
    ) -> UiElement | None:
        containers = [
            element
            for element in self.elements
            if element.scrollable and element.contains(x1, y1) and element.contains(x2, y2)
        ]
        if not containers:
            return None
        return min(containers, key=lambda element: element.area)

    def editable_elements(self) -> list[UiElement]:
        return [element for element in self.elements if element.is_editable]

    def focused_editable(self) -> UiElement | None:
        focused = [
            element
            for element in self.elements
            if element.is_editable and element.focused
        ]
        if not focused:
            return None
        return min(focused, key=lambda element: element.area)
