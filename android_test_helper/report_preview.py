"""Отдельная форма просмотра баг-репорта с текстом и скриншотами."""

from __future__ import annotations

import math
import shutil
import tempfile
import time
import tkinter as tk
import webbrowser
from dataclasses import replace
from pathlib import Path
from tkinter import ttk

from .clipboard import copy_rich_clipboard
from .models import ReportMeta, Step
from .report import (
    ReportScreenshot,
    build_clipboard_html,
    build_rtf,
    build_text,
    collect_report_screenshots,
    humanize_step,
    report_rows,
    user_step_items,
)
from .screen_context import step_group_label
from .utils import format_time, open_path, plural_ru

BG = "#F2F5FA"
CARD = "#FFFFFF"
BORDER = "#D9E2EF"
HEADER_BG = "#172554"
TEXT = "#0F172A"
MUTED = "#64748B"
SUCCESS = "#059669"
DANGER = "#DC2626"
WARN = "#B45309"
FONT = "Segoe UI"

_MAX_PREVIEW_IMAGE_WIDTH = 700
_MAX_PREVIEW_IMAGE_HEIGHT = 900
_CLIPBOARD_CACHE_AGE = 2 * 24 * 60 * 60


def _cache_clipboard_screenshots(
    screenshots: list[ReportScreenshot],
) -> list[ReportScreenshot]:
    """Сохранить копии скриншотов, на которые будет ссылаться HTML в буфере.

    Word не понимает data URI в HTML, поэтому картинки должны лежать в реальных
    файлах. Копии живут в системном temp, пока пользователь не вставит отчёт.
    """
    if not screenshots:
        return []
    root = Path(tempfile.gettempdir()) / "AndroidTestHelper" / "clipboard"
    root.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        try:
            if now - entry.stat().st_mtime > _CLIPBOARD_CACHE_AGE:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            continue
    target_dir = Path(tempfile.mkdtemp(prefix="ath_", dir=str(root)))
    cached: list[ReportScreenshot] = []
    for screenshot in screenshots:
        target = target_dir / f"step-{screenshot.display_number:03d}{screenshot.extension}"
        target.write_bytes(screenshot.data)
        cached.append(replace(screenshot, path=target))
    return cached


class ReportPreviewDialog:
    """Немодальное окно с готовым текстом отчёта и встроенными скриншотами."""

    def __init__(
        self,
        parent: tk.Misc,
        meta: ReportMeta,
        steps: list[Step] | tuple[Step, ...],
        *,
        screenshots: list[ReportScreenshot] | tuple[ReportScreenshot, ...] | None = None,
        html_path: Path | None = None,
        export_dir: Path | None = None,
        on_close=None,
        clipboard_writer=None,
    ) -> None:
        self.parent = parent
        self.meta = meta
        self.steps = list(steps)
        self.screenshots = list(
            screenshots if screenshots is not None else collect_report_screenshots(self.steps)
        )
        self.html_path = html_path
        self.export_dir = export_dir
        self._on_close = on_close
        self._clipboard_writer = clipboard_writer
        self._photos: list[tk.PhotoImage] = []
        self._closed = False

        self.window = tk.Toplevel(parent)
        self.window.title("Просмотр баг-репорта")
        self.window.configure(bg=BG)
        self.window.geometry("980x780")
        self.window.minsize(760, 560)
        try:
            self.window.transient(parent)
        except tk.TclError:
            pass
        self.window.protocol("WM_DELETE_WINDOW", self.close)

        self._build_toolbar()
        self._build_text()
        self._populate()

    # ------------------------------------------------------------------ интерфейс
    def _build_toolbar(self) -> None:
        header = tk.Frame(
            self.window,
            bg=CARD,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        header.pack(fill="x", padx=18, pady=(18, 0))
        header.grid_columnconfigure(0, weight=1)

        tk.Label(
            header,
            text="Баг-репорт",
            bg=CARD,
            fg=TEXT,
            font=(FONT, 16, "bold"),
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 2))
        tk.Label(
            header,
            text="Текст и скриншоты полученного отчёта. Кнопка копирует отчёт целиком.",
            bg=CARD,
            fg=MUTED,
            font=(FONT, 9),
        ).grid(row=1, column=0, sticky="w", padx=18, pady=(0, 12))

        buttons = tk.Frame(header, bg=CARD)
        buttons.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 14))
        self.copy_button = ttk.Button(
            buttons,
            text="Скопировать баг-репорт",
            style="Success.TButton",
            command=self.copy_report,
        )
        self.copy_button.pack(side="left")
        if self.html_path is not None:
            self.open_html_button = ttk.Button(
                buttons,
                text="Открыть HTML",
                style="Secondary.TButton",
                command=self._open_html,
            )
            self.open_html_button.pack(side="left", padx=(10, 0))
        if self.export_dir is not None:
            self.open_folder_button = ttk.Button(
                buttons,
                text="Открыть папку",
                style="Secondary.TButton",
                command=self._open_folder,
            )
            self.open_folder_button.pack(side="left", padx=(10, 0))
        ttk.Button(
            buttons,
            text="Закрыть",
            style="Secondary.TButton",
            command=self.close,
        ).pack(side="right")

    def _build_text(self) -> None:
        body = tk.Frame(
            self.window,
            bg=CARD,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        body.pack(fill="both", expand=True, padx=18, pady=(12, 0))
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=1)

        self.text = tk.Text(
            body,
            wrap="word",
            font=(FONT, 10),
            bg=CARD,
            fg=TEXT,
            relief="flat",
            highlightthickness=0,
            padx=26,
            pady=20,
            spacing1=2,
            spacing3=2,
            state="disabled",
        )
        self.text.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=self.text.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.text.configure(yscrollcommand=scrollbar.set)

        self.text.tag_configure("title", font=(FONT, 20, "bold"), foreground=HEADER_BG)
        self.text.tag_configure("description", font=(FONT, 10))
        self.text.tag_configure(
            "section",
            font=(FONT, 13, "bold"),
            foreground=HEADER_BG,
            spacing1=14,
            spacing3=6,
        )
        self.text.tag_configure("label", font=(FONT, 9, "bold"), foreground=MUTED)
        self.text.tag_configure("row", font=(FONT, 10))
        self.text.tag_configure(
            "group",
            font=(FONT, 10, "bold"),
            foreground="#1E3A8A",
            background="#EEF2F7",
            spacing1=8,
            spacing3=6,
        )
        self.text.tag_configure("step", font=(FONT, 10), spacing1=4)
        self.text.tag_configure("image", justify="center", spacing1=8)
        self.text.tag_configure(
            "caption",
            justify="center",
            font=(FONT, 8),
            foreground=MUTED,
            spacing3=8,
        )
        self.text.tag_configure("muted", font=(FONT, 9), foreground=MUTED)

        self.status_label = tk.Label(
            self.window,
            text=self._initial_hint(),
            bg=BG,
            fg=MUTED,
            font=(FONT, 9),
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.status_label.pack(fill="x", padx=20, pady=(8, 14))

    def _initial_hint(self) -> str:
        count = len(self.screenshots)
        if count:
            word = plural_ru(count, "скриншот", "скриншота", "скриншотов")
            return (
                f"Готово к копированию: текст отчёта и {count} {word}. "
                "Скриншоты вставляются вместе с текстом."
            )
        return "Готово к копированию: текст отчёта. Скриншотов в отчёте нет."

    # ------------------------------------------------------------------ содержимое
    def _populate(self) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self._insert_report()
        self.text.configure(state="disabled")
        self.text.yview_moveto(0)

    def _insert(self, value: str, tag: str | None = None) -> None:
        self.text.insert("end", value, tag or ())

    def _insert_report(self) -> None:
        title = " ".join((self.meta.title or "").split()) or "Баг-репорт"
        self._insert(title + "\n", "title")
        if self.meta.description.strip():
            self._insert(self.meta.description.strip() + "\n", "description")

        for heading, value in (
            ("Ожидаемый результат", self.meta.expected_result),
            ("Фактический результат", self.meta.actual_result),
        ):
            text = (value or "").strip()
            if not text:
                continue
            self._insert(heading + "\n", "section")
            self._insert(text + "\n", "description")

        self._insert("Шапка баг-репорта\n", "section")
        for label, value in report_rows(self.meta):
            self._insert(label + ": ", "label")
            self._insert(value + "\n", "row")

        self._insert("Шаги воспроизведения\n", "section")
        items = user_step_items(self.steps)
        if not items:
            self._insert("Шаги не записаны.\n", "muted")
            return

        images = {screenshot.step_index: screenshot for screenshot in self.screenshots}
        current_group = ""
        for number, (source_index, step) in enumerate(items, start=1):
            group = step_group_label(step)
            if group and group != current_group:
                self._insert(group + "\n", "group")
                current_group = group
            elif not group:
                current_group = ""

            line = (
                f"{number}. [{format_time(step.timestamp)}] "
                f"{humanize_step(step)}"
            )
            self._insert(line + "\n", "step")
            screenshot = images.get(source_index)
            if screenshot is not None:
                self._insert_screenshot(screenshot, number)

    def _insert_screenshot(self, screenshot: ReportScreenshot, number: int) -> None:
        photo = self._load_photo(screenshot.path)
        if photo is None:
            self._insert(
                f"[Скриншот шага {number} недоступен для предпросмотра]\n",
                "muted",
            )
            return
        self._photos.append(photo)
        self._insert("\n", "image")
        self.text.image_create("end", image=photo)
        self.text.tag_add("image", "end-2c", "end-1c")
        self._insert("\n", "image")
        self._insert(f"Скриншот шага {number}\n", "caption")

    def _load_photo(self, path: Path) -> tk.PhotoImage | None:
        try:
            image = tk.PhotoImage(file=str(path))
        except (tk.TclError, OSError):
            return None
        width = max(1, image.width())
        height = max(1, image.height())
        factor = max(
            1,
            math.ceil(width / _MAX_PREVIEW_IMAGE_WIDTH),
            math.ceil(height / _MAX_PREVIEW_IMAGE_HEIGHT),
        )
        if factor > 1:
            try:
                image = image.subsample(factor, factor)
            except tk.TclError:
                return None
        return image

    # ------------------------------------------------------------------ действия
    def copy_report(self) -> None:
        """Скопировать весь отчёт: текст и все скриншоты в rich-форматах."""
        try:
            try:
                clipboard_screenshots = _cache_clipboard_screenshots(self.screenshots)
            except OSError:
                clipboard_screenshots = list(self.screenshots)
            html = build_clipboard_html(self.meta, self.steps, clipboard_screenshots)
            rtf = build_rtf(self.meta, self.steps, clipboard_screenshots)
            text = build_text(self.meta, self.steps)
        except Exception as exc:
            self._set_status(f"Не удалось подготовить баг-репорт: {exc}", DANGER)
            return

        try:
            writer = self._clipboard_writer or copy_rich_clipboard
            rich_copied = bool(
                writer(html=html, rtf=rtf, text=text)
            )
        except Exception:
            rich_copied = False

        if rich_copied:
            count = len(self.screenshots)
            if count:
                word = plural_ru(count, "скриншот", "скриншота", "скриншотов")
                message = f"Баг-репорт скопирован: текст и {count} {word}."
            else:
                message = "Баг-репорт скопирован: текст отчёта."
            self._set_status(message, SUCCESS)
            return

        if self._copy_plain_text(text):
            self._set_status(
                "Скопирован только текст: вставка скриншотов в буфер на этой "
                "системе недоступна.",
                WARN,
            )
        else:
            self._set_status("Не удалось скопировать баг-репорт в буфер обмена.", DANGER)

    def _copy_plain_text(self, text: str) -> bool:
        try:
            self.window.clipboard_clear()
            self.window.clipboard_append(text)
            self.window.update_idletasks()
        except tk.TclError:
            return False
        return True

    def _set_status(self, text: str, color: str) -> None:
        if self._closed:
            return
        try:
            self.status_label.configure(text=text, fg=color)
        except tk.TclError:
            pass

    def _open_html(self) -> None:
        if self.html_path is None:
            return
        try:
            webbrowser.open(self.html_path.resolve().as_uri())
        except Exception as exc:
            self._set_status(f"Не удалось открыть HTML-отчёт: {exc}", WARN)

    def _open_folder(self) -> None:
        if self.export_dir is None:
            return
        try:
            open_path(self.export_dir)
        except Exception as exc:
            self._set_status(f"Не удалось открыть папку отчёта: {exc}", WARN)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.window.destroy()
        except tk.TclError:
            pass
        if self._on_close is not None:
            try:
                self._on_close()
            except Exception:
                pass
