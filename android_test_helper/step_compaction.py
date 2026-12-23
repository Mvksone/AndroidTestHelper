"""Свёртка повторяющихся служебных сценариев в пользовательские шаги.

Сырые шаги при этом не удаляются: они остаются в списке с ``raw_only=True``,
поэтому техническая история сохраняется. Сейчас поддерживается сценарий
сканирования штрихкода через эмулятор лазерного сканера в шторке уведомлений.
"""

from __future__ import annotations

from .models import Step

_SCANNER_MARKERS = (
    "axelot barcode emulator",
    "barcode emulator",
    "эмулятор лазерного сканера",
    "эмулятор штрихкода",
)
_NOTIFICATION_MARKERS = (
    "панель уведомлений",
    "notification stack scroller",
)
_FIELD_MARKERS = (
    "введите шк",
    "штрихкод",
    "штрих-код",
    "barcode",
)
_INSERT_MARKERS = ("вставить", "вставка", "paste")
_SEND_LABELS = ("отправить", "send")
_MAX_CHAIN = 30


def _norm(text: str) -> str:
    return " ".join((text or "").split()).lower()


def _step_haystack(step: Step) -> str:
    parts = [
        step.description,
        step.result,
        step.screen_title,
        step.activity,
        step.fragment,
        step.input_text,
        step.custom_description,
    ]
    element = step.element
    if element is not None:
        parts.extend(
            (
                element.label,
                element.text,
                element.content_desc,
                element.hint,
                element.resource_id,
            )
        )
    return " ".join(_norm(part) for part in parts if part)


def _element_label(step: Step) -> str:
    element = step.element
    return _norm(element.label) if element is not None else ""


def _is_send_step(step: Step) -> bool:
    if step.action not in ("tap", "long_press"):
        return False
    label = _element_label(step)
    if not label and step.element is not None:
        label = _norm(step.element.resource_id)
    return any(
        label == marker or label.endswith("/" + marker) or label.startswith(marker)
        for marker in _SEND_LABELS
    )


def _has_scan_signal(step: Step) -> bool:
    haystack = _step_haystack(step)
    return any(
        marker in haystack
        for marker in (
            _SCANNER_MARKERS
            + _NOTIFICATION_MARKERS
            + _FIELD_MARKERS
            + _INSERT_MARKERS
        )
    )


def _find_scan_chain(steps: list[Step]) -> tuple[int, int, str, Step, Step] | None:
    if not steps or not _is_send_step(steps[-1]):
        return None
    end = len(steps) - 1
    start = end
    while start > 0 and end - start < _MAX_CHAIN:
        if not _has_scan_signal(steps[start - 1]):
            break
        start -= 1
    chain = steps[start : end + 1]
    if len(chain) < 3:
        return None
    haystacks = [_step_haystack(step) for step in chain]
    has_scanner = any(
        marker in haystack
        for haystack in haystacks
        for marker in _SCANNER_MARKERS
    )
    has_notification = any(
        marker in haystack
        for haystack in haystacks
        for marker in _NOTIFICATION_MARKERS
    )
    has_field = any(
        marker in haystack
        for haystack in haystacks
        for marker in _FIELD_MARKERS
    )
    has_insert = any(
        marker in haystack
        for haystack in haystacks
        for marker in _INSERT_MARKERS
    )
    if not (has_scanner or (has_notification and has_field and has_insert)):
        return None
    field_step = None
    value = ""
    for step in chain:
        if step.action != "input" or not (step.input_text or "").strip():
            continue
        haystack = _step_haystack(step)
        if any(marker in haystack for marker in _FIELD_MARKERS):
            field_step = step
            value = step.input_text.strip()
    if field_step is None or not value:
        return None
    return start, end, value, field_step, chain[-1]


def compact_scan_chain(
    steps: list[Step],
) -> tuple[Step, Step, list[Step]] | None:
    """Свернуть последнюю цепочку сканирования ШК.

    Возвращает ``(новый_шаг, шаг_отправки, шаги_цепочки)`` или ``None``, если
    цепочки нет.
    Исходные шаги цепочки остаются в списке, но помечаются ``raw_only=True``.
    """
    found = _find_scan_chain(steps)
    if found is None:
        return None
    start, end, value, field_step, send_step = found
    chain_steps = steps[start : end + 1]
    first = chain_steps[0]
    synthetic = Step(
        action="scan",
        description=f"Сканирование ШК: «{value}»",
        timestamp=send_step.timestamp,
        element=field_step.element,
        input_text=value,
        input_field=field_step.input_field,
        screen_title=first.screen_title,
        activity=first.activity,
        fragment=first.fragment,
        custom_description=f"Отсканировать «{value}»",
    )
    for step in chain_steps:
        step.raw_only = True
    steps.insert(end + 1, synthetic)
    return synthetic, send_step, chain_steps
