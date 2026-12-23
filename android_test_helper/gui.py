"""Графический интерфейс Android Test Helper (Tkinter, только стандартная библиотека)."""

from __future__ import annotations

import os
import queue
import threading
import traceback
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter as tk

from . import __version__
from .adb_client import AdbClient
from .config import AppConfig, find_adb, load_config, resolve_adb, save_config
from .helper_client import find_helper_apk
from .metadata import compose_report_meta, get_git_info
from .models import AndroidInfo, AppInfo, GitInfo
from .recorder import Recorder
from .report import (
    collect_report_screenshots,
    create_export_directory,
    export_report,
    humanize_step,
    humanize_step_base,
    is_user_step,
)
from .report_preview import ReportPreviewDialog
from .screen_context import step_group_label
from .updater import (
    UpdateResult,
    install_installed_update,
    restart_application,
    update_application,
)
from .utils import (
    default_export_parent,
    format_elapsed,
    format_time,
    open_path,
    steps_word,
)

# --------------------------------------------------------------------------- палитра
BG = "#F2F5FA"
CARD = "#FFFFFF"
BORDER = "#D9E2EF"
HEADER_BG = "#172554"
TEXT = "#0F172A"
MUTED = "#64748B"
SUCCESS = "#059669"
DANGER = "#DC2626"
WARN = "#B45309"
PRIMARY = "#2563EB"
SELECT = "#DBEAFE"
FONT = "Segoe UI"


class AndroidTestHelperApp:
    POLL_MS = 150

    def __init__(
        self,
        root: tk.Tk,
        *,
        config_path: str | os.PathLike[str] | None = None,
        auto_refresh: bool = True,
        client_factory=AdbClient,
        git_reader=get_git_info,
        adb_finder=find_adb,
        update_runner=update_application,
        restart_runner=restart_application,
        apply_runner=install_installed_update,
    ) -> None:
        self.root = root
        self._config_path = config_path
        self._client_factory = client_factory
        self._git_reader = git_reader
        self._adb_finder = adb_finder
        self._update_runner = update_runner
        self._restart_runner = restart_runner
        self._apply_update_runner = apply_runner
        self.config: AppConfig = load_config(config_path)

        self._closed = False
        self._busy = False
        self._busy_text = ""
        self._recording = False
        self._recorder: Recorder | None = None
        self.client: AdbClient | None = None
        self._helper_monitor = None
        self._helper_monitor_connected = False
        self._helper_monitor_seq = 0

        self._devices = []
        self._device_by_label: dict[str, object] = {}
        self._selected_serial = self.config.device_serial
        self._active_package = self.config.package_name.strip()
        self._active_project = self.config.project_path.strip()
        self._packages: list[str] = []
        self._android_info: AndroidInfo | None = None
        self._app_info: AppInfo | None = None
        self._git_info: GitInfo | None = None

        self._session_android: AndroidInfo | None = None
        self._session_app: AppInfo | None = None
        self._session_git: GitInfo | None = None
        self._session_serial = ""
        self._session_package = ""

        self._connection_seq = 0
        self._packages_seq = 0
        self._header_seq = 0
        self._displayed_count = 0
        self._tree_signatures: dict[str, tuple] = {}
        self._tree_rendered_counts: dict[str, int] = {}
        self._last_export: Path | None = None
        self._preview_dialog: ReportPreviewDialog | None = None
        self._ui_queue: queue.Queue = queue.Queue()
        self._poll_after_id: str | None = None
        self._startup_after_id: str | None = None

        self._build_ui()
        self._apply_config()
        self._update_controls()
        self._update_status()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.report_callback_exception = self._report_callback_exception
        self._schedule_poll()
        if auto_refresh:
            self._startup_after_id = self.root.after(150, self._startup)

    # ------------------------------------------------------------------ построение интерфейса
    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=TEXT, font=(FONT, 10))
        style.configure("TEntry", fieldbackground="#FFFFFF", foreground=TEXT, padding=(8, 6))
        style.map(
            "TEntry",
            fieldbackground=[("disabled", "#EEF2F7")],
            foreground=[("disabled", MUTED)],
        )
        style.configure(
            "TCombobox",
            fieldbackground="#FFFFFF",
            background="#FFFFFF",
            foreground=TEXT,
            arrowcolor=MUTED,
            padding=(8, 6),
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", "#FFFFFF"), ("disabled", "#EEF2F7")],
            foreground=[("readonly", TEXT), ("disabled", MUTED)],
            selectbackground=[("readonly", "#FFFFFF")],
            selectforeground=[("readonly", TEXT)],
            background=[("readonly", "#FFFFFF"), ("disabled", "#EEF2F7")],
        )

        style.configure(
            "Record.TButton",
            background=DANGER,
            foreground="#FFFFFF",
            borderwidth=0,
            focusthickness=0,
            padding=(14, 8),
            font=(FONT, 10, "bold"),
        )
        style.map(
            "Record.TButton",
            background=[("disabled", "#F1B9B9"), ("pressed", "#991B1B"), ("active", "#B91C1C")],
            foreground=[("disabled", "#FEF2F2"), ("!disabled", "#FFFFFF")],
        )
        style.configure(
            "Secondary.TButton",
            background="#E8EEF7",
            foreground=TEXT,
            borderwidth=0,
            focusthickness=0,
            padding=(12, 8),
            font=(FONT, 10),
        )
        style.map(
            "Secondary.TButton",
            background=[("disabled", "#F1F5F9"), ("pressed", "#CBD5E1"), ("active", "#DCE5F2")],
            foreground=[("disabled", "#94A3B8"), ("!disabled", TEXT)],
        )
        style.configure(
            "Icon.TButton",
            background="#E8EEF7",
            foreground=TEXT,
            borderwidth=0,
            focusthickness=0,
            padding=(6, 5),
            font=(FONT, 11),
        )
        style.map(
            "Icon.TButton",
            background=[("disabled", "#F1F5F9"), ("pressed", "#CBD5E1"), ("active", "#DCE5F2")],
            foreground=[("disabled", "#94A3B8"), ("!disabled", TEXT)],
        )
        style.configure(
            "Header.TButton",
            background="#2563EB",
            foreground="#FFFFFF",
            borderwidth=0,
            focusthickness=0,
            padding=(14, 7),
            font=(FONT, 10, "bold"),
        )
        style.map(
            "Header.TButton",
            background=[("disabled", "#334155"), ("pressed", "#1E40AF"), ("active", "#1D4ED8")],
            foreground=[("disabled", "#94A3B8"), ("!disabled", "#FFFFFF")],
        )
        style.configure(
            "Success.TButton",
            background=SUCCESS,
            foreground="#FFFFFF",
            borderwidth=0,
            focusthickness=0,
            padding=(18, 10),
            font=(FONT, 10, "bold"),
        )
        style.map(
            "Success.TButton",
            background=[("disabled", "#A7D8C5"), ("pressed", "#047857"), ("active", "#047857")],
            foreground=[("disabled", "#F0FDF4"), ("!disabled", "#FFFFFF")],
        )

        style.configure(
            "Steps.Treeview",
            background=CARD,
            fieldbackground=CARD,
            foreground=TEXT,
            borderwidth=0,
            relief="flat",
            rowheight=32,
            font=(FONT, 10),
        )
        style.map(
            "Steps.Treeview",
            background=[("selected", SELECT)],
            foreground=[("selected", TEXT)],
        )
        style.configure(
            "Steps.Treeview.Heading",
            background="#F1F5F9",
            foreground="#475569",
            relief="flat",
            padding=(8, 8),
            font=(FONT, 9, "bold"),
        )
        style.map("Steps.Treeview.Heading", background=[("active", "#E2E8F0")])
        style.configure("TPanedwindow", background=BG)

    def _make_card(self, parent: tk.Widget, title: str) -> tuple[tk.Frame, tk.Frame]:
        card = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        tk.Label(
            card, text=title, bg=CARD, fg=TEXT, font=(FONT, 10, "bold"), anchor="w"
        ).pack(fill="x", padx=16, pady=(11, 6))
        body = tk.Frame(card, bg=CARD)
        body.pack(fill="both", expand=True, padx=16, pady=(0, 11))
        return card, body

    def _build_ui(self) -> None:
        self.root.title("Android Test Helper — баг-репорты из эмулятора")
        self.root.configure(bg=BG)
        self._configure_styles()

        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        width = min(1180, max(1060, screen_w - 80))
        height = min(800, max(700, screen_h - 90))
        x = max(0, (screen_w - width) // 2)
        y = max(0, (screen_h - height) // 2 - 20)
        self.root.geometry(f"{width}x{height}+{x}+{y}")
        self.root.minsize(1040, 700)

        icon_path = Path(__file__).resolve().parent.parent / "assets" / "icon.png"
        if icon_path.is_file():
            try:
                self._icon_image = tk.PhotoImage(file=str(icon_path))
                self.root.iconphoto(True, self._icon_image)
            except tk.TclError:
                pass

        header = tk.Frame(self.root, bg=HEADER_BG)
        header.pack(fill="x")
        tk.Label(
            header,
            text="Android Test Helper",
            bg=HEADER_BG,
            fg="#FFFFFF",
            font=(FONT, 21, "bold"),
        ).pack(anchor="w", padx=24, pady=(13, 0))
        tk.Label(
            header,
            text="Записывайте шаги из Android-эмулятора и выгружайте готовый баг-репорт",
            bg=HEADER_BG,
            fg="#CBD5E1",
            font=(FONT, 10),
        ).pack(anchor="w", padx=24, pady=(1, 12))
        header_actions = tk.Frame(header, bg=HEADER_BG)
        header_actions.place(relx=1.0, rely=0.5, anchor="e", x=-24)
        self.update_button = ttk.Button(
            header_actions,
            text=f"↻ Обновить приложение (версия {__version__})",
            style="Header.TButton",
            command=self._on_update_clicked,
        )
        self.update_button.pack(anchor="e")
        tk.Label(
            header_actions,
            text="adb  •  getevent  •  uiautomator  •  git",
            bg=HEADER_BG,
            fg="#93C5FD",
            font=(FONT, 10, "bold"),
        ).pack(anchor="e", pady=(5, 0))

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=18, pady=14)
        body.grid_columnconfigure(0, minsize=392, weight=0)
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)

        left_wrap = tk.Frame(body, bg=BG)
        left_wrap.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        left_wrap.grid_rowconfigure(0, weight=1)
        left_wrap.grid_columnconfigure(0, weight=1)
        self.left_canvas = tk.Canvas(left_wrap, bg=BG, highlightthickness=0, bd=0, width=392, height=100)
        self.left_canvas.grid(row=0, column=0, sticky="nsew")
        self.left_scrollbar = ttk.Scrollbar(left_wrap, orient="vertical", command=self.left_canvas.yview)
        self.left_scrollbar.grid(row=0, column=1, sticky="ns")
        self.left_scrollbar.grid_remove()
        left = tk.Frame(self.left_canvas, bg=BG)
        left.grid_columnconfigure(0, weight=1)
        self._left_inner = left
        self._left_window = self.left_canvas.create_window((0, 0), window=left, anchor="nw")
        left.bind("<Configure>", self._on_left_inner_configure)
        self.left_canvas.bind("<Configure>", self._on_left_canvas_configure)
        self.left_canvas.configure(yscrollcommand=self._on_left_yscroll)
        self._left_has_scrollbar = False
        self.root.bind_all("<MouseWheel>", self._on_left_mousewheel, add="+")
        self.root.bind_all("<Button-4>", self._on_left_mousewheel, add="+")
        self.root.bind_all("<Button-5>", self._on_left_mousewheel, add="+")

        self._build_connection_card(left)
        self._build_header_card(left)
        self._build_report_fields_card(left)

        self._build_steps_panel(body)

    def _build_connection_card(self, parent: tk.Widget) -> None:
        card, body = self._make_card(parent, "Подключение")
        card.grid(row=0, column=0, sticky="ew")
        body.grid_columnconfigure(1, weight=1)

        def label(text: str, row: int) -> None:
            tk.Label(
                body, text=text, bg=CARD, fg=MUTED, font=(FONT, 9), anchor="w"
            ).grid(row=row, column=0, sticky="w", pady=3, padx=(0, 10))

        self.adb_var = tk.StringVar()
        self.device_var = tk.StringVar()
        self.package_var = tk.StringVar()
        self.project_var = tk.StringVar()

        label("ADB", 0)
        adb_row = tk.Frame(body, bg=CARD)
        adb_row.grid(row=0, column=1, sticky="ew", pady=3)
        adb_row.grid_columnconfigure(0, weight=1)
        self.adb_entry = ttk.Entry(adb_row, textvariable=self.adb_var, font=(FONT, 10))
        self.adb_entry.grid(row=0, column=0, sticky="ew")
        self.adb_browse_button = ttk.Button(
            adb_row, text="…", width=3, style="Icon.TButton", command=self._browse_adb
        )
        self.adb_browse_button.grid(row=0, column=1, padx=(6, 0))
        self.adb_entry.bind("<Return>", self._on_adb_return)

        label("Устройство", 1)
        device_row = tk.Frame(body, bg=CARD)
        device_row.grid(row=1, column=1, sticky="ew", pady=3)
        device_row.grid_columnconfigure(0, weight=1)
        self.device_combo = ttk.Combobox(
            device_row, textvariable=self.device_var, state="readonly", font=(FONT, 10)
        )
        self.device_combo.grid(row=0, column=0, sticky="ew")
        self.device_refresh_button = ttk.Button(
            device_row, text="↻", width=3, style="Icon.TButton", command=self.refresh_connection
        )
        self.device_refresh_button.grid(row=0, column=1, padx=(6, 0))
        self.device_combo.bind("<<ComboboxSelected>>", self._on_device_selected)

        label("Приложение", 2)
        package_row = tk.Frame(body, bg=CARD)
        package_row.grid(row=2, column=1, sticky="ew", pady=3)
        package_row.grid_columnconfigure(0, weight=1)
        self.package_combo = ttk.Combobox(
            package_row, textvariable=self.package_var, state="normal", font=(FONT, 10)
        )
        self.package_combo.grid(row=0, column=0, sticky="ew")
        self.package_refresh_button = ttk.Button(
            package_row, text="↻", width=3, style="Icon.TButton", command=self.refresh_connection
        )
        self.package_refresh_button.grid(row=0, column=1, padx=(6, 0))
        for sequence in ("<<ComboboxSelected>>", "<Return>", "<FocusOut>"):
            self.package_combo.bind(sequence, self._on_package_event)

        label("Проект (git)", 3)
        project_row = tk.Frame(body, bg=CARD)
        project_row.grid(row=3, column=1, sticky="ew", pady=3)
        project_row.grid_columnconfigure(0, weight=1)
        self.project_entry = ttk.Entry(project_row, textvariable=self.project_var, font=(FONT, 10))
        self.project_entry.grid(row=0, column=0, sticky="ew")
        self.project_browse_button = ttk.Button(
            project_row, text="…", width=3, style="Icon.TButton", command=self._browse_project
        )
        self.project_browse_button.grid(row=0, column=1, padx=(6, 0))
        self.project_entry.bind("<Return>", self._on_project_event)
        self.project_entry.bind("<FocusOut>", self._on_project_event)

        label("Помощник", 4)
        helper_row = tk.Frame(body, bg=CARD)
        helper_row.grid(row=4, column=1, sticky="ew", pady=3)
        helper_row.grid_columnconfigure(0, weight=1)
        self.helper_status_label = tk.Label(
            helper_row,
            text="— Недоступен",
            bg=CARD,
            fg=MUTED,
            font=(FONT, 9, "bold"),
            anchor="w",
        )
        self.helper_status_label.grid(row=0, column=0, sticky="w")
        self.helper_install_button = ttk.Button(
            body,
            text="Установить и подключить помощника",
            style="Secondary.TButton",
            command=self.install_helper,
        )
        self.helper_install_button.grid(
            row=5, column=0, columnspan=2, sticky="ew", pady=(5, 0)
        )

        hint = tk.Label(
            body,
            text=(
                "↻ — обновить данные с устройства, «…» — выбрать файл или папку.\n"
                "AccessibilityHelper подключается автоматически."
            ),
            bg=CARD,
            fg=MUTED,
            font=(FONT, 8),
            anchor="w",
            justify="left",
            wraplength=330,
        )
        hint.grid(row=6, column=0, columnspan=2, sticky="w", pady=(3, 0))

        self._settings_widgets = [
            self.adb_entry,
            self.adb_browse_button,
            self.device_combo,
            self.device_refresh_button,
            self.package_combo,
            self.package_refresh_button,
            self.project_entry,
            self.project_browse_button,
        ]

    def _build_header_card(self, parent: tk.Widget) -> None:
        card, body = self._make_card(parent, "Шапка баг-репорта")
        card.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        body.grid_columnconfigure(1, weight=1)
        self.header_values: dict[str, tk.Label] = {}
        rows = (("android", "Android"), ("app", "Приложение"), ("branch", "Ветка"), ("commit", "Коммит"))
        for row, (key, title) in enumerate(rows):
            tk.Label(
                body, text=title, bg=CARD, fg=MUTED, font=(FONT, 9), anchor="w"
            ).grid(row=row, column=0, sticky="nw", pady=3, padx=(0, 10))
            value = tk.Label(
                body,
                text="—",
                bg=CARD,
                fg=TEXT,
                font=(FONT, 10),
                anchor="w",
                justify="left",
                wraplength=250,
            )
            value.grid(row=row, column=1, sticky="w", pady=3)
            self.header_values[key] = value

        self.platform_version_var = tk.StringVar()
        self.configuration_var = tk.StringVar()
        self.ib_type_var = tk.StringVar()
        self.login_password_var = tk.StringVar()
        self.dt_path_var = tk.StringVar()
        self.server_entries: dict[str, ttk.Entry] = {}
        server_rows = (
            ("platform_version", "Версия платформы", self.platform_version_var),
            ("configuration", "Конфигурация", self.configuration_var),
            ("ib_type", "Тип ИБ", self.ib_type_var),
            ("login_password", "Лог/пар", self.login_password_var),
            ("dt_path", "Путь к ДТ", self.dt_path_var),
        )
        for row, (key, title, variable) in enumerate(server_rows, start=len(rows)):
            tk.Label(
                body, text=title, bg=CARD, fg=MUTED, font=(FONT, 9), anchor="w"
            ).grid(row=row, column=0, sticky="w", pady=3, padx=(0, 10))
            entry = ttk.Entry(body, textvariable=variable, font=(FONT, 10))
            entry.grid(row=row, column=1, sticky="ew", pady=3)
            entry.bind("<FocusOut>", self._on_server_field_event)
            entry.bind("<Return>", self._on_server_field_event)
            self.server_entries[key] = entry

    def _build_report_fields_card(self, parent: tk.Widget) -> None:
        card, body = self._make_card(parent, "Текст баг-репорта")
        card.grid(row=2, column=0, sticky="ew", pady=(12, 0))
        body.grid_columnconfigure(0, weight=1)
        tk.Label(
            body, text="Заголовок (обязательно)", bg=CARD, fg=MUTED, font=(FONT, 9), anchor="w"
        ).grid(row=0, column=0, sticky="w")
        self.title_var = tk.StringVar()
        self.title_entry = ttk.Entry(body, textvariable=self.title_var, font=(FONT, 10))
        self.title_entry.grid(row=1, column=0, sticky="ew", pady=(3, 6))
        tk.Label(
            body, text="Описание (необязательно)", bg=CARD, fg=MUTED, font=(FONT, 9), anchor="w"
        ).grid(row=2, column=0, sticky="w")
        self.description_text = tk.Text(
            body,
            width=30,
            height=3,
            wrap="word",
            font=(FONT, 10),
            bg="#FFFFFF",
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=PRIMARY,
            padx=8,
            pady=6,
        )
        self.description_text.grid(row=3, column=0, sticky="ew", pady=(3, 0))
        tk.Label(
            body,
            text="Ожидаемый результат (необязательно)",
            bg=CARD,
            fg=MUTED,
            font=(FONT, 9),
            anchor="w",
        ).grid(row=4, column=0, sticky="w", pady=(8, 0))
        self.expected_text = tk.Text(
            body,
            width=30,
            height=2,
            wrap="word",
            font=(FONT, 10),
            bg="#FFFFFF",
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=PRIMARY,
            padx=8,
            pady=6,
        )
        self.expected_text.grid(row=5, column=0, sticky="ew", pady=(3, 0))
        tk.Label(
            body,
            text="Фактический результат (необязательно)",
            bg=CARD,
            fg=MUTED,
            font=(FONT, 9),
            anchor="w",
        ).grid(row=6, column=0, sticky="w", pady=(8, 0))
        self.actual_text = tk.Text(
            body,
            width=30,
            height=2,
            wrap="word",
            font=(FONT, 10),
            bg="#FFFFFF",
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=PRIMARY,
            padx=8,
            pady=6,
        )
        self.actual_text.grid(row=7, column=0, sticky="ew", pady=(3, 0))

    def _build_steps_panel(self, parent: tk.Widget) -> None:
        panel = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        panel.grid(row=0, column=1, sticky="nsew")
        panel.grid_columnconfigure(0, weight=1)
        panel.grid_rowconfigure(2, weight=1)

        top = tk.Frame(panel, bg=CARD)
        top.grid(row=0, column=0, sticky="ew", padx=20, pady=(15, 4))
        top.grid_columnconfigure(0, weight=1)
        tk.Label(
            top, text="Шаги тестирования", bg=CARD, fg=TEXT, font=(FONT, 14, "bold")
        ).grid(row=0, column=0, sticky="w")
        self.status_label = tk.Label(
            top, text="○ Ожидание записи", bg=CARD, fg=MUTED, font=(FONT, 10, "bold")
        )
        self.status_label.grid(row=0, column=1, sticky="e")

        toolbar = tk.Frame(panel, bg=CARD)
        toolbar.grid(row=1, column=0, sticky="ew", padx=20, pady=(4, 10))
        self.start_button = ttk.Button(
            toolbar, text="● Начать запись", style="Record.TButton", command=self.start_recording
        )
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(
            toolbar, text="■ Остановить", style="Secondary.TButton", command=self.stop_recording
        )
        self.stop_button.pack(side="left", padx=(8, 0))
        self.add_step_button = ttk.Button(
            toolbar, text="+ Добавить шаг", style="Secondary.TButton", command=self.add_step_dialog
        )
        self.add_step_button.pack(side="left", padx=(8, 0))
        self.screenshot_button = ttk.Button(
            toolbar,
            text="Сделать скриншот",
            style="Secondary.TButton",
            command=self.take_screenshot,
        )
        self.screenshot_button.pack(side="left", padx=(8, 0))

        self.steps_notebook = ttk.Notebook(panel)
        self.steps_notebook.grid(row=2, column=0, sticky="nsew", padx=20, pady=(0, 4))
        self.user_tab = tk.Frame(self.steps_notebook, bg=CARD)
        self.raw_tab = tk.Frame(self.steps_notebook, bg=CARD)
        self.steps_notebook.add(self.user_tab, text="Пользовательские шаги")
        self.steps_notebook.add(self.raw_tab, text="Сырые шаги")
        self._build_user_step_actions(self.user_tab)
        self.user_steps_tree, self.user_empty_label = self._build_steps_tree(
            self.user_tab, "Действие", "Здесь появятся шаги, выполненные в эмуляторе"
        )
        self.user_steps_tree.bind("<<TreeviewSelect>>", self._on_step_selection_changed)
        self.user_steps_tree.bind("<F2>", self._on_edit_step_key)
        self.user_steps_tree.bind("<Delete>", self._on_delete_step_key)
        self.raw_steps_tree, self.raw_empty_label = self._build_steps_tree(
            self.raw_tab, "Шаг", "Здесь появятся шаги, выполненные в эмуляторе"
        )
        # Совместимость с предыдущей версией интерфейса.
        self.steps_tree = self.user_steps_tree
        self.empty_label = self.user_empty_label

        self.message_label = tk.Label(
            panel,
            text="",
            bg=CARD,
            fg=MUTED,
            font=(FONT, 9),
            anchor="w",
            justify="left",
            wraplength=660,
        )
        self.message_label.grid(row=3, column=0, sticky="ew", padx=20, pady=(4, 0))

        footer = tk.Frame(panel, bg=CARD)
        footer.grid(row=4, column=0, sticky="ew", padx=20, pady=(10, 16))
        self.export_button = ttk.Button(
            footer, text="Экспортировать баг-репорт", style="Success.TButton", command=self.export_report
        )
        self.export_button.pack(side="left")
        self.preview_button = ttk.Button(
            footer,
            text="Просмотр баг-репорта",
            style="Secondary.TButton",
            command=self.preview_report,
        )
        self.preview_button.pack(side="left", padx=(10, 0))
        self.open_folder_button = ttk.Button(
            footer, text="Открыть папку отчёта", style="Secondary.TButton", command=self.open_export_folder
        )
        self.open_folder_button.pack(side="left", padx=(10, 0))

        panel.bind("<Configure>", self._on_panel_configure)

    def _build_user_step_actions(self, parent: tk.Widget) -> None:
        bar = tk.Frame(parent, bg=CARD)
        bar.pack(side="bottom", fill="x", pady=(8, 0))
        self.edit_step_button = ttk.Button(
            bar,
            text="Редактировать шаг (F2)",
            style="Secondary.TButton",
            command=self.edit_selected_step,
        )
        self.edit_step_button.pack(side="left")
        self.delete_step_button = ttk.Button(
            bar,
            text="Удалить шаг (Delete)",
            style="Secondary.TButton",
            command=self.delete_selected_step,
        )
        self.delete_step_button.pack(side="left", padx=(8, 0))

    def _build_steps_tree(
        self, parent: tk.Widget, heading: str, empty_text: str
    ) -> tuple[ttk.Treeview, tk.Label]:
        frame = tk.Frame(parent, bg=CARD)
        frame.pack(fill="both", expand=True)
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=1)
        tree = ttk.Treeview(
            frame,
            columns=("no", "time", "step"),
            show="headings",
            selectmode="browse",
            style="Steps.Treeview",
            height=12,
        )
        tree.heading("no", text="№")
        tree.heading("time", text="Время")
        tree.heading("step", text=heading, anchor="w")
        tree.column("no", width=52, minwidth=44, anchor="center", stretch=False)
        tree.column("time", width=80, minwidth=70, anchor="center", stretch=False)
        tree.column("step", width=420, minwidth=200, anchor="w", stretch=True)
        tree.grid(row=0, column=0, sticky="nsew")
        tree.tag_configure(
            "group",
            background="#EEF2F7",
            foreground="#1E3A8A",
            font=(FONT, 9, "bold"),
        )
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=scrollbar.set)
        tree.bind("<Double-1>", self._on_step_double_click)
        empty_label = tk.Label(
            frame,
            text=empty_text,
            bg=CARD,
            fg=MUTED,
            font=(FONT, 10),
        )
        empty_label.place(relx=0.5, rely=0.56, anchor="center")
        return tree, empty_label

    # ------------------------------------------------------------------ конфигурация и запуск
    def _apply_config(self) -> None:
        self.adb_var.set(self.config.adb_path)
        self.package_var.set(self.config.package_name)
        self.project_var.set(self.config.project_path)
        self.platform_version_var.set(self.config.platform_version)
        self.configuration_var.set(self.config.configuration)
        self.ib_type_var.set(self.config.ib_type)
        self.login_password_var.set(self.config.login_password)
        self.dt_path_var.set(self.config.dt_path)
        self._selected_serial = self.config.device_serial
        self._active_package = self.config.package_name.strip()
        self._active_project = self.config.project_path.strip()
        self._update_header_preview()

    def _settings_editable(self) -> bool:
        return not self._closed and not self._recording and not self._busy

    def _save_config(self) -> None:
        self.config.adb_path = self.adb_var.get().strip()
        self.config.device_serial = self._selected_serial
        self.config.package_name = self.package_var.get().strip()
        self.config.project_path = self.project_var.get().strip()
        self.config.platform_version = self.platform_version_var.get().strip()
        self.config.configuration = self.configuration_var.get().strip()
        self.config.ib_type = self.ib_type_var.get().strip()
        self.config.login_password = self.login_password_var.get().strip()
        self.config.dt_path = self.dt_path_var.get().strip()
        try:
            save_config(self.config, self._config_path)
        except OSError as exc:
            self._set_message(f"Не удалось сохранить настройки: {exc}", "warning")

    def _on_server_field_event(self, event=None):
        self._save_config()
        return None

    def _startup(self) -> None:
        if self._closed:
            return
        raw = self.adb_var.get().strip()
        resolved = resolve_adb(raw) if raw else None
        if resolved is None and raw:
            # возможно, в настройках сохранён устаревший путь — пробуем найти adb автоматически
            auto = self._adb_finder()
            if auto:
                raw = auto
                resolved = auto
        if resolved is None and not raw:
            resolved = self._adb_finder()
        if resolved is None:
            if raw:
                self._set_message(
                    f"ADB не найден по пути: {raw}. Нажмите «…» и выберите adb.exe вручную.", "error"
                )
            else:
                self._set_message(
                    "ADB не найден. Нажмите «…» рядом с полем «ADB» и укажите путь к adb.exe.", "error"
                )
            self._update_controls()
            return
        self.adb_var.set(resolved)
        self.refresh_connection()

    # ------------------------------------------------------------------ выбор файлов и папок
    def _browse_adb(self) -> None:
        if not self._settings_editable():
            return
        initial = None
        current = self.adb_var.get().strip()
        if current:
            path = Path(current)
            if path.is_file():
                initial = str(path.parent)
            elif path.is_dir():
                initial = str(path)
        if initial is None:
            auto = self._adb_finder()
            if auto:
                initial = str(Path(auto).parent)
        try:
            filename = filedialog.askopenfilename(
                parent=self.root,
                title="Выберите adb.exe",
                initialdir=initial or str(Path.home()),
                filetypes=[("ADB", "adb.exe adb"), ("Все файлы", "*.*")],
            )
        except tk.TclError:
            return
        if not filename:
            return
        resolved = resolve_adb(filename)
        if resolved is None:
            self._set_message(f"Файл adb не найден: {filename}", "error")
            return
        self.adb_var.set(resolved)
        self.refresh_connection()

    def _browse_project(self) -> None:
        if not self._settings_editable():
            return
        current = self.project_var.get().strip()
        initial = current if current and Path(current).is_dir() else str(Path.home())
        try:
            directory = filedialog.askdirectory(
                parent=self.root,
                title="Выберите папку git-репозитория тестируемого приложения",
                initialdir=initial,
                mustexist=True,
            )
        except tk.TclError:
            return
        if not directory:
            return
        self.project_var.set(directory)
        self._apply_project_change()

    # ------------------------------------------------------------------ adb и устройства
    def _on_adb_return(self, event=None):
        self.refresh_connection()
        return "break"

    def refresh_connection(self) -> None:
        if self._closed or self._recording or self._busy:
            return
        self._stop_helper_monitor()
        raw = self.adb_var.get().strip()
        resolved = resolve_adb(raw) if raw else None
        if resolved is None and not raw:
            resolved = self._adb_finder()
        if resolved is None:
            self.client = None
            self._clear_devices()
            if raw:
                self._set_message(f"ADB не найден по пути: {raw}. Проверьте путь к adb.exe.", "error")
            else:
                self._set_message("ADB не найден. Укажите путь к adb.exe.", "error")
            self._update_controls()
            return
        self.adb_var.set(resolved)
        self.config.adb_path = resolved
        self._save_config()
        self.client = self._client_factory(resolved)
        self._connection_seq += 1
        seq = self._connection_seq
        client = self.client
        self._set_message("Поиск подключённых устройств…", "info")
        self._run_bg(
            client.list_devices,
            lambda devices, seq=seq, client=client: self._on_devices_loaded(seq, client, devices),
            lambda exc, seq=seq: self._on_devices_failed(seq, exc),
        )

    def _clear_devices(self) -> None:
        self._stop_helper_monitor()
        self._devices = []
        self._device_by_label = {}
        self._selected_serial = ""
        self.device_combo.configure(values=[])
        self.device_var.set("")
        self._packages = []
        self._packages_seq += 1
        self._header_seq += 1
        self.package_combo.configure(values=[])
        self._android_info = None
        self._app_info = None
        self._update_header_preview()
        self._update_controls()

    def _on_devices_loaded(self, seq: int, client: AdbClient, devices) -> None:
        if self._closed or seq != self._connection_seq or self._recording or self._busy:
            return
        if client is not self.client:
            return
        self._devices = list(devices)
        self._device_by_label = {device.label: device for device in self._devices}
        labels = [device.label for device in self._devices]
        self.device_combo.configure(values=labels)
        if not self._devices:
            self._clear_devices()
            self._set_message(
                "Устройства не найдены. Запустите Android-эмулятор и нажмите ↻ рядом с «Устройство».",
                "warning",
            )
            self._update_controls()
            return
        chosen = None
        for device in self._devices:
            if device.serial == self._selected_serial and device.is_online:
                chosen = device
                break
        if chosen is None:
            chosen = next((device for device in self._devices if device.is_online), self._devices[0])
        self.device_var.set(chosen.label)
        self._selected_serial = chosen.serial
        self.config.device_serial = chosen.serial
        self._save_config()
        self._on_device_changed()

    def _on_devices_failed(self, seq: int, exc: Exception) -> None:
        if self._closed or seq != self._connection_seq or self._recording:
            return
        self._clear_devices()
        self._set_message(f"Не удалось получить список устройств: {exc}", "error")
        self._update_controls()

    def _on_device_selected(self, event=None) -> None:
        if not self._settings_editable():
            return
        self._on_device_changed()

    def _on_device_changed(self) -> None:
        if self._closed or self._recording or self._busy:
            return
        device = self._device_by_label.get(self.device_var.get())
        if device is None:
            self._stop_helper_monitor()
            self._update_controls()
            return
        self._selected_serial = device.serial
        self.config.device_serial = device.serial
        self._save_config()
        self._packages_seq += 1
        seq = self._packages_seq
        self._android_info = None
        self._app_info = None
        self._update_header_preview()
        if not device.is_online:
            self._stop_helper_monitor()
            self.package_combo.configure(values=[])
            self._packages = []
            self._set_message(
                f"Устройство {device.serial} недоступно (состояние: {device.state}).", "warning"
            )
            self._update_controls()
            return
        self._start_helper_monitor()
        self._update_controls()
        if self.client is None:
            return
        client = self.client
        self._set_message(f"Устройство выбрано: {device.serial}. Загружаю список приложений…", "info")
        self._run_bg(
            lambda: client.list_packages(device.serial),
            lambda packages, seq=seq, serial=device.serial: self._on_packages_loaded(seq, serial, packages),
            lambda exc, seq=seq: self._on_packages_failed(seq, exc),
        )
        self._refresh_header_preview()

    def _on_packages_loaded(self, seq: int, serial: str, packages: list[str]) -> None:
        if self._closed or seq != self._packages_seq or self._recording or self._busy:
            return
        if serial != self._selected_serial:
            return
        self._packages = list(packages)
        self.package_combo.configure(values=self._packages)
        current = self.package_var.get().strip()
        if not current:
            if len(self._packages) == 1:
                self.package_var.set(self._packages[0])
                self._active_package = self._packages[0]
                self.config.package_name = self._packages[0]
                self._save_config()
                self._refresh_header_preview()
            elif self._packages:
                self._set_message(
                    f"Устройство подключено. Выберите пакет тестируемого приложения (найдено: {len(self._packages)}).",
                    "info",
                )
            else:
                self._set_message(
                    "Устройство подключено, но сторонних приложений не найдено. Введите имя пакета вручную.",
                    "info",
                )

    def _on_packages_failed(self, seq: int, exc: Exception) -> None:
        if self._closed or seq != self._packages_seq or self._recording or self._busy:
            return
        self._set_message(f"Не удалось получить список приложений: {exc}", "warning")

    # ------------------------------------------------------------------ пакет и проект
    def _on_package_event(self, event=None):
        self._apply_package_change()
        return None

    def _apply_package_change(self) -> None:
        if not self._settings_editable():
            return
        value = self.package_var.get().strip()
        if value == getattr(self, "_active_package", None):
            return
        self._active_package = value
        self.config.package_name = value
        self._save_config()
        self._app_info = None
        self._update_header_preview()
        self._refresh_header_preview()

    def _on_project_event(self, event=None):
        self._apply_project_change()
        return None

    def _apply_project_change(self) -> None:
        if not self._settings_editable():
            return
        value = self.project_var.get().strip()
        if value == getattr(self, "_active_project", None):
            return
        self._active_project = value
        self.config.project_path = value
        self._save_config()
        self._git_info = None
        self._update_header_preview()
        self._refresh_header_preview()

    def _refresh_header_preview(self) -> None:
        if self._closed:
            return
        self._header_seq += 1
        seq = self._header_seq
        client = self.client
        serial = self._selected_serial
        package = self.package_var.get().strip()
        project = self.project_var.get().strip()
        git_reader = self._git_reader

        def work():
            android = None
            app = None
            android_error = ""
            app_error = ""
            if client is not None and serial:
                try:
                    android = client.get_android_info(serial)
                except Exception as exc:
                    android_error = str(exc)
                if package:
                    try:
                        app = client.get_app_info(serial, package)
                    except Exception as exc:
                        app_error = str(exc)
            git = git_reader(project) if project else GitInfo(error="Папка проекта не выбрана.")
            return android, app, git, android_error, app_error

        self._run_bg(
            work,
            lambda result, seq=seq: self._on_header_loaded(seq, result),
            lambda exc, seq=seq: self._on_header_failed(seq, exc),
        )

    def _on_header_loaded(self, seq: int, result) -> None:
        if self._closed or seq != self._header_seq:
            return
        android, app, git, android_error, app_error = result
        self._android_info = android
        self._app_info = app
        self._git_info = git
        self._update_header_preview()
        if self._recording or self._busy:
            return
        package = self.package_var.get().strip()
        project = self.project_var.get().strip()
        if app_error:
            self._set_message(f"Не удалось определить версию приложения: {app_error}", "warning")
        elif not package:
            self._set_message("Выберите или введите имя пакета тестируемого приложения.", "info")
        elif not project:
            self._set_message("Выберите git-репозиторий — из него будут взяты ветка и коммит.", "info")
        elif not git.available:
            self._set_message(
                f"Не удалось определить ветку и коммит: {git.error or 'неизвестная ошибка'}", "warning"
            )
        elif android_error or not android:
            self._set_message(
                f"Не удалось получить версию Android: {android_error or 'устройство недоступно'}", "warning"
            )
        else:
            self._set_message("Шапка баг-репорта заполнена. Можно начинать запись.", "success")

    def _on_header_failed(self, seq: int, exc: Exception) -> None:
        if self._closed or seq != self._header_seq:
            return
        if not self._recording and not self._busy:
            self._set_message(f"Не удалось обновить шапку баг-репорта: {exc}", "error")

    def _update_header_preview(self) -> None:
        android = self._android_info
        if android and (android.version or android.api_level):
            text = "Android"
            if android.version:
                text += f" {android.version}"
            if android.api_level:
                text += f" (API {android.api_level})"
        else:
            text = "—"
        self.header_values["android"].configure(text=text)

        package = self.package_var.get().strip()
        app = self._app_info
        if app is None:
            app_text = f"{package} (версия не определена)" if package else "не выбрано"
        else:
            parts = []
            if app.version_name and app.version_code:
                parts.append(f"{app.version_name} (код {app.version_code})")
            elif app.version_name:
                parts.append(app.version_name)
            elif app.version_code:
                parts.append(f"код {app.version_code}")
            else:
                parts.append("версия не определена")
            prefix = f"{app.package} • " if app.package else ""
            app_text = prefix + " ".join(parts)
        self.header_values["app"].configure(text=app_text)

        git = self._git_info
        if git is not None and git.available:
            branch = git.branch or "—"
            commit = git.short_commit or git.commit[:7]
            if git.dirty:
                commit += " (есть изменения)"
        else:
            branch = "—"
            commit = "—"
        self.header_values["branch"].configure(text=branch)
        self.header_values["commit"].configure(text=commit)

    # ------------------------------------------------------------------ запись
    def start_recording(self) -> None:
        if self._closed or self._recording or self._busy:
            return
        raw_adb = self.adb_var.get().strip()
        resolved_adb = resolve_adb(raw_adb) if raw_adb else None
        if resolved_adb is None:
            self._set_message("ADB не найден. Укажите путь к adb.exe и обновите список устройств.", "error")
            return
        serial = self._selected_serial.strip()
        if not serial:
            self._set_message(
                "Сначала выберите устройство: запустите эмулятор и нажмите ↻ рядом с «Устройство».",
                "error",
            )
            return
        device = self._device_by_label.get(self.device_var.get())
        if device is not None and not device.is_online:
            self._set_message(
                f"Устройство {device.serial} недоступно (состояние: {device.state}). "
                "Запустите эмулятор и обновите список.",
                "error",
            )
            return
        package = self.package_var.get().strip()
        if not package:
            self._set_message("Выберите или введите имя пакета тестируемого приложения.", "error")
            return
        project = self.project_var.get().strip()
        if not project:
            self._set_message(
                "Выберите git-репозиторий: из него будут взяты ветка и коммит.", "error"
            )
            return
        if self._recorder is not None and self._recorder.step_count() > 0:
            if not messagebox.askyesno(
                "Новая запись",
                "Текущие шаги будут очищены. Начать новую запись?",
                parent=self.root,
            ):
                return

        self.config.adb_path = resolved_adb
        self.config.device_serial = serial
        self.config.package_name = package
        self.config.project_path = project
        self._save_config()
        self.adb_var.set(resolved_adb)
        client = self._client_factory(resolved_adb)
        self.client = client
        self._connection_seq += 1
        self._packages_seq += 1
        self._header_seq += 1

        self._busy = True
        self._busy_text = "… Подготовка к записи"
        self._stop_helper_monitor()
        self._set_message("Получаю версию Android, версию приложения, ветку и коммит…", "info")
        self._update_controls()
        self._update_status()
        git_reader = self._git_reader

        def work():
            android = client.get_android_info(serial)
            app = client.get_app_info(serial, package)
            git = git_reader(project)
            if not git.available:
                raise ValueError(
                    git.error or "Не удалось определить ветку и коммит. Проверьте git-репозиторий."
                )
            display = client.get_display_info(serial)
            touch = client.get_touch_config(serial)
            recorder = Recorder(
                client,
                serial,
                display,
                touch,
                package=package,
                ui_mode="auto",
            )
            try:
                recorder.start()
            except Exception:
                recorder.close()
                raise
            return android, app, git, recorder

        self._run_bg(
            work,
            lambda result: self._on_recording_started(result, client, serial, package, project),
            self._on_recording_start_failed,
        )

    def _on_recording_started(self, result, client: AdbClient, serial: str, package: str, project: str) -> None:
        android, app, git, recorder = result
        if self._closed:
            self._run_bg(recorder.close, None, None)
            return
        old_recorder = self._recorder
        self._recorder = recorder
        self._session_android = android
        self._session_app = app
        self._session_git = git
        self._session_serial = serial
        self._session_package = package
        self._android_info = android
        self._app_info = app
        self._git_info = git
        self._recording = True
        self._busy = False
        self._busy_text = ""
        self._update_header_preview()
        self._reset_steps_view()
        self._close_report_preview()
        self._set_message("Запись начата. Выполняйте действия в эмуляторе.", "success")
        if old_recorder is not None and old_recorder is not recorder:
            self._run_bg(old_recorder.close, None, None)
        self._update_controls()
        self._update_status()

    def _on_recording_start_failed(self, exc: Exception) -> None:
        if self._closed:
            return
        self._busy = False
        self._busy_text = ""
        self._start_helper_monitor()
        self._set_message(f"Не удалось начать запись: {exc}", "error")
        self._update_controls()
        self._update_status()
        messagebox.showerror("Не удалось начать запись", str(exc), parent=self.root)

    def stop_recording(self) -> None:
        if not self._recording or self._recorder is None:
            return
        recorder = self._recorder
        self._recording = False
        try:
            recorder.stop()
        except Exception:
            pass
        self._start_helper_monitor()
        self._refresh_steps(recorder.snapshot_steps())
        self._set_message(
            "Запись остановлена. Нажмите «Экспортировать баг-репорт», чтобы сохранить шаги.", "info"
        )
        self._update_controls()
        self._update_status()

    def _sync_recorder_state(self) -> None:
        recorder = self._recorder
        if recorder is None:
            return
        if self._recording:
            error = recorder.error
            if error:
                self._recording = False
                try:
                    recorder.stop()
                except Exception:
                    pass
                self._start_helper_monitor()
                self._refresh_steps(recorder.snapshot_steps())
                self._set_message(f"Запись прервана: {error}", "error")
                self._update_controls()
                messagebox.showwarning(
                    "Запись остановлена",
                    f"{error}\n\nУже записанные шаги сохранены.",
                    parent=self.root,
                )
                return
        self._refresh_steps(recorder.snapshot_steps())

    def _reset_steps_view(self) -> None:
        for tree, label in (
            (self.user_steps_tree, self.user_empty_label),
            (self.raw_steps_tree, self.raw_empty_label),
        ):
            for iid in tree.get_children():
                tree.delete(iid)
            label.place(relx=0.5, rely=0.56, anchor="center")
        self._displayed_count = 0
        self._tree_signatures = {}
        self._tree_rendered_counts = {}

    def _refresh_steps(self, steps) -> None:
        steps_list = list(steps)
        self._render_steps_tree(
            "human",
            self.user_steps_tree,
            self.user_empty_label,
            steps_list,
            human=True,
        )
        self._render_steps_tree(
            "raw",
            self.raw_steps_tree,
            self.raw_empty_label,
            steps_list,
            human=False,
        )
        if len(steps_list) != self._displayed_count:
            self._displayed_count = len(steps_list)
            self._update_controls()
        else:
            self._update_step_action_buttons()

    def _render_steps_tree(
        self, key: str, tree, empty_label, steps_list, human: bool
    ) -> None:
        rows = []
        number = 0
        for source_index, step in enumerate(steps_list):
            if human and not is_user_step(step):
                continue
            number += 1
            text = humanize_step(step) if human else step.description
            text = " ".join(str(text).split())
            group = step_group_label(step)
            rows.append((source_index, number, step, text, group))
        signature = tuple(
            (source_index, number, text, group, format_time(step.timestamp))
            for source_index, number, step, text, group in rows
        )
        if signature == self._tree_signatures.get(key):
            return
        previous_count = self._tree_rendered_counts.get(key, 0)
        for iid in tree.get_children():
            tree.delete(iid)
        last_group = ""
        for source_index, number, step, text, group in rows:
            if group and group != last_group:
                tree.insert(
                    "",
                    "end",
                    iid=f"group-{key}-{source_index}",
                    values=("", "", group),
                    tags=("group",),
                )
                last_group = group
            elif not group:
                last_group = ""
            tree.insert(
                "",
                "end",
                iid=str(source_index),
                values=(number, format_time(step.timestamp), text),
            )
        if rows:
            empty_label.place_forget()
            if len(rows) > previous_count or previous_count == 0:
                tree.see(str(rows[-1][0]))
        else:
            empty_label.place(relx=0.5, rely=0.56, anchor="center")
        self._tree_signatures[key] = signature
        self._tree_rendered_counts[key] = len(rows)

    def set_steps_view(self, view: str) -> None:
        """Переключить область шагов: ``human`` (пользовательские) или ``raw``."""
        normalized = (view or "").strip().lower()
        if normalized in ("raw", "raw_steps", "сырые", "сырые шаги"):
            self.steps_notebook.select(self.raw_tab)
        else:
            self.steps_notebook.select(self.user_tab)

    def _current_steps_tree(self):
        try:
            selected = self.steps_notebook.select()
        except tk.TclError:
            return self.user_steps_tree
        if selected == str(self.raw_tab):
            return self.raw_steps_tree
        return self.user_steps_tree

    def add_step_dialog(self) -> None:
        if self._closed or self._busy or self._recorder is None:
            return
        value = self._open_step_text_dialog(
            title="Добавить шаг",
            heading="Ручной шаг",
            hint="Опишите действие, которое нужно добавить в баг-репорт.",
            submit_label="Добавить шаг",
            with_screenshot=True,
        )
        if not value:
            return
        description, with_screenshot = value  # type: ignore[misc]
        recorder = self._recorder
        if recorder is None:
            return
        try:
            step, error = recorder.add_manual_step(description, with_screenshot)
        except Exception as exc:
            self._set_message(f"Не удалось добавить шаг: {exc}", "error")
            return
        self._refresh_steps(recorder.snapshot_steps())
        if error:
            self._set_message("Шаг добавлен, но скриншот получить не удалось.", "warning")
            messagebox.showwarning(
                "Скриншот не получен",
                f"Шаг добавлен без скриншота.\n\n{error}",
                parent=self.root,
            )
        else:
            self._set_message("Шаг добавлен в баг-репорт.", "success")
        self._update_controls()
        self._update_status()

    def _open_step_text_dialog(
        self,
        *,
        title: str,
        heading: str,
        hint: str,
        submit_label: str,
        initial: str = "",
        with_screenshot: bool = False,
    ) -> tuple[str, bool] | None:
        dialog = tk.Toplevel(self.root)
        dialog.withdraw()
        dialog.title(title)
        dialog.configure(bg=CARD)
        dialog.transient(self.root)
        dialog.resizable(False, False)
        result: dict[str, object] = {"value": None}

        tk.Label(
            dialog,
            text=heading,
            bg=CARD,
            fg=TEXT,
            font=(FONT, 13, "bold"),
        ).pack(anchor="w", padx=20, pady=(16, 4))
        tk.Label(
            dialog,
            text=hint,
            bg=CARD,
            fg=MUTED,
            font=(FONT, 9),
        ).pack(anchor="w", padx=20, pady=(0, 10))

        text = tk.Text(
            dialog,
            width=52,
            height=5,
            wrap="word",
            font=(FONT, 10),
            bg="#FFFFFF",
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=PRIMARY,
            padx=8,
            pady=6,
        )
        text.pack(fill="x", padx=20)
        if initial:
            text.insert("1.0", initial)
        text.focus_set()

        screenshot_var: tk.BooleanVar | None = None
        if with_screenshot:
            screenshot_var = tk.BooleanVar(value=True)
            check = tk.Checkbutton(
                dialog,
                text="Прикрепить скриншот текущего экрана",
                variable=screenshot_var,
                bg=CARD,
                activebackground=CARD,
                fg=TEXT,
                selectcolor=CARD,
                font=(FONT, 9),
                anchor="w",
                highlightthickness=0,
            )
            check.pack(anchor="w", padx=16, pady=(10, 0))

        buttons = tk.Frame(dialog, bg=CARD)
        buttons.pack(fill="x", padx=20, pady=(14, 16))

        def submit() -> None:
            description = text.get("1.0", "end").strip()
            if not description:
                messagebox.showwarning("Пустой шаг", "Введите описание шага.", parent=dialog)
                return
            screenshot = bool(screenshot_var.get()) if screenshot_var is not None else False
            result["value"] = (description, screenshot)
            dialog.destroy()

        def cancel() -> None:
            result["value"] = None
            dialog.destroy()

        ttk.Button(buttons, text="Отмена", style="Secondary.TButton", command=cancel).pack(side="right")
        ttk.Button(buttons, text=submit_label, style="Success.TButton", command=submit).pack(
            side="right", padx=(0, 8)
        )
        dialog.protocol("WM_DELETE_WINDOW", cancel)
        dialog.bind("<Escape>", lambda event: cancel())
        dialog.bind("<Control-Return>", lambda event: submit())
        dialog.update_idletasks()
        parent_x = self.root.winfo_rootx()
        parent_y = self.root.winfo_rooty()
        parent_w = self.root.winfo_width()
        parent_h = self.root.winfo_height()
        dialog_w = dialog.winfo_reqwidth()
        dialog_h = dialog.winfo_reqheight()
        dialog.geometry(
            f"+{parent_x + max(0, (parent_w - dialog_w) // 2)}+{parent_y + max(0, (parent_h - dialog_h) // 2)}"
        )
        dialog.deiconify()
        dialog.grab_set()
        self.root.wait_window(dialog)
        return result["value"]  # type: ignore[return-value]

    def _selected_user_step_index(self) -> int | None:
        recorder = self._recorder
        tree = getattr(self, "user_steps_tree", None)
        if recorder is None or tree is None:
            return None
        selection = tree.selection()
        if not selection:
            return None
        try:
            index = int(selection[0])
        except (TypeError, ValueError):
            return None
        steps = recorder.snapshot_steps()
        if index < 0 or index >= len(steps) or not is_user_step(steps[index]):
            return None
        return index

    def _on_step_selection_changed(self, event=None) -> None:
        self._update_step_action_buttons()

    def _on_edit_step_key(self, event=None) -> str:
        self.edit_selected_step()
        return "break"

    def _on_delete_step_key(self, event=None) -> str:
        self.delete_selected_step()
        return "break"

    def _update_step_action_buttons(self) -> None:
        if not hasattr(self, "edit_step_button"):
            return
        enabled = (
            self._recorder is not None
            and not self._busy
            and self._selected_user_step_index() is not None
        )
        state = "normal" if enabled else "disabled"
        self.edit_step_button.configure(state=state)
        self.delete_step_button.configure(state=state)

    def edit_selected_step(self) -> None:
        if self._closed or self._busy:
            return
        recorder = self._recorder
        index = self._selected_user_step_index()
        if recorder is None or index is None:
            self._set_message("Выберите шаг в списке пользовательских шагов.", "warning")
            return
        steps = recorder.snapshot_steps()
        if index >= len(steps):
            return
        initial = humanize_step_base(steps[index])
        value = self._open_step_text_dialog(
            title="Редактировать шаг",
            heading="Редактирование шага",
            hint="Измените описание шага для пользовательской области и отчёта.",
            submit_label="Сохранить",
            initial=initial,
        )
        if not value:
            return
        description, _with_screenshot = value
        try:
            recorder.edit_step(index, description)
        except Exception as exc:
            self._set_message(f"Не удалось изменить шаг: {exc}", "error")
            return
        self._refresh_steps(recorder.snapshot_steps())
        self._set_message("Шаг изменён.", "success")
        self._update_controls()
        self._update_status()

    def delete_selected_step(self) -> None:
        if self._closed or self._busy:
            return
        recorder = self._recorder
        index = self._selected_user_step_index()
        if recorder is None or index is None:
            self._set_message("Выберите шаг в списке пользовательских шагов.", "warning")
            return
        steps = recorder.snapshot_steps()
        if index >= len(steps):
            return
        step_text = " ".join(humanize_step(steps[index]).split())
        if not messagebox.askyesno(
            "Удалить шаг",
            f"Удалить выбранный шаг?\n\n{step_text}",
            parent=self.root,
        ):
            return
        try:
            recorder.delete_step(index)
        except Exception as exc:
            self._set_message(f"Не удалось удалить шаг: {exc}", "error")
            return
        self._refresh_steps(recorder.snapshot_steps())
        self._set_message("Шаг удалён.", "success")
        self._update_controls()
        self._update_status()

    def _screenshot_target_index(self, recorder) -> int | None:
        steps = recorder.snapshot_steps()
        tree = self._current_steps_tree()
        selection = tree.selection()
        if selection:
            try:
                index = int(selection[0])
            except (TypeError, ValueError):
                index = -1
            if 0 <= index < len(steps):
                return index
        human = tree is self.user_steps_tree
        for index in range(len(steps) - 1, -1, -1):
            if not human or is_user_step(steps[index]):
                return index
        return None

    def take_screenshot(self) -> None:
        if self._closed or self._busy:
            return
        recorder = self._recorder
        if recorder is None:
            self._set_message(
                "Сначала начните запись — скриншот прикрепляется к шагу.",
                "warning",
            )
            return
        index = self._screenshot_target_index(recorder)
        if index is None:
            self._set_message(
                "Пока нет подходящего шага для скриншота. Выполните действие или добавьте шаг.",
                "warning",
            )
            return

        def work():
            return recorder.attach_screenshot(index)

        def done(result) -> None:
            self._refresh_steps(recorder.snapshot_steps())
            _, error = result
            if error:
                self._set_message(f"Не удалось сделать скриншот: {error}", "error")
                messagebox.showwarning(
                    "Скриншот не получен",
                    f"Не удалось сделать скриншот экрана.\n\n{error}",
                    parent=self.root,
                )
            else:
                self._set_message("Скриншот прикреплён к шагу.", "success")
            self._update_controls()
            self._update_status()

        self._run_bg(
            work,
            done,
            lambda error: self._set_message(
                f"Не удалось сделать скриншот: {error}", "error"
            ),
        )

    # ------------------------------------------------------------------ экспорт
    def _ensure_report_title(self) -> bool:
        if self.title_var.get().strip():
            return True
        self._set_message(
            "Заполните поле «Заголовок»: без него баг-репорт сформировать нельзя.",
            "warning",
        )
        try:
            self.title_entry.focus_set()
        except tk.TclError:
            pass
        return False

    def export_report(self) -> None:
        if self._closed or self._busy:
            return
        if not self._ensure_report_title():
            return
        recorder = self._recorder
        if recorder is None:
            self._set_message(
                "Сначала начните запись и выполните действия в эмуляторе или добавьте шаг вручную.",
                "warning",
            )
            return
        if recorder.step_count() == 0:
            self._set_message(
                "Пока нет шагов для экспорта. Выполните действия в эмуляторе или добавьте шаг вручную.",
                "warning",
            )
            return

        current_parent = self.config.export_dir
        candidate = Path(current_parent) if current_parent else default_export_parent()
        while not candidate.exists() and candidate != candidate.parent:
            candidate = candidate.parent
        if not candidate.is_dir():
            candidate = Path.home()
        try:
            parent = filedialog.askdirectory(
                parent=self.root,
                title="Куда сохранить баг-репорт",
                initialdir=str(candidate),
                mustexist=True,
            )
        except tk.TclError:
            return
        if not parent:
            self._set_message("Экспорт отменён.", "info")
            return

        if self._recording:
            self.stop_recording()
        self._close_report_preview()
        context = self._collect_report_context()
        client = self.client
        git_reader = self._git_reader
        out_parent = Path(parent)

        self._busy = True
        self._busy_text = "… Формирование баг-репорта"
        self._set_message("Формирую баг-репорт: шапка, шаги, скриншоты…", "info")
        self._update_controls()
        self._update_status()

        def work():
            meta, steps = self._compose_report_data(
                recorder, context, client, git_reader
            )
            out_dir = create_export_directory(
                out_parent, meta.package_name or context["fields"]["package"]
            )
            result = export_report(
                out_dir,
                meta,
                steps,
                logcat_path=recorder.logcat_path,
            )
            return meta, steps, result

        self._run_bg(work, lambda result: self._on_export_done(result, out_parent), self._on_export_failed)

    @staticmethod
    def _resolve_export_metadata(fields, session, client, git_reader):
        session_android, session_app, session_git, session_serial = session
        serial = fields["serial"] or session_serial
        package = fields["package"] or (session_app.package if session_app else "")

        android = session_android or AndroidInfo()
        app = session_app
        if client is not None and serial:
            try:
                fresh_android = client.get_android_info(serial)
                if fresh_android.version or fresh_android.api_level:
                    android = fresh_android
            except Exception:
                pass
            if package:
                if app is None or app.package != package:
                    app = AppInfo(package=package)
                try:
                    app = client.get_app_info(serial, package)
                except Exception:
                    if app is None or app.package != package:
                        app = AppInfo(package=package)
        if android is None:
            android = AndroidInfo()
        if app is None:
            app = AppInfo(package=package)
        elif package and app.package != package:
            app = AppInfo(package=package)

        git = session_git
        project = fields["project"]
        if project:
            fresh_git = git_reader(project)
            if fresh_git.available:
                git = fresh_git
        if git is None:
            git = GitInfo(repo_path=project)
        return android, app, git

    def _collect_report_context(self) -> dict:
        """Снимок полей формы, из которого собирается баг-репорт."""
        return {
            "title": self.title_var.get().strip(),
            "description": self.description_text.get("1.0", "end").strip(),
            "expected_result": self.expected_text.get("1.0", "end").strip(),
            "actual_result": self.actual_text.get("1.0", "end").strip(),
            "server_fields": {
                "platform_version": self.platform_version_var.get().strip(),
                "configuration": self.configuration_var.get().strip(),
                "ib_type": self.ib_type_var.get().strip(),
                "login_password": self.login_password_var.get().strip(),
                "dt_path": self.dt_path_var.get().strip(),
            },
            "fields": {
                "serial": self._selected_serial,
                "package": self.package_var.get().strip(),
                "project": self.project_var.get().strip(),
            },
            "session": (
                self._session_android,
                self._session_app,
                self._session_git,
                self._session_serial,
            ),
        }

    @staticmethod
    def _compose_report_data(recorder, context: dict, client, git_reader):
        recorder.wait_for_screenshots()
        steps = recorder.snapshot_steps()
        fields = context["fields"]
        session = context["session"]
        android, app, git = AndroidTestHelperApp._resolve_export_metadata(
            fields, session, client, git_reader
        )
        meta = compose_report_meta(
            android,
            app,
            git,
            fields["serial"] or session[3],
            context["title"],
            context["description"],
            expected_result=context["expected_result"],
            actual_result=context["actual_result"],
            **context["server_fields"],
        )
        return meta, steps

    def preview_report(self) -> None:
        """Сформировать предпросмотр отчёта из текущих шагов до экспорта."""
        if self._closed or self._busy:
            return
        if not self._ensure_report_title():
            return
        recorder = self._recorder
        if recorder is None:
            self._set_message(
                "Сначала начните запись и выполните действия в эмуляторе или добавьте шаг вручную.",
                "warning",
            )
            return
        if recorder.step_count() == 0:
            self._set_message(
                "Пока нет шагов для просмотра. Выполните действия в эмуляторе или добавьте шаг вручную.",
                "warning",
            )
            return

        context = self._collect_report_context()
        client = self.client
        git_reader = self._git_reader
        self._busy = True
        self._busy_text = "… Подготовка просмотра баг-репорта"
        self._set_message(
            "Формирую предпросмотр баг-репорта: шапка, шаги, скриншоты…",
            "info",
        )
        self._update_controls()
        self._update_status()

        def work():
            return self._compose_report_data(recorder, context, client, git_reader)

        self._run_bg(work, self._on_preview_ready, self._on_preview_failed)

    def _on_export_done(self, payload, parent: Path) -> None:
        if self._closed:
            return
        meta, steps, result = payload
        self._busy = False
        self._busy_text = ""
        self._last_export = result.directory
        self.config.export_dir = str(parent)
        self._save_config()
        self._set_message(
            f"Баг-репорт сохранён: {result.directory} (HTML, Markdown, TXT; "
            f"скриншотов: {result.screenshot_count})",
            "success",
        )
        self._update_controls()
        self._update_status()
        self._open_report_preview(meta, steps, result=result)

    def _on_export_failed(self, exc: Exception) -> None:
        if self._closed:
            return
        self._busy = False
        self._busy_text = ""
        self._set_message(f"Не удалось сформировать баг-репорт: {exc}", "error")
        self._update_controls()
        self._update_status()
        messagebox.showerror("Ошибка экспорта", str(exc), parent=self.root)

    def _on_preview_ready(self, payload) -> None:
        if self._closed:
            return
        meta, steps = payload
        self._busy = False
        self._busy_text = ""
        self._set_message("Форма просмотра баг-репорта открыта.", "success")
        self._update_controls()
        self._update_status()
        self._open_report_preview(meta, steps)

    def _on_preview_failed(self, exc: Exception) -> None:
        if self._closed:
            return
        self._busy = False
        self._busy_text = ""
        self._set_message(f"Не удалось сформировать предпросмотр: {exc}", "error")
        self._update_controls()
        self._update_status()
        messagebox.showerror("Ошибка просмотра", str(exc), parent=self.root)

    def _open_report_preview(self, meta, steps, result=None) -> None:
        """Открыть отдельную форму с текстом отчёта и скриншотами."""
        self._close_report_preview()
        screenshots = (
            result.screenshots
            if result is not None
            else collect_report_screenshots(steps)
        )
        self._preview_dialog = ReportPreviewDialog(
            self.root,
            meta,
            steps,
            screenshots=screenshots,
            html_path=result.html if result is not None else None,
            export_dir=result.directory if result is not None else None,
            on_close=self._on_report_preview_closed,
        )
        try:
            self._preview_dialog.window.lift()
            self._preview_dialog.window.focus_set()
        except tk.TclError:
            pass

    def _on_report_preview_closed(self) -> None:
        self._preview_dialog = None

    def _close_report_preview(self) -> None:
        dialog = self._preview_dialog
        self._preview_dialog = None
        if dialog is not None:
            dialog.close()

    def open_export_folder(self) -> None:
        if self._last_export is None or not self._last_export.exists():
            self._set_message("Папка отчёта ещё не создана.", "warning")
            return
        try:
            open_path(self._last_export)
        except Exception as exc:
            self._set_message(f"Не удалось открыть папку: {exc}", "error")

    def _open_report(self, path: Path) -> None:
        try:
            webbrowser.open(path.resolve().as_uri())
        except Exception as exc:
            self._set_message(f"Не удалось открыть отчёт: {exc}", "warning")

    def _on_step_double_click(self, event=None) -> None:
        tree = getattr(event, "widget", None)
        if not isinstance(tree, ttk.Treeview):
            tree = self._current_steps_tree()
        selection = tree.selection()
        if not selection or self._recorder is None:
            return
        try:
            index = int(selection[0])
        except ValueError:
            return
        steps = self._recorder.snapshot_steps()
        if index >= len(steps):
            return
        path = steps[index].screenshot_path
        if not path or not Path(path).is_file():
            self._set_message("Скриншот для этого шага ещё не готов или не получен.", "warning")
            return
        try:
            open_path(path)
        except Exception as exc:
            self._set_message(f"Не удалось открыть скриншот: {exc}", "error")

    # ------------------------------------------------------------------ AccessibilityHelper
    def install_helper(self) -> None:
        """Установить APK-помощник и включить его AccessibilityService."""
        if self._closed or self._busy or self._recording:
            return
        device = self._device_by_label.get(self.device_var.get())
        if device is not None and not device.is_online:
            self._set_message(
                f"Устройство {device.serial} недоступно. Запустите эмулятор и обновите список.",
                "error",
            )
            return
        client = self.client
        serial = self._selected_serial
        if client is None or not serial:
            self._set_message(
                "Сначала выберите устройство, затем установите помощника.",
                "error",
            )
            return
        installer = getattr(client, "install_apk", None)
        enabler = getattr(client, "enable_helper_service", None)
        if not callable(installer) or not callable(enabler):
            self._set_message("Текущий клиент adb не поддерживает установку помощника.", "error")
            return
        apk = find_helper_apk()
        if apk is None:
            self._set_message(
                "APK помощника не найден. Положите AthAccessibilityHelper-*.apk "
                "в android_helper\\prebuilt.",
                "error",
            )
            return

        self._busy = True
        self._busy_text = "… Установка помощника"
        self._stop_helper_monitor()
        self._set_message(f"Устанавливаю помощника из {apk.name}…", "info")
        self._update_controls()
        self._update_status()

        def work():
            installer(serial, str(apk))
            enabler(serial)

        self._run_bg(
            work,
            lambda _result, name=apk.name: self._on_helper_installed(name),
            self._on_helper_install_failed,
        )

    def _on_helper_installed(self, apk_name: str) -> None:
        if self._closed:
            return
        self._busy = False
        self._busy_text = ""
        self._start_helper_monitor()
        self._set_message(
            f"Помощник {apk_name} установлен и включён. "
            "Подключение отображается в индикаторе.",
            "success",
        )
        self._update_controls()
        self._update_status()

    def _on_helper_install_failed(self, exc: Exception) -> None:
        if self._closed:
            return
        self._busy = False
        self._busy_text = ""
        self._start_helper_monitor()
        self._set_message(f"Не удалось установить помощника: {exc}", "error")
        self._update_controls()
        self._update_status()
        messagebox.showerror(
            "Не удалось установить помощника",
            str(exc),
            parent=self.root,
        )

    def _start_helper_monitor(self) -> None:
        """Подключиться к APK-помощнику в фоне, пока запись не идёт."""
        self._stop_helper_monitor()
        self._update_helper_indicator()
        if self._closed or self._recording or self._busy:
            return
        client = self.client
        serial = self._selected_serial
        factory = getattr(client, "create_helper_client", None) if client is not None else None
        if not serial or not callable(factory):
            return
        try:
            helper = factory(serial)
        except Exception:
            helper = None
        if helper is None:
            return
        self._helper_monitor = helper
        self._helper_monitor_connected = False
        self._helper_monitor_seq += 1
        seq = self._helper_monitor_seq

        def on_state(connected: bool) -> None:
            self._call_in_ui(
                lambda: self._on_helper_monitor_state(seq, helper, bool(connected))
            )

        try:
            helper.start(lambda event: None, on_state)
        except Exception:
            self._helper_monitor = None
            self._helper_monitor_seq += 1
        self._update_helper_indicator()

    def _stop_helper_monitor(self) -> None:
        helper = self._helper_monitor
        self._helper_monitor = None
        self._helper_monitor_connected = False
        self._helper_monitor_seq += 1
        if helper is not None:
            try:
                helper.stop()
            except Exception:
                pass

    def _on_helper_monitor_state(self, seq: int, helper, connected: bool) -> None:
        if (
            self._closed
            or seq != self._helper_monitor_seq
            or helper is not self._helper_monitor
        ):
            return
        self._helper_monitor_connected = connected
        self._update_helper_indicator()

    def _update_helper_indicator(self) -> None:
        label = getattr(self, "helper_status_label", None)
        if label is None:
            return
        if self._recording and self._recorder is not None:
            recorder = self._recorder
            if getattr(recorder, "helper_connected", False):
                text, color = "● Подключён", SUCCESS
            elif not getattr(recorder, "helper_supported", True):
                text, color = "— Недоступен", MUTED
            elif not getattr(recorder, "helper_available", True):
                text, color = "○ Служба выключена", WARN
            else:
                text, color = "○ Не подключён", MUTED
        elif self._helper_monitor is not None:
            if self._helper_monitor_connected:
                text, color = "● Подключён", SUCCESS
            else:
                text, color = "○ Не подключён", MUTED
        else:
            text, color = "— Недоступен", MUTED
        try:
            label.configure(text=text, fg=color)
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ обновление приложения
    def _on_update_clicked(self) -> None:
        if self._closed or self._busy:
            return
        if self._recording:
            messagebox.showwarning(
                "Идёт запись",
                "Остановите запись и повторите обновление. "
                "Текущая запись при этом не будет потеряна.",
                parent=self.root,
            )
            return
        if not messagebox.askyesno(
            "Обновление приложения",
            "Проверить обновления Android Test Helper?\n\n"
            "Обновляется сама программа, а не тестируемое приложение из поля "
            "«Проект (git)». Git-копия обновляется из своей ветки, установленная "
            "версия — из подписанного релиза GitHub с проверкой SHA-256 и RSA-PSS.\n\n"
            "Если обновление будет найдено, приложение предложит его установить "
            "и перезапустится. Несохранённые шаги и поля баг-репорта при этом "
            "будут потеряны.",
            parent=self.root,
        ):
            return
        self._busy = True
        self._busy_text = "… Проверка обновлений"
        self._update_controls()
        self._update_status()
        self._run_bg(self._update_runner, self._on_update_done, self._on_update_failed)

    def _finish_update(self) -> None:
        self._busy = False
        self._busy_text = ""
        self._update_controls()
        self._update_status()

    def _on_update_done(self, result: UpdateResult) -> None:
        if self._closed:
            return
        self._finish_update()
        if result.updated:
            if result.new_version and result.old_version != result.new_version:
                change = (
                    f"версия {result.old_version or '—'} → {result.new_version}"
                )
            else:
                change = (
                    f"коммит {result.old_short or '—'} → "
                    f"{result.new_short or '—'}"
                )
            self._set_message(
                f"Обновление установлено: {change}. Перезапуск приложения…",
                "success",
            )
            self._restart_after_update(result)
            return
        if result.available:
            self._offer_installed_update(result)
            return
        version = result.new_version or result.new_short or "—"
        self._set_message(
            f"Обновлений нет: установлена последняя версия ({version}).",
            "success",
        )
        details = [f"Установлена последняя версия ({version})."]
        if result.mode == "git" and result.branch:
            details.append(
                f"Ветка: {result.branch}, отслеживается {result.upstream}."
            )
        elif result.mode == "github" and result.upstream:
            details.append(f"Последний тег: {result.upstream}.")
        messagebox.showinfo(
            "Обновление приложения",
            "\n".join(details),
            parent=self.root,
        )

    def _offer_installed_update(self, result: UpdateResult) -> None:
        if self._recording:
            self._set_message(
                "Доступно обновление, но идёт запись. Остановите запись и повторите.",
                "warning",
            )
            messagebox.showwarning(
                "Идёт запись",
                "Остановите запись, чтобы установить обновление.",
                parent=self.root,
            )
            return
        version = result.new_version or "—"
        notes = (result.release_notes or "").strip()
        if len(notes) > 1500:
            notes = notes[:1500].rstrip() + "…"
        details = [
            f"Доступно обновление {version} "
            f"(установлена версия {result.old_version or __version__})."
        ]
        if notes:
            details.append(notes)
        details.append(
            "Установить обновление сейчас? Приложение закроется, установщик "
            "заменит файлы и снова запустит Android Test Helper."
        )
        if not messagebox.askyesno(
            "Доступно обновление",
            "\n\n".join(details),
            parent=self.root,
        ):
            self._set_message(
                f"Доступно обновление {version}. Установка отложена.",
                "warning",
            )
            return
        try:
            self._save_config()
            self._apply_update_runner(result.repo_path)
        except Exception as exc:
            message = str(exc) or exc.__class__.__name__
            self._set_message(f"Не удалось запустить обновление: {message}", "error")
            messagebox.showerror(
                "Не удалось запустить обновление",
                message,
                parent=self.root,
            )
            return
        self._set_message(
            f"Запуск установки обновления {version}…",
            "success",
        )
        self.root.after(100, self._on_close)

    def _on_update_failed(self, error: Exception) -> None:
        if self._closed:
            return
        self._finish_update()
        message = str(error) or error.__class__.__name__
        self._set_message(f"Не удалось обновить приложение: {message}", "error")
        messagebox.showerror(
            "Не удалось обновить приложение",
            message,
            parent=self.root,
        )

    def _restart_after_update(self, result: UpdateResult) -> None:
        self._save_config()
        try:
            self._restart_runner(result.repo_path)
        except Exception as exc:
            message = str(exc) or exc.__class__.__name__
            self._set_message(f"Не удалось перезапустить приложение: {message}", "error")
            messagebox.showerror(
                "Не удалось перезапустить приложение",
                message,
                parent=self.root,
            )
            return
        self._on_close()

    # ------------------------------------------------------------------ статус и управление
    def _set_message(self, text: str, kind: str = "info") -> None:
        colors = {"info": MUTED, "success": SUCCESS, "warning": WARN, "error": DANGER}
        self.message_label.configure(text=text, fg=colors.get(kind, MUTED))

    def _update_controls(self) -> None:
        if not hasattr(self, "start_button"):
            return
        settings_enabled = self._settings_editable()
        for widget in self._settings_widgets:
            if widget is self.device_combo:
                widget.configure(state="readonly" if settings_enabled else "disabled")
            else:
                widget.configure(state="normal" if settings_enabled else "disabled")
        self.start_button.configure(state="normal" if settings_enabled else "disabled")
        self.stop_button.configure(
            state="normal" if (self._recording and not self._busy) else "disabled"
        )
        self.add_step_button.configure(
            state="normal" if (self._recorder is not None and not self._busy) else "disabled"
        )
        self.screenshot_button.configure(
            state="normal" if (self._recorder is not None and not self._busy) else "disabled"
        )
        self.export_button.configure(
            state="normal" if (self._recorder is not None and not self._busy) else "disabled"
        )
        self.preview_button.configure(
            state=(
                "normal"
                if (self._recorder is not None and not self._busy)
                else "disabled"
            )
        )
        self.open_folder_button.configure(
            state=(
                "normal"
                if (self._last_export is not None and self._last_export.exists() and not self._busy)
                else "disabled"
            )
        )
        device = self._device_by_label.get(self.device_var.get())
        can_install_helper = (
            settings_enabled
            and device is not None
            and device.is_online
            and self.client is not None
            and bool(self._selected_serial)
            and callable(getattr(self.client, "install_apk", None))
            and callable(getattr(self.client, "enable_helper_service", None))
        )
        self.helper_install_button.configure(
            state="normal" if can_install_helper else "disabled"
        )
        self.update_button.configure(
            state="normal" if (not self._closed and not self._busy) else "disabled"
        )
        self._update_step_action_buttons()

    def _update_status(self) -> None:
        if not hasattr(self, "status_label"):
            return
        if self._busy:
            text = self._busy_text or "… Выполняется операция"
            color = PRIMARY
        elif self._recording and self._recorder is not None:
            count = self._displayed_count
            text = (
                f"● Запись • {count} {steps_word(count)} • "
                f"{format_elapsed(self._recorder.elapsed_seconds())}"
            )
            color = DANGER
        elif self._recorder is not None:
            count = self._displayed_count
            text = f"■ Запись остановлена • {count} {steps_word(count)}"
            color = TEXT
        else:
            text = "○ Ожидание записи"
            color = MUTED
        self.status_label.configure(text=text, fg=color)
        self._update_helper_indicator()

    def _on_panel_configure(self, event=None) -> None:
        if event is not None:
            self.message_label.configure(wraplength=max(240, event.width - 40))

    # ------------------------------------------------------------------ прокрутка левой колонки
    def _on_left_inner_configure(self, event=None) -> None:
        try:
            self.left_canvas.configure(scrollregion=self.left_canvas.bbox("all"))
        except tk.TclError:
            return
        self._update_left_scrollbar()

    def _on_left_canvas_configure(self, event=None) -> None:
        if event is not None:
            try:
                self.left_canvas.itemconfigure(self._left_window, width=event.width)
            except tk.TclError:
                return
        self._update_left_scrollbar()

    def _on_left_yscroll(self, first: str, last: str) -> None:
        self.left_scrollbar.set(first, last)

    def _update_left_scrollbar(self) -> None:
        try:
            content_height = self._left_inner.winfo_reqheight()
            visible_height = self.left_canvas.winfo_height()
        except tk.TclError:
            return
        needed = content_height > visible_height + 1
        if needed and not self._left_has_scrollbar:
            self.left_scrollbar.grid()
            self._left_has_scrollbar = True
        elif not needed and self._left_has_scrollbar:
            self.left_scrollbar.grid_remove()
            self._left_has_scrollbar = False
            self.left_canvas.yview_moveto(0)
        elif not needed:
            self.left_canvas.yview_moveto(0)

    def _on_left_mousewheel(self, event) -> str | None:
        if not self._left_has_scrollbar:
            return None
        try:
            x = self.left_canvas.winfo_rootx()
            y = self.left_canvas.winfo_rooty()
            width = self.left_canvas.winfo_width()
            height = self.left_canvas.winfo_height()
        except tk.TclError:
            return None
        if not (x <= event.x_root <= x + width and y <= event.y_root <= y + height):
            return None
        if getattr(event, "num", None) == 4:
            delta = -1
        elif getattr(event, "num", None) == 5:
            delta = 1
        else:
            raw_delta = getattr(event, "delta", 0)
            if raw_delta == 0:
                return None
            delta = -max(1, abs(raw_delta) // 120) if raw_delta > 0 else max(1, abs(raw_delta) // 120)
        self.left_canvas.yview_scroll(delta, "units")
        return "break"

    # ------------------------------------------------------------------ фоновые задачи и цикл событий
    def _call_in_ui(self, callback) -> None:
        if not self._closed:
            self._ui_queue.put(callback)

    def _run_bg(self, work, on_success=None, on_error=None) -> None:
        def target() -> None:
            try:
                result = work()
            except Exception as exc:
                if on_error is not None:
                    self._call_in_ui(lambda error=exc: on_error(error))
            else:
                if on_success is not None:
                    self._call_in_ui(lambda value=result: on_success(value))

        threading.Thread(target=target, daemon=True, name="ath-worker").start()

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                callback = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception as exc:
                traceback.print_exc()
                self._set_message(f"Внутренняя ошибка: {exc}", "error")

    def _schedule_poll(self) -> None:
        if self._closed:
            return
        try:
            self._poll_after_id = self.root.after(self.POLL_MS, self._poll)
        except tk.TclError:
            pass

    def _poll(self) -> None:
        if self._closed:
            return
        self._drain_ui_queue()
        if self._closed:
            return
        self._sync_recorder_state()
        if self._closed:
            return
        self._update_status()
        self._schedule_poll()

    # ------------------------------------------------------------------ закрытие и ошибки
    def _report_callback_exception(self, exc_type, exc_value, exc_tb) -> None:
        traceback.print_exception(exc_type, exc_value, exc_tb)
        try:
            messagebox.showerror(
                "Непредвиденная ошибка",
                f"{exc_type.__name__}: {exc_value}",
                parent=self.root,
            )
        except Exception:
            pass

    def _on_close(self) -> None:
        if self._closed:
            return
        if self._busy:
            messagebox.showinfo(
                "Подождите",
                "Идёт подготовка записи или формирование баг-репорта. Дождитесь завершения операции.",
                parent=self.root,
            )
            return
        self._save_config()
        self._closed = True
        for after_id in (self._poll_after_id, self._startup_after_id):
            if after_id:
                try:
                    self.root.after_cancel(after_id)
                except tk.TclError:
                    pass
        self._poll_after_id = None
        self._startup_after_id = None
        self._stop_helper_monitor()
        self._close_report_preview()
        if self._recorder is not None:
            try:
                self._recorder.close()
            except Exception:
                pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def main() -> None:
    root = tk.Tk()
    AndroidTestHelperApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
