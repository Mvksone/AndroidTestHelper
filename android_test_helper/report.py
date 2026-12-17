"""Формирование баг-репорта в Markdown/HTML и упаковка в ZIP."""

from __future__ import annotations

import base64
import html
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Mapping, Sequence

from .models import ReportMeta, Step, now_local
from .screen_context import step_group_label
from .ui_hierarchy import (
    element_kind,
    field_name,
    humanize_control_label,
    humanize_resource_name,
)
from .utils import format_datetime, format_time, safe_filename

_IMAGE_SIGNATURES: tuple[tuple[bytes, str, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", ".png", "image/png"),
    (b"\xff\xd8\xff", ".jpg", "image/jpeg"),
)
_SUFFIX_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


@dataclass
class ExportResult:
    directory: Path
    markdown: Path
    html: Path
    archive: Path | None
    screenshot_count: int
    text: Path | None = None
    logcat: Path | None = None


def _inline(text: str) -> str:
    return " ".join((text or "").split())


def _android_label(meta: ReportMeta) -> str:
    version = (meta.android_version or "").strip()
    api = (meta.api_level or "").strip()
    if version and api:
        return f"{version} (API {api})"
    if version:
        return version
    if api:
        return f"API {api}"
    return "не определён"


def _app_version_label(meta: ReportMeta) -> str:
    name = (meta.app_version_name or "").strip()
    code = (meta.app_version_code or "").strip()
    if name and code:
        return f"{name} (versionCode {code})"
    if name:
        return name
    if code:
        return f"versionCode {code}"
    return "не определён"


def _commit_label(meta: ReportMeta) -> str:
    full = (meta.commit or "").strip()
    short = (meta.commit_short or "").strip() or full[:7]
    if short and full and short != full:
        return f"{short} ({full})"
    return full or short or "не определён"


def _device_label(meta: ReportMeta) -> str:
    model = (meta.device_model or "").strip()
    serial = (meta.device_serial or "").strip()
    if model and serial:
        return f"{model} ({serial})"
    return model or serial or "не определён"


def _dirty_label(dirty: bool | None) -> str:
    if dirty is True:
        return "есть незакоммиченные изменения"
    if dirty is False:
        return "изменений нет"
    return "не определено"


_KIND_ACCUSATIVE = {
    "кнопка": "кнопку",
    "вкладка": "вкладку",
    "страница": "страницу",
}


def _human_label(element) -> str:
    if element.is_editable:
        return field_name(element)
    label = humanize_control_label(element.label)
    if label:
        return label
    return (
        humanize_control_label(humanize_resource_name(element.resource_short))
        or element.resource_short
        or ""
    )


def _human_element(element) -> str:
    kind = element_kind(element)
    kind = _KIND_ACCUSATIVE.get(kind, kind)
    label = _human_label(element)
    if kind == "элемент" and label:
        return f"«{label}»"
    if label and label.lower().startswith(kind.lower()):
        return label[:1].lower() + label[1:]
    if label:
        return f"{kind} «{label}»"
    return kind


def _humanize_step_base(step: Step) -> str:
    """Описание шага в виде пользовательского действия для отчёта."""
    action = (step.action or "").strip().lower()
    element = step.element

    if action == "input":
        text = step.input_text
        field = field_name(element) if element is not None else ""
        if field and element is not None and field != element_kind(element):
            mode = element.field_mode
            mode_suffix = (
                f" (режим: {mode})"
                if mode != "текст" and field.lower() != mode.lower()
                else ""
            )
            if text:
                return f"В поле «{field}»{mode_suffix} ввел значение «{text}»"
            return f"Очистил поле «{field}»{mode_suffix}"
        if text:
            return f"Ввел в поле ввода значение «{text}»"
        return "Очистил поле ввода"

    if element is not None:
        if action == "tap":
            if element.is_editable:
                label = _human_label(element)
                return f"Активировал поле «{label}»" if label else "Активировал поле ввода"
            return f"Нажал на {_human_element(element)}"
        if action == "long_press":
            return f"Долго нажал на {_human_element(element)}"
        if action == "swipe":
            kind = element_kind(element)
            label = _human_label(element)
            target = f"{kind} «{label}»" if label else kind
            if kind in ("список", "область прокрутки"):
                if label and label.lower().startswith(kind.lower()):
                    return f"Прокрутил {label[:1].lower() + label[1:]}"
                return f"Прокрутил {target}"
            return f"Сделал свайп: {target}"
        if action == "multi":
            return f"Коснулся {_human_element(element)} несколькими пальцами"

    if action == "key":
        description = step.description or ""
        prefix = "Нажата кнопка:"
        if description.startswith(prefix):
            return f"Нажал кнопку «{description[len(prefix):].strip()}»"
        return description
    if action == "swipe":
        if (step.description or "").startswith("Прокрутил"):
            return step.description
        return "Сделал свайп"
    return step.description


def humanize_step(step: Step) -> str:
    """Итоговое пользовательское описание шага с результатом действия."""
    text = _humanize_step_base(step)
    result = (getattr(step, "result", "") or "").strip()
    if result and text:
        return f"{text} → {result}"
    return text


def is_user_step(step: Step) -> bool:
    """Показывать ли шаг в пользовательской области и отчёте."""
    return not bool(getattr(step, "raw_only", False))


def user_step_items(steps: Sequence[Step]) -> list[tuple[int, Step]]:
    """Пары (исходный индекс, шаг) только для пользовательских шагов."""
    return [
        (index, step)
        for index, step in enumerate(steps)
        if is_user_step(step)
    ]


def report_rows(meta: ReportMeta) -> list[tuple[str, str]]:
    """Строки шапки баг-репорта: сначала четыре обязательных поля."""
    return [
        ("Версия Android", _android_label(meta)),
        ("Версия приложения", _app_version_label(meta)),
        ("Ветка", (meta.branch or "").strip() or "не определён"),
        ("Коммит", _commit_label(meta)),
        ("Тестируемое приложение", (meta.package_name or "").strip() or "не указано"),
        ("Устройство", _device_label(meta)),
        ("Git-репозиторий", (meta.repo_path or "").strip() or "—"),
        ("Состояние рабочей копии", _dirty_label(meta.working_tree_dirty)),
        ("Дата формирования", format_datetime(meta.generated_at)),
    ]


def _md_cell(value: str) -> str:
    return _inline(value).replace("|", "\\|")


def build_markdown(
    meta: ReportMeta,
    steps: Sequence[Step],
    image_links: Mapping[int, str] | None = None,
) -> str:
    """Markdown-отчёт. ``image_links`` — соответствие индекса шага и пути к картинке."""
    links = image_links or {}
    title = _inline(meta.title) or "Баг-репорт"
    lines: list[str] = [f"# {title}", ""]
    if meta.description.strip():
        lines.extend([meta.description.strip(), ""])

    lines.extend(["## Шапка баг-репорта", "", "| Параметр | Значение |", "| --- | --- |"])
    for label, value in report_rows(meta):
        lines.append(f"| {_md_cell(label)} | {_md_cell(value)} |")

    lines.extend(["", "## Шаги воспроизведения", ""])
    items = user_step_items(steps)
    if not items:
        lines.append("_Шаги не записаны._")
    current_group = ""
    for number, (source_index, step) in enumerate(items, start=1):
        group = step_group_label(step)
        if group and group != current_group:
            lines.extend(["", f"### {group}", ""])
            current_group = group
        elif not group:
            current_group = ""
        lines.append(f"{number}. **{format_time(step.timestamp)}** — {_inline(humanize_step(step))}")
        link = links.get(source_index)
        if link:
            lines.extend(["", f"   ![Шаг {number}]({link})"])
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def build_text(
    meta: ReportMeta,
    steps: Sequence[Step],
    screenshot_links: Mapping[int, str] | None = None,
) -> str:
    """Простой текстовый отчёт (``bug-report.txt``)."""
    links = screenshot_links or {}
    title = _inline(meta.title) or "Баг-репорт"
    lines: list[str] = [title, "=" * max(len(title), 10), ""]
    if meta.description.strip():
        lines.extend([meta.description.strip(), ""])

    lines.extend(["ШАПКА БАГ-РЕПОРТА", "-" * 18])
    for label, value in report_rows(meta):
        lines.append(f"{label}: {_inline(value)}")

    lines.extend(["", "ШАГИ ВОСПРОИЗВЕДЕНИЯ", "-" * 20])
    items = user_step_items(steps)
    if not items:
        lines.append("Шаги не записаны.")
    current_group = ""
    for number, (source_index, step) in enumerate(items, start=1):
        group = step_group_label(step)
        if group and group != current_group:
            lines.extend(["", f"=== {group} ==="])
            current_group = group
        elif not group:
            current_group = ""
        lines.append(f"{number}. [{format_time(step.timestamp)}] {_inline(humanize_step(step))}")
        link = links.get(source_index)
        if link:
            lines.append(f"   Скриншот: {link}")
    return "\n".join(lines).rstrip() + "\n"


_HTML_STYLE = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  background: #eef2f7;
  color: #0f172a;
  line-height: 1.55;
}
.page { max-width: 1000px; margin: 0 auto; padding: 28px 20px 48px; }
.hero {
  background: linear-gradient(135deg, #1e3a8a 0%, #2563eb 100%);
  color: #fff;
  border-radius: 18px;
  padding: 28px 32px;
  box-shadow: 0 14px 34px rgba(30, 58, 138, .22);
}
.hero h1 { margin: 0 0 8px; font-size: 28px; line-height: 1.25; overflow-wrap: anywhere; }
.hero .subtitle { margin: 0; opacity: .88; font-size: 14px; overflow-wrap: anywhere; }
.cards {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin: 18px 0;
}
.card, .panel, .step {
  background: #fff;
  border: 1px solid #dbe3ee;
  border-radius: 14px;
  box-shadow: 0 2px 10px rgba(15, 23, 42, .04);
}
.card { padding: 14px 16px; min-width: 0; }
.card-label {
  font-size: 12px;
  letter-spacing: .05em;
  text-transform: uppercase;
  color: #64748b;
  margin-bottom: 5px;
}
.card-value { font-size: 16px; font-weight: 650; overflow-wrap: anywhere; }
.panel { padding: 20px 24px; margin-top: 16px; }
h2 { margin: 0 0 14px; font-size: 19px; }
.details { display: grid; grid-template-columns: 220px minmax(0, 1fr); gap: 8px 18px; margin: 0; }
.details dt { color: #64748b; }
.details dd { margin: 0; overflow-wrap: anywhere; }
.description { white-space: normal; overflow-wrap: anywhere; }
.steps { display: flex; flex-direction: column; gap: 16px; margin-top: 16px; }
.step { padding: 18px 20px; }
.step-head { display: flex; align-items: center; gap: 12px; margin-bottom: 8px; }
.step-no {
  background: #dbeafe;
  color: #1d4ed8;
  border-radius: 999px;
  padding: 2px 10px;
  font-size: 13px;
  font-weight: 700;
  white-space: nowrap;
}
.step-time { color: #64748b; font-size: 13px; }
.step-text { margin: 0 0 12px; font-size: 15px; overflow-wrap: anywhere; }
.screen-group {
  margin: 6px 0 2px;
  padding: 8px 14px;
  background: #eef2f7;
  border-left: 4px solid #2563eb;
  border-radius: 8px;
  color: #1e3a8a;
  font-size: 14px;
  font-weight: 700;
}
figure { margin: 0; border-top: 1px solid #eef2f7; padding-top: 12px; }
figure img {
  display: block;
  max-width: 100%;
  max-height: 780px;
  margin: 0 auto;
  border: 1px solid #dbe3ee;
  border-radius: 10px;
  object-fit: contain;
}
figcaption { margin-top: 6px; text-align: center; color: #94a3b8; font-size: 12px; }
.empty { color: #64748b; }
footer { margin-top: 26px; text-align: center; color: #94a3b8; font-size: 12px; }
@media (max-width: 760px) {
  .cards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .details { grid-template-columns: 1fr; }
  .details dt { margin-top: 8px; }
  .hero { padding: 22px; }
}
@media print {
  body { background: #fff; }
  .page { max-width: none; padding: 0; }
  .hero, .card, .panel, .step { box-shadow: none; }
  .step { break-inside: avoid; }
}
""".strip()


def _esc(value: str) -> str:
    return html.escape(str(value), quote=True)


def _html_multiline(text: str) -> str:
    return _esc(text.strip()).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")


def build_html(
    meta: ReportMeta,
    steps: Sequence[Step],
    image_data: Mapping[int, str] | None = None,
) -> str:
    """Самодостаточный HTML-отчёт (скриншоты встроены как data URI)."""
    images = image_data or {}
    title = _inline(meta.title) or "Баг-репорт"
    rows = report_rows(meta)
    primary = rows[:4]
    extra = rows[4:]

    subtitle_parts: list[str] = []
    if meta.package_name:
        subtitle_parts.append(meta.package_name)
    subtitle_parts.append(f"Сформировано: {format_datetime(meta.generated_at)}")

    cards_html = "\n".join(
        f'<div class="card"><div class="card-label">{_esc(label)}</div>'
        f'<div class="card-value">{_esc(value)}</div></div>'
        for label, value in primary
    )
    details_html = "\n".join(
        f"<dt>{_esc(label)}</dt><dd>{_esc(value)}</dd>" for label, value in extra
    )

    sections: list[str] = []
    if meta.description.strip():
        sections.append(
            '<section class="panel"><h2>Описание</h2>'
            f'<div class="description">{_html_multiline(meta.description)}</div></section>'
        )

    items = user_step_items(steps)
    if items:
        step_parts: list[str] = []
        current_group = ""
        for number, (source_index, step) in enumerate(items, start=1):
            group = step_group_label(step)
            if group and group != current_group:
                step_parts.append(
                    f'<div class="screen-group">{_esc(group)}</div>'
                )
                current_group = group
            elif not group:
                current_group = ""
            data_uri = images.get(source_index)
            figure = ""
            if data_uri:
                figure = (
                    '<figure><img src="' + data_uri + f'" alt="Шаг {number}" loading="lazy">'
                    f"<figcaption>Скриншот шага {number}</figcaption></figure>"
                )
            step_parts.append(
                '<article class="step">'
                '<div class="step-head">'
                f'<span class="step-no">Шаг {number}</span>'
                f'<span class="step-time">{_esc(format_time(step.timestamp))}</span>'
                "</div>"
                f'<p class="step-text">{_esc(_inline(humanize_step(step)))}</p>'
                f"{figure}</article>"
            )
        steps_html = '<div class="steps">' + "\n".join(step_parts) + "</div>"
    else:
        steps_html = '<p class="empty">Шаги не записаны.</p>'
    sections.append(
        '<section class="panel"><h2>Шаги воспроизведения</h2>' + steps_html + "</section>"
    )

    return f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)}</title>
<style>
{_HTML_STYLE}
</style>
</head>
<body>
<div class="page">
<header class="hero">
<h1>{_esc(title)}</h1>
<p class="subtitle">{_esc(" • ".join(subtitle_parts))}</p>
</header>
<section class="cards">
{cards_html}
</section>
<section class="panel">
<h2>Сведения о сборке и окружении</h2>
<dl class="details">
{details_html}
</dl>
</section>
{chr(10).join(sections)}
<footer>Отчёт сформирован Android Test Helper</footer>
</div>
</body>
</html>
"""


def _image_info(data: bytes, suffix: str) -> tuple[str, str] | None:
    for signature, ext, mime in _IMAGE_SIGNATURES:
        if data.startswith(signature):
            return ext, mime
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp", "image/webp"
    lowered = suffix.lower()
    if lowered in _SUFFIX_TYPES:
        return (".jpg" if lowered == ".jpeg" else lowered), _SUFFIX_TYPES[lowered]
    return None


def export_report(
    output_dir: str | Path,
    meta: ReportMeta,
    steps: Sequence[Step],
    archive: bool = True,
    logcat_path: str | Path | None = None,
    logcat_text: str | None = None,
) -> ExportResult:
    """Сохранить отчёт (MD/HTML/TXT), скриншоты, logcat и ZIP."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    screenshots_dir = out / "screenshots"
    md_links: dict[int, str] = {}
    html_images: dict[int, str] = {}
    copied_files: list[Path] = []

    display_number = 0
    for index, step in enumerate(steps):
        if not is_user_step(step):
            continue
        display_number += 1
        if not step.screenshot_path:
            continue
        source = Path(step.screenshot_path)
        if not source.is_file():
            continue
        try:
            data = source.read_bytes()
        except OSError:
            continue
        if not data:
            continue
        info = _image_info(data, source.suffix)
        if info is None:
            continue
        extension, mime = info
        screenshots_dir.mkdir(parents=True, exist_ok=True)
        filename = f"step-{display_number:03d}{extension}"
        target = screenshots_dir / filename
        target.write_bytes(data)
        copied_files.append(target)
        md_links[index] = f"screenshots/{filename}"
        html_images[index] = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"

    md_path = out / "bug-report.md"
    html_path = out / "bug-report.html"
    text_path = out / "bug-report.txt"
    md_path.write_text(build_markdown(meta, steps, md_links), encoding="utf-8", newline="\n")
    html_path.write_text(build_html(meta, steps, html_images), encoding="utf-8", newline="\n")
    text_path.write_text(build_text(meta, steps, md_links), encoding="utf-8", newline="\n")

    logcat_file: Path | None = None
    if logcat_text is not None or logcat_path is not None:
        raw: bytes | None = None
        if logcat_text is not None:
            raw = logcat_text.encode("utf-8")
        else:
            source_log = Path(str(logcat_path))
            if source_log.is_file():
                try:
                    raw = source_log.read_bytes()
                except OSError:
                    raw = None
        if raw is not None:
            logcat_file = out / "logcat.txt"
            logcat_file.write_bytes(raw.replace(b"\r\n", b"\n"))

    archive_path: Path | None = None
    if archive:
        archive_path = out / "bug-report.zip"
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle_files = [md_path, html_path, text_path, *copied_files]
            if logcat_file is not None:
                bundle_files.append(logcat_file)
            for file_path in bundle_files:
                bundle.write(file_path, arcname=file_path.relative_to(out).as_posix())

    return ExportResult(
        directory=out,
        markdown=md_path,
        html=html_path,
        archive=archive_path,
        screenshot_count=len(copied_files),
        text=text_path,
        logcat=logcat_file,
    )


def create_export_directory(parent: str | Path, package: str = "", now: datetime | None = None) -> Path:
    base_parent = Path(parent)
    base_parent.mkdir(parents=True, exist_ok=True)
    moment = now or now_local()
    slug = safe_filename(package, fallback="report")[:40]
    base_name = f"bugreport_{slug}_{moment.strftime('%Y%m%d_%H%M%S')}"
    candidate = base_parent / base_name
    counter = 2
    while candidate.exists():
        candidate = base_parent / f"{base_name}_{counter}"
        counter += 1
    candidate.mkdir(parents=True)
    return candidate
