"""Фоновая запись шагов из getevent со скриншотами после каждого действия.

Помимо координат касаний, запись определяет элементы интерфейса через
``uiautomator dump`` и фиксирует ввод текста (как с экранной, так и с
аппаратной клавиатуры).
"""

from __future__ import annotations

import queue
import shutil
import tempfile
import threading
import time
from collections import deque
from dataclasses import replace
from pathlib import Path

from .adb_client import AdbClient
from .event_parser import Gesture, GetEventParser, key_label_for_code
from .models import DisplayInfo, Step, TouchConfig, UiElement, now_local
from .screen_context import (
    ScreenContext,
    ScreenTracker,
    activity_short,
    describe_ui_change,
    describe_ui_changes,
    detect_form_change,
    fragment_short,
    merge_result_text,
    parse_key_event,
    parse_logcat_line,
    parse_touch_motion,
)
from .step_compaction import compact_scan_chain
from .ui_hierarchy import (
    UiSnapshot,
    describe_element,
    element_key,
    field_key as ui_field_key,
    input_description,
    looks_like_hint,
)
from .ui_events import (
    TYPE_ANNOUNCEMENT,
    TYPE_NOTIFICATION_STATE_CHANGED,
    TYPE_VIEW_CLICKED,
    TYPE_VIEW_FOCUSED,
    TYPE_VIEW_LONG_CLICKED,
    TYPE_VIEW_SCROLLED,
    TYPE_VIEW_TEXT_CHANGED,
    TYPE_WINDOW_CONTENT_CHANGED,
    TYPE_WINDOW_STATE_CHANGED,
    UiEvent,
    is_keyboard_package,
    parse_uiautomator_event_line,
)
from .utils import plural_ru

_ERROR_MARKERS = (
    "permission denied",
    "operation not permitted",
    "inaccessible",
    "no such file",
    "not found",
    "getevent:",
)

# Пакеты/классы клавиатур: тапы по ним не являются шагами сценария,
# вместо них фиксируется ввод текста в активное поле.
_KEYBOARD_PACKAGE_MARKERS = (
    "inputmethod",
    "keyboard",
    "gboard",
    "honeyboard",
    "swiftkey",
)

# Типы шагов, которым можно приписать результат (открылся диалог/сообщение).
_RESULT_ACTIONS = ("tap", "long_press", "key", "input", "swipe", "multi", "scan")

# Признаки текста сообщения/ошибки в событиях содержимого.
_MESSAGE_MARKERS = (
    "ошибк",
    "неверн",
    "не удалось",
    "нельзя",
    "недопустим",
    "обязательн",
    "заполните",
    "введите",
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
    "успешно",
    "сохранен",
    "отправлен",
    "error",
    "failed",
    "invalid",
    "required",
    "incorrect",
    "denied",
    "success",
    "something went wrong",
    "try again",
    "not found",
    "unsupported",
    "too short",
    "too long",
)

# Классы окон, которые считаем диалогом/модальным окном, а не экраном.
_DIALOG_CLASS_MARKERS = ("dialog", "popup", "sheet", "menu")

# Пакетная запись logcat: сбрасываем буфер на диск по порогу строк или времени.
_LOGCAT_FLUSH_LINES = 50
_LOGCAT_FLUSH_INTERVAL = 0.5

# Счётчики диагностики: помогают понять, где отбрасываются события и результаты.
_DIAGNOSTIC_LABELS: dict[str, str] = {
    "ui_diff_deferred": "UI-различия, отложенные до анализа шага",
    "helper_clicks_suppressed_drag": "Клики помощника, подавленные перетаскиванием",
    "helper_clicks_without_touch": "Клики помощника без реального касания",
    "clicks_cancelled_by_scroll": "Клики, отменённые прокруткой",
    "click_touch_geometry_mismatch": "Несовпадения клика и касания по геометрии",
    "pending_results_expired": "Просроченные отложенные результаты",
    "results_without_post_snapshot": (
        "Результаты без пост-снимка до следующего действия"
    ),
    "duplicate_key_steps": "Повторные клавиши без изменения экрана",
    "scroll_without_touch": "Прокрутки без реального касания",
    "scan_chains_compacted": "Свёрнутые сценарии сканирования ШК",
}


class Recorder:
    """Записывает шаги и складывает скриншоты во временную папку сессии."""

    _SENTINEL = object()

    def __init__(
        self,
        client: AdbClient,
        serial: str,
        display: DisplayInfo,
        touch: TouchConfig | None,
        screenshot_delay: float = 0.45,
        temp_root: str | Path | None = None,
        package: str = "",
        ui_enabled: bool = True,
        ui_poll_interval: float = 0.0,
        ui_mode: str = "auto",
    ) -> None:
        self._client = client
        self._serial = serial
        self._display = display
        self._touch = touch
        self._screenshot_delay = max(0.0, screenshot_delay)
        self._package = (package or "").strip()
        raw_mode = str(ui_mode or "").strip().lower()
        if raw_mode in ("events", "ui_events", "uiautomator_events"):
            self._ui_mode = "events"
        else:
            # "auto" и всё остальное — частый опрос дерева интерфейса.
            self._ui_mode = "dump"
        self._events_active = False
        self._ui_requested = bool(ui_enabled)
        # В режиме событий uiautomator dump не запускаем: на устройстве может
        # быть только одно подключение UiAutomation. Автоматический режим
        # работает частым опросом дерева и записывает только отличия.
        self._ui_enabled = self._ui_requested and self._ui_mode == "dump"
        self._ui_poll_interval = max(0.0, float(ui_poll_interval))
        self._session_dir = Path(tempfile.mkdtemp(prefix="ath_", dir=str(temp_root) if temp_root else None))
        self._steps: list[Step] = []
        self._step_lock = threading.RLock()
        self._queue: queue.Queue = queue.Queue()
        self._worker: threading.Thread | None = None
        self._reader: threading.Thread | None = None
        self._proc = None
        self._parser = GetEventParser(display, touch)
        self._stop_event = threading.Event()
        self._ui_stop = threading.Event()
        self._closing_event = threading.Event()
        self._recording = False
        self._closed = False
        self._closing = False
        self._error: str | None = None
        self._diagnostic = ""
        self._diagnostics_lock = threading.Lock()
        self._diagnostics: dict[str, int] = {
            name: 0 for name in _DIAGNOSTIC_LABELS
        }
        self._counter = 0
        self._started_monotonic: float | None = None
        self._last_screenshot_error: str | None = None

        # --- работа с интерфейсом и вводом текста ---
        self._ui_dump = self._find_ui_dumper(client)
        self._activity_fetcher = self._find_activity_fetcher(client)
        self._activity_poll_interval = 3.0
        self._last_activity_poll = 0.0
        self._tracker = ScreenTracker(self._package)
        self._step_pre: dict[int, tuple[UiSnapshot | None, ScreenContext, float]] = {}
        self._ui_lock = threading.Lock()
        self._snapshot_lock = threading.Lock()
        self._ui_snapshot: UiSnapshot | None = None
        self._ui_snapshot_time = 0.0
        self._snapshot_history: deque[tuple[float, UiSnapshot, ScreenContext]] = deque(maxlen=60)
        self._action_events: list[tuple[int, float]] = []
        self._ui_thread: threading.Thread | None = None
        self._ui_failures = 0
        self._last_input_check = 0.0
        self._known_texts: dict[tuple, str] = {}
        self._inputs_initialized = False
        self._pending_shot_ids: set[int] = set()

        # --- поток accessibility-событий uiautomator events ---
        self._events_starter = self._find_events_starter(client)
        self._helper_factory = self._find_helper_factory(client)
        self._helper_client = None
        self._helper_active = False
        self._helper_available = False
        self._helper_seen = False
        if self._helper_factory is not None:
            try:
                self._helper_client = self._helper_factory(self._serial)
            except Exception:
                self._helper_client = None
        self._events_proc = None
        self._events_thread: threading.Thread | None = None
        self._events_stop = threading.Event()
        self._pending_touch_steps: deque[
            tuple[Step, float, tuple[int, int] | None]
        ] = deque(maxlen=50)
        self._pending_click_events: deque[
            tuple[
                str,
                UiElement,
                float,
                float,
                bool,
                UiSnapshot | None,
                ScreenContext,
                str,
                int,
            ]
        ] = deque(maxlen=50)
        self._helper_click_steps: deque[tuple[Step, str, float]] = deque(maxlen=50)
        self._helper_scroll_steps: deque[tuple[Step, float]] = deque(maxlen=20)
        # Последний принятый клик: защита от дублей одного касания, когда
        # accessibility присылает клик несколько раз (например, для вложенных
        # элементов списка).
        self._last_click_signature: tuple[
            str, UiElement, float, int, int
        ] | None = None
        self._last_scroll_time = 0.0
        self._last_scroll_step: Step | None = None
        self._last_scroll_step_time = 0.0
        self._last_scroll_container = ""
        self._last_key_event_time = 0.0
        self._touch_lock = threading.Lock()
        self._touch_active = False
        self._touch_dragging = False
        self._touch_down: tuple[float, float] | None = None
        self._touch_drag_recent_until = 0.0
        self._touch_log_seen = False
        self._touch_down_event_time = 0
        self._touch_seq = 0
        self._recent_touches: deque[tuple[int, int, bool, float, float, float, float]] = (
            deque(maxlen=20)
        )
        self._recent_key_steps: deque[tuple[str, float, float]] = deque(maxlen=50)
        self._last_key_step: tuple[
            str, tuple | None, tuple[str, str, str], float
        ] | None = None
        self._last_swipe_gesture_time = 0.0
        self._scan_aliases: dict[int, Step] = {}
        self._events_field: UiElement | None = None
        self._events_field_key = ""
        self._events_field_seq = 0
        self._events_field_initial_text = ""
        self._ime_buffer = ""
        self._event_known_texts: dict[str, str] = {}
        self._events_mode_text = ""
        self._events_hint_text = ""
        self._pending_event_results: deque[tuple[float, str]] = deque(maxlen=20)
        self._context_lock = threading.Lock()
        self._context_seq = 0
        self._context_applied_seq = 0
        self._hybrid_lock = threading.RLock()

        # --- logcat с момента начала записи ---
        self._logcat_path = self._session_dir / "logcat.txt"
        self._logcat_starter = self._find_logcat_starter(client)
        self._logcat_proc = None
        self._logcat_thread: threading.Thread | None = None
        self._logcat_file = None
        self._logcat_started = False
        self._logcat_lock = threading.Lock()
        self._logcat_flusher: threading.Thread | None = None
        self._logcat_flush_stop = threading.Event()

    @staticmethod
    def _find_ui_dumper(client):
        for name in ("dump_ui_hierarchy", "get_ui_hierarchy", "dump_ui"):
            method = getattr(client, name, None)
            if callable(method):
                return method
        return None

    @staticmethod
    def _find_logcat_starter(client):
        for name in ("start_logcat", "start_logcat_stream"):
            method = getattr(client, name, None)
            if callable(method):
                return method
        return None

    @staticmethod
    def _find_events_starter(client):
        for name in ("start_uiautomator_events", "start_ui_events"):
            method = getattr(client, name, None)
            if callable(method):
                return method
        return None

    @staticmethod
    def _find_helper_factory(client):
        for name in ("create_helper_client",):
            method = getattr(client, name, None)
            if callable(method):
                return method
        return None

    @staticmethod
    def _find_activity_fetcher(client):
        for name in ("get_foreground_activity", "get_current_activity"):
            method = getattr(client, name, None)
            if callable(method):
                return method
        return None

    # ------------------------------------------------------------------ свойства
    @property
    def session_dir(self) -> Path:
        return self._session_dir

    @property
    def error(self) -> str | None:
        return self._error

    @property
    def is_recording(self) -> bool:
        return self._recording

    @property
    def started_monotonic(self) -> float | None:
        return self._started_monotonic

    @property
    def last_screenshot_error(self) -> str | None:
        return self._last_screenshot_error

    @property
    def helper_connected(self) -> bool:
        """Подключён ли сейчас APK-помощник."""
        return self._helper_active

    @property
    def helper_available(self) -> bool:
        """Была ли служба помощника включена на устройстве при старте записи."""
        return self._helper_available

    @property
    def helper_supported(self) -> bool:
        """Передал ли клиент adb фабрику помощника."""
        return self._helper_client is not None

    def _uses_events(self) -> bool:
        """Работает ли сейчас поток accessibility-событий."""
        return self._ui_mode == "events" and self._events_active

    def _semantic_events_active(self) -> bool:
        """Есть ли источник семантических событий (поток или APK-помощник)."""
        return self._uses_events() or self._helper_active

    def _set_helper_active(self, connected: bool) -> None:
        self._helper_active = bool(connected)
        if connected:
            self._helper_seen = True

    @property
    def logcat_path(self) -> Path | None:
        """Файл с logcat текущей сессии (если захват был доступен)."""
        if not self._logcat_started or not self._logcat_path.is_file():
            return None
        return self._logcat_path

    def elapsed_seconds(self) -> float:
        if self._started_monotonic is None:
            return 0.0
        return max(0.0, time.monotonic() - self._started_monotonic)

    def step_count(self) -> int:
        with self._step_lock:
            return len(self._steps)

    def snapshot_steps(self) -> list[Step]:
        with self._step_lock:
            return [replace(step) for step in self._steps]

    @property
    def diagnostics(self) -> dict[str, int]:
        """Копия счётчиков диагностики текущей сессии."""
        with self._diagnostics_lock:
            return dict(self._diagnostics)

    def diagnostics_text(self) -> str:
        """Текстовая сводка счётчиков для лога или отчёта об ошибке."""
        counts = self.diagnostics
        lines = ["Диагностика Recorder:"]
        for name, label in _DIAGNOSTIC_LABELS.items():
            lines.append(f"- {label}: {counts.get(name, 0)}")
        for name, value in counts.items():
            if name not in _DIAGNOSTIC_LABELS:
                lines.append(f"- {name}: {value}")
        return "\n".join(lines)

    def _count(self, name: str, amount: int = 1) -> None:
        if amount <= 0:
            return
        with self._diagnostics_lock:
            self._diagnostics[name] = self._diagnostics.get(name, 0) + amount

    def _reset_diagnostics(self) -> None:
        with self._diagnostics_lock:
            self._diagnostics = {name: 0 for name in _DIAGNOSTIC_LABELS}

    # ------------------------------------------------------------------ запуск и остановка
    def start(self) -> None:
        if self._closed:
            raise RuntimeError("Сессия записи уже закрыта.")
        if self._recording:
            return
        self._stop_event.clear()
        self._error = None
        self._diagnostic = ""
        self._reset_diagnostics()
        self._parser = GetEventParser(self._display, self._touch)
        with self._snapshot_lock:
            self._ui_snapshot = None
            self._ui_snapshot_time = 0.0
            self._snapshot_history.clear()
        with self._step_lock:
            self._known_texts = {}
            self._inputs_initialized = False
            self._last_input_check = 0.0
            self._pending_shot_ids.clear()
            self._action_events.clear()
        self._ui_failures = 0
        self._helper_active = False
        self._helper_available = False
        self._helper_seen = False
        self._tracker.reset()
        self._last_activity_poll = 0.0
        with self._context_lock:
            self._context_seq = 0
            self._context_applied_seq = 0
        self._pending_touch_steps.clear()
        self._pending_click_events.clear()
        self._helper_click_steps.clear()
        self._helper_scroll_steps.clear()
        self._last_click_signature = None
        self._last_scroll_time = 0.0
        self._last_scroll_step = None
        self._last_scroll_step_time = 0.0
        self._last_scroll_container = ""
        self._last_key_event_time = 0.0
        with self._touch_lock:
            self._touch_active = False
            self._touch_dragging = False
            self._touch_down = None
            self._touch_drag_recent_until = 0.0
            self._touch_log_seen = False
            self._touch_down_event_time = 0
            self._touch_seq = 0
            self._recent_touches.clear()
        self._recent_key_steps.clear()
        self._last_key_step = None
        self._last_swipe_gesture_time = 0.0
        self._scan_aliases.clear()
        self._events_field = None
        self._events_field_key = ""
        self._events_field_seq = 0
        self._events_field_initial_text = ""
        self._ime_buffer = ""
        self._event_known_texts.clear()
        self._events_mode_text = ""
        self._events_hint_text = ""
        self._pending_event_results.clear()
        with self._step_lock:
            self._step_pre.clear()
        with self._logcat_lock:
            self._logcat_started = False
            try:
                self._logcat_path.unlink()
            except OSError:
                pass
        proc = self._client.start_getevent(self._serial)
        if getattr(proc, "stdout", None) is None:
            try:
                proc.kill()
            except Exception:
                pass
            raise RuntimeError("Не удалось открыть поток событий getevent.")
        self._proc = proc
        self._started_monotonic = time.monotonic()
        self._recording = True
        self._start_logcat()
        self._refresh_activity()
        self._last_activity_poll = time.monotonic()
        if self._helper_client is not None:
            checker = getattr(self._helper_client, "is_service_enabled", None)
            try:
                self._helper_available = bool(checker()) if callable(checker) else False
            except Exception:
                self._helper_available = False
            try:
                self._helper_client.start(
                    self._handle_helper_event,
                    self._set_helper_active,
                )
            except Exception:
                pass
            if self._helper_available:
                deadline = time.monotonic() + 1.5
                while (
                    not self._helper_active
                    and time.monotonic() < deadline
                    and not self._stop_event.is_set()
                ):
                    time.sleep(0.05)
        initial = None
        if self._ui_dump is not None and (
            self._ui_enabled or self._ui_mode == "events"
        ):
            # Первый снимок берём сразу, чтобы к первому касанию уже была
            # известна иерархия интерфейса и исходный текст полей ввода.
            initial = self._fetch_snapshot()
            if initial is not None:
                self._tracker.update_from_ui(initial, self._display)
                self._store_snapshot(initial)
                if self._ui_enabled:
                    self._process_snapshot_for_input(initial, time.monotonic())
        if self._ui_mode == "events":
            started = self._start_ui_events()
            if not started:
                # Поток событий недоступен — молча работаем по дереву.
                self._fallback_to_tree(start_monitor=False)
                if initial is not None:
                    self._process_snapshot_for_input(initial, time.monotonic())
        self._reader = threading.Thread(target=self._read_loop, name="ath-event-reader", daemon=True)
        self._reader.start()
        if self._ui_enabled and self._ui_dump is not None:
            self._start_ui_monitor()
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._worker_loop, name="ath-screenshot-worker", daemon=True)
            self._worker.start()

    def stop(self) -> None:
        was_recording = self._recording
        # Сначала останавливаем фоновый опрос, затем делаем последний снимок:
        # ошибка или сообщение могли появиться прямо перед остановкой записи.
        self._ui_stop.set()
        ui_thread = self._ui_thread
        if (
            ui_thread is not None
            and ui_thread is not threading.current_thread()
            and ui_thread.is_alive()
        ):
            ui_thread.join(timeout=2.0)
        if was_recording:
            self._finalize_ui_on_stop()
        self._stop_event.set()
        helper = self._helper_client
        if helper is not None:
            try:
                helper.stop()
            except Exception:
                pass
        self._helper_active = False
        self._ui_stop.set()
        self._stop_ui_events()
        self._stop_logcat()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        reader = self._reader
        if reader is threading.current_thread():
            reader = None
        if reader is not None and reader.is_alive():
            reader.join(timeout=2.0)
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        if reader is not None and reader.is_alive():
            reader.join(timeout=1.0)
        self._recording = False
        ui_thread = self._ui_thread
        if ui_thread is threading.current_thread():
            ui_thread = None
        if ui_thread is not None and ui_thread.is_alive():
            ui_thread.join(timeout=2.0)

    def _finalize_ui_on_stop(self) -> None:
        """Обработать последний снимок перед остановкой записи."""
        try:
            # Шаг последнего касания мог ещё ждать helper-событие.
            self._flush_pending_click_events(time.monotonic() + 5.0)
            if self._ui_dump is None and self._helper_client is None:
                return
            snapshot = self._fetch_snapshot()
            if snapshot is None:
                return
            previous, _ = self._latest_snapshot()
            if previous is not None and self._snapshots_equal(previous, snapshot):
                return
            with self._snapshot_lock:
                previous_entry = (
                    self._snapshot_history[-1]
                    if self._snapshot_history
                    else None
                )
            self._tracker.update_from_ui(snapshot, self._display)
            self._store_snapshot(snapshot)
            if previous_entry is not None:
                self._record_ui_diff(previous_entry, snapshot, force_attach=True)
            self._process_snapshot_for_input(snapshot, time.monotonic())
        except Exception:
            pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.stop()
        self._closing = True
        self._closing_event.set()
        worker = self._worker
        if worker is not None and worker.is_alive():
            self._queue.put(self._SENTINEL)
            worker.join(timeout=3.0)
        shutil.rmtree(self._session_dir, ignore_errors=True)

    def wait_for_screenshots(self, timeout: float = 30.0) -> None:
        """Дождаться обработки очереди шагов (анализа результатов)."""
        worker = self._worker
        if worker is None or not worker.is_alive():
            return
        deadline = time.monotonic() + timeout
        while self._queue.unfinished_tasks > 0 and time.monotonic() < deadline:
            if not worker.is_alive():
                break
            time.sleep(0.02)

    # ------------------------------------------------------------------ шаги
    def add_manual_step(self, description: str, with_screenshot: bool = True) -> tuple[Step, str | None]:
        if self._closed:
            raise RuntimeError("Сессия записи уже закрыта.")
        text = (description or "").strip()
        if not text:
            raise ValueError("Описание шага не может быть пустым.")
        screenshot_path: str | None = None
        screenshot_error: str | None = None
        if with_screenshot:
            try:
                screenshot_path = self._capture_screenshot("manual")
            except Exception as exc:  # ошибка скриншота не должна терять шаг
                screenshot_error = str(exc)
        context = self._tracker.context()
        step = Step(
            action="manual",
            description=text,
            timestamp=now_local(),
            screenshot_path=screenshot_path,
            screen_title=context.title,
            activity=context.activity,
            fragment=context.fragment,
        )
        with self._step_lock:
            self._steps.append(step)
        return step, screenshot_error

    def attach_screenshot(self, step_index: int) -> tuple[Step | None, str | None]:
        """Снять текущий экран и прикрепить его к шагу по индексу."""
        if self._closed:
            raise RuntimeError("Сессия записи уже закрыта.")
        with self._step_lock:
            if step_index < 0 or step_index >= len(self._steps):
                return None, "Шаг не найден."
            step = self._steps[step_index]
        try:
            screenshot_path = self._capture_screenshot("manual")
        except Exception as exc:
            self._last_screenshot_error = str(exc)
            return replace(step), str(exc)
        self._last_screenshot_error = None
        with self._step_lock:
            step.screenshot_path = screenshot_path
        return replace(step), None

    def edit_step(self, step_index: int, description: str) -> Step:
        """Изменить пользовательское описание шага по индексу."""
        if self._closed:
            raise RuntimeError("Сессия записи уже закрыта.")
        text = (description or "").strip()
        if not text:
            raise ValueError("Описание шага не может быть пустым.")
        with self._step_lock:
            if step_index < 0 or step_index >= len(self._steps):
                raise IndexError("Шаг не найден.")
            step = self._steps[step_index]
            step.custom_description = text
            if step.action == "manual":
                step.description = text
            return replace(step)

    def delete_step(self, step_index: int) -> Step:
        """Удалить шаг по индексу."""
        if self._closed:
            raise RuntimeError("Сессия записи уже закрыта.")
        with self._step_lock:
            if step_index < 0 or step_index >= len(self._steps):
                raise IndexError("Шаг не найден.")
            step = self._steps.pop(step_index)
        return replace(step)

    def _append_gesture(self, gesture: Gesture) -> None:
        if gesture.action == "input":
            self._handle_hardware_text(gesture)
            return
        if gesture.action == "tab":
            # Tab меняет фокус, а не совершает действие: обновляем снимок
            # интерфейса, чтобы следующий ввод попал в правильное поле.
            self._request_ui_refresh()
            return
        now = time.monotonic()
        key_label = gesture.description.removeprefix("Нажата кнопка:").strip()
        if gesture.action in ("swipe", "multi"):
            self._last_swipe_gesture_time = now
        if gesture.action == "key":
            key_time = gesture.event_time or 0.0
            with self._step_lock:
                while (
                    self._recent_key_steps
                    and now - self._recent_key_steps[0][2] > 2.0
                ):
                    self._recent_key_steps.popleft()
                for old_label, old_time, old_moment in self._recent_key_steps:
                    if old_label != key_label:
                        continue
                    if key_time and old_time and abs(key_time - old_time) <= 0.2:
                        return
                    if (not key_time or not old_time) and now - old_moment <= 0.3:
                        return
        if self._semantic_events_active():
            if gesture.action in ("tap", "long_press") and self._consume_helper_click_step(
                gesture.action, now
            ):
                return
            if gesture.action in ("swipe", "multi") and self._consume_helper_scroll_step(
                now
            ):
                return
        snapshot, _ = self._latest_snapshot()
        context = self._tracker.context()
        if gesture.action == "key" and snapshot is not None:
            with self._step_lock:
                last_user = next(
                    (
                        candidate
                        for candidate in reversed(self._steps)
                        if not candidate.raw_only
                    ),
                    None,
                )
                info = self._last_key_step
                if (
                    last_user is not None
                    and last_user.action == "key"
                    and last_user.description == gesture.description
                    and not (last_user.result or "").strip()
                    and info is not None
                    and info[0] == key_label
                    and info[1] == self._snapshot_signature(snapshot)
                    and info[2] == context.key
                    and now - info[3] <= 2.0
                ):
                    raw_step = Step(
                        action=gesture.action,
                        description=gesture.description,
                        timestamp=now_local(),
                        raw_only=True,
                        screen_title=context.title,
                        activity=context.activity,
                        fragment=context.fragment,
                    )
                    self._steps.append(raw_step)
                    self._last_key_event_time = now
                    self._last_key_step = (
                        key_label,
                        self._snapshot_signature(snapshot),
                        context.key,
                        now,
                    )
                    self._count("duplicate_key_steps")
                    return
        if gesture.action in ("tap", "long_press", "swipe", "multi"):
            resolved = self._describe_gesture(gesture, snapshot) if snapshot is not None else None
            if resolved is not None:
                description, element = resolved
                raw_only = False
            elif snapshot is not None and self._is_keyboard_gesture(gesture, snapshot):
                # Нажатие по клавише экранной клавиатуры — это ввод текста,
                # а не отдельный шаг.
                return
            else:
                # Касание без элемента интерфейса: видно только в сырых шагах.
                description = gesture.description
                element = None
                raw_only = True
            step = Step(
                action=gesture.action,
                description=description,
                timestamp=now_local(),
                element=element,
                raw_only=raw_only,
                screen_title=context.title,
                activity=context.activity,
                fragment=context.fragment,
            )
        else:
            step = Step(
                action=gesture.action,
                description=gesture.description,
                timestamp=now_local(),
                screen_title=context.title,
                activity=context.activity,
                fragment=context.fragment,
            )
        if gesture.action in ("swipe", "multi"):
            scroll_key = self._scroll_container_of(element)
            with self._step_lock:
                open_step = self._open_scroll_step_locked()
                if open_step is not None and self._scroll_step_matches(
                    open_step, scroll_key, element
                ):
                    self._last_scroll_step = open_step
                    self._last_scroll_step_time = time.monotonic()
                    if scroll_key:
                        self._last_scroll_container = scroll_key
                    return
        action_time = time.monotonic()
        with self._step_lock:
            self._steps.append(step)
            self._action_events.append((id(step), action_time))
            self._step_pre[id(step)] = (snapshot, context, action_time)
            if self._semantic_events_active() and gesture.action in ("tap", "long_press"):
                self._pending_touch_steps.append((step, action_time, gesture.start))
            if gesture.action in ("swipe", "multi"):
                self._last_scroll_step = step
                self._last_scroll_step_time = action_time
                self._last_scroll_container = self._scroll_container_of(element)
            if gesture.action == "key":
                self._recent_key_steps.append(
                    (key_label, gesture.event_time or 0.0, action_time)
                )
                self._last_key_step = (
                    key_label,
                    self._snapshot_signature(snapshot) if snapshot is not None else None,
                    context.key,
                    action_time,
                )
            if gesture.action == "key":
                self._last_key_event_time = action_time
            self._maybe_compact_scan_chain()
        self._queue.put((step, self._screenshot_delay))
        self._apply_pending_event_result(step)
        if self._semantic_events_active() and gesture.action in ("tap", "long_press"):
            now = time.monotonic()
            self._match_pending_click_to_touch(
                step, gesture.action, now, gesture.start
            )
            self._flush_pending_click_events(now)

    def _handle_hardware_text(self, gesture: Gesture) -> None:
        snapshot, _ = self._latest_snapshot()
        element = snapshot.focused_editable() if snapshot is not None else None
        field_key = ui_field_key(element) if element is not None else ""
        if element is None and self._semantic_events_active():
            with self._step_lock:
                event_field = self._events_field
                event_key = self._events_field_key
            if event_field is not None:
                element = event_field
                field_key = event_key
        with self._step_lock:
            self._record_input_locked(gesture.text, element, field_key)
            if (
                self._semantic_events_active()
                and field_key
                and field_key == self._events_field_key
            ):
                self._ime_buffer = gesture.text
                self._event_known_texts[field_key] = gesture.text

    def _capture_screenshot(self, prefix: str) -> str:
        png = self._client.screencap_png(self._serial)
        with self._step_lock:
            self._counter += 1
            index = self._counter
        path = self._session_dir / f"{prefix}-{index:03d}.png"
        path.write_bytes(png)
        return str(path)

    # ------------------------------------------------------------------ logcat
    def _start_logcat(self) -> None:
        if self._logcat_starter is None:
            return
        try:
            proc = self._logcat_starter(self._serial)
        except Exception:
            return
        if proc is None:
            return
        stream = getattr(proc, "stdout", None)
        try:
            log_file = open(self._logcat_path, "w", encoding="utf-8", newline="\n")
        except OSError:
            try:
                proc.kill()
            except Exception:
                pass
            return
        with self._logcat_lock:
            self._logcat_proc = proc
            self._logcat_file = log_file
            self._logcat_started = True
            flush_stop = threading.Event()
            self._logcat_flush_stop = flush_stop
            self._logcat_flusher = threading.Thread(
                target=self._logcat_flush_loop,
                args=(log_file, flush_stop),
                name="ath-logcat-flusher",
                daemon=True,
            )
            self._logcat_flusher.start()
            self._logcat_thread = threading.Thread(
                target=self._logcat_loop,
                args=(stream, log_file, flush_stop),
                name="ath-logcat-reader",
                daemon=True,
            )
            self._logcat_thread.start()

    def _logcat_flush_loop(
        self, log_file, stop: threading.Event
    ) -> None:
        while not stop.wait(_LOGCAT_FLUSH_INTERVAL):
            try:
                with self._logcat_lock:
                    log_file.flush()
            except Exception:
                return

    def _logcat_loop(
        self,
        stream,
        log_file,
        flush_stop: threading.Event | None = None,
    ) -> None:
        lines_since_flush = 0
        try:
            if stream is None:
                return
            for line in stream:
                if self._stop_event.is_set():
                    break
                if isinstance(line, bytes):
                    line = line.decode("utf-8", errors="replace")
                with self._logcat_lock:
                    log_file.write(line if line.endswith("\n") else line + "\n")
                    lines_since_flush += 1
                    if lines_since_flush >= _LOGCAT_FLUSH_LINES:
                        log_file.flush()
                        lines_since_flush = 0
                touch = parse_touch_motion(line)
                if touch is not None:
                    self._handle_touch_motion(touch)
                key_event = parse_key_event(line)
                if key_event is not None and key_event.action == "ACTION_DOWN":
                    key_label = key_label_for_code(key_event.key_code)
                    if key_label:
                        self._append_gesture(
                            Gesture(
                                "key",
                                f"Нажата кнопка: {key_label}",
                                event_time=(key_event.event_time or 0) / 1000.0,
                            )
                        )
                event = parse_logcat_line(line, self._package)
                if event.activity or event.fragment:
                    self._schedule_context_transition(event)
        except Exception:
            pass
        finally:
            try:
                with self._logcat_lock:
                    log_file.flush()
            except Exception:
                pass
            if flush_stop is not None:
                flush_stop.set()

    def _handle_touch_motion(self, touch) -> None:
        """Отследить перетаскивание по строкам MotionEvent из logcat."""
        now = time.monotonic()
        with self._touch_lock:
            self._touch_log_seen = True
            if touch.action == "ACTION_DOWN":
                self._touch_seq += 1
                self._touch_active = True
                self._touch_dragging = False
                self._touch_down = (touch.x, touch.y)
                self._touch_down_event_time = touch.event_time
                self._touch_drag_recent_until = 0.0
                return
            if touch.action == "ACTION_MOVE":
                if self._touch_down is not None:
                    dx = touch.x - self._touch_down[0]
                    dy = touch.y - self._touch_down[1]
                    if dx * dx + dy * dy >= 64.0:
                        self._touch_dragging = True
                else:
                    self._touch_active = True
                    self._touch_dragging = True
                return
            if touch.action in ("ACTION_UP", "ACTION_CANCEL"):
                if self._touch_down is not None:
                    self._recent_touches.append(
                        (
                            self._touch_down_event_time,
                            touch.event_time,
                            self._touch_dragging,
                            self._touch_down[0],
                            self._touch_down[1],
                            touch.x,
                            touch.y,
                        )
                    )
                if self._touch_dragging:
                    self._touch_drag_recent_until = now + 0.35
                self._touch_active = False
                self._touch_dragging = False
                self._touch_down = None
                self._touch_down_event_time = 0

    def _is_touch_dragging(self, now: float) -> bool:
        with self._touch_lock:
            return self._touch_dragging or now < self._touch_drag_recent_until

    def _helper_click_allowed(self, event_time: int, now: float) -> bool:
        """Соответствует ли helper-клик реальному касанию из logcat."""
        if self._is_touch_dragging(now):
            return False
        with self._touch_lock:
            if not self._touch_log_seen or not event_time:
                return True
            if self._touch_active and not self._touch_dragging:
                down = self._touch_down_event_time
                if not down or down - 200 <= event_time <= down + 5000:
                    return True
            for down, up, dragged, *_xy in self._recent_touches:
                if dragged or not down or not up:
                    continue
                if down - 150 <= event_time <= up + 500:
                    return True
            return False

    def _stop_logcat(self) -> None:
        with self._logcat_lock:
            proc = self._logcat_proc
            thread = self._logcat_thread
            log_file = self._logcat_file
            flusher = self._logcat_flusher
            flush_stop = self._logcat_flush_stop
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=1.5)
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=1.0)
        flush_stop.set()
        if (
            flusher is not None
            and flusher is not threading.current_thread()
            and flusher.is_alive()
        ):
            flusher.join(timeout=1.5)
        if log_file is not None:
            try:
                log_file.close()
            except Exception:
                pass
        with self._logcat_lock:
            self._logcat_proc = None
            self._logcat_thread = None
            self._logcat_file = None
            self._logcat_flusher = None

    def _schedule_context_transition(self, event) -> None:
        current = self._tracker.context()
        changed = (
            (event.activity and event.activity != current.activity)
            or (event.fragment and event.fragment != current.fragment)
        )
        if not changed:
            return
        self._set_transition_result(event)
        with self._context_lock:
            self._context_seq += 1
            seq = self._context_seq

        def apply_transition(seq: int = seq, event=event) -> None:
            if self._closed:
                return
            with self._context_lock:
                if seq < self._context_applied_seq:
                    return
                self._context_applied_seq = seq
            self._tracker.apply_event(event)
            self._schedule_hybrid_refresh(0.25)

        timer = threading.Timer(0.5, apply_transition)
        timer.daemon = True
        timer.start()

    def _set_transition_result(self, event) -> None:
        with self._step_lock:
            action_events = list(self._action_events)
            steps = list(self._steps)
        if not action_events:
            return
        step_id, moment = action_events[-1]
        if time.monotonic() - moment > 2.0:
            return
        target = next((step for step in steps if id(step) == step_id), None)
        target = self._result_target_locked(target)
        if (
            target is None
            or target.raw_only
            or target.action not in ("tap", "long_press", "key", "scan")
        ):
            return
        if event.fragment:
            result = f"открылся фрагмент «{fragment_short(event.fragment)}»"
        else:
            result = f"открылась активность «{activity_short(event.activity)}»"
        with self._step_lock:
            target.result = merge_result_text(target.result, result)

    # ------------------------------------------------------------------ uiautomator events
    def _start_ui_events(self) -> bool:
        starter = self._events_starter
        if starter is None:
            return False
        try:
            proc = starter(self._serial)
        except Exception:
            return False
        if proc is None or getattr(proc, "stdout", None) is None:
            try:
                proc.kill()
            except Exception:
                pass
            return False
        self._events_proc = proc
        self._events_stop = threading.Event()
        self._events_active = True
        self._events_thread = threading.Thread(
            target=self._ui_events_loop,
            args=(proc.stdout, self._events_stop),
            name="ath-ui-events",
            daemon=True,
        )
        self._events_thread.start()
        return True

    def _start_ui_monitor(self) -> None:
        """Запустить периодические снимки дерева (если ещё не запущены)."""
        if self._closed or self._stop_event.is_set():
            return
        if not (self._ui_enabled and self._ui_dump is not None):
            return
        thread = self._ui_thread
        if thread is not None and thread.is_alive():
            return
        self._ui_failures = 0
        self._ui_stop = threading.Event()
        has_initial = self._latest_snapshot()[0] is not None
        self._ui_thread = threading.Thread(
            target=self._ui_loop,
            args=(has_initial, self._ui_stop),
            name="ath-ui-monitor",
            daemon=True,
        )
        self._ui_thread.start()

    def _fallback_to_tree(self, start_monitor: bool = True) -> None:
        """Молча перейти на снимки дерева, если поток событий недоступен."""
        with self._hybrid_lock:
            self._events_active = False
            self._ui_enabled = self._ui_requested and self._ui_dump is not None
            if start_monitor:
                self._start_ui_monitor()

    def _handle_events_stream_lost(self) -> None:
        if self._ui_mode != "events" or self._closed:
            return
        if not self._recording or self._stop_event.is_set():
            return
        # Поток событий завершился сам — дальше работаем по снимкам дерева.
        self._fallback_to_tree()

    def _stop_ui_events(self) -> None:
        self._events_stop.set()
        proc = self._events_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        thread = self._events_thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=1.5)
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=1.0)
        self._events_proc = None
        self._events_thread = None

    def _ui_events_loop(self, stream, stop) -> None:
        try:
            if stream is None:
                return
            for line in stream:
                if stop.is_set() or self._stop_event.is_set():
                    break
                if isinstance(line, bytes):
                    line = line.decode("utf-8", errors="replace")
                self._handle_ui_event_line(line)
        except Exception:
            pass
        finally:
            if not stop.is_set() and not self._stop_event.is_set():
                self._handle_events_stream_lost()

    def _handle_ui_event_line(self, line: str) -> None:
        now = time.monotonic()
        self._flush_pending_click_events(now)
        event = parse_uiautomator_event_line(line)
        if event is None:
            return
        self._handle_semantic_event(event, now)

    def _handle_helper_event(self, event: UiEvent) -> None:
        if not self._recording or self._stop_event.is_set():
            return
        now = time.monotonic()
        self._flush_pending_click_events(now)
        self._handle_semantic_event(event, now, from_helper=True)

    def _handle_semantic_event(
        self, event: UiEvent, now: float, from_helper: bool = False
    ) -> None:
        if is_keyboard_package(event.package, self._package):
            if event.event_type in (TYPE_VIEW_CLICKED, TYPE_VIEW_LONG_CLICKED):
                self._handle_ime_click_event(event)
            return
        if (
            self._package
            and event.package
            and event.package != self._package
            and not event.package.startswith(
                ("android", "com.android", "com.google.android")
            )
        ):
            return
        if event.event_type == TYPE_VIEW_SCROLLED:
            self._handle_scroll_event(event, now)
            return
        self._track_event_mode_button(event)
        self._track_event_hint_text(event)
        if event.event_type in (TYPE_VIEW_CLICKED, TYPE_VIEW_LONG_CLICKED):
            self._handle_click_event(event, now, from_helper=from_helper)
        elif event.event_type == TYPE_VIEW_FOCUSED:
            self._handle_focus_event(event)
        elif event.event_type == TYPE_VIEW_TEXT_CHANGED:
            self._handle_text_changed_event(event)
        elif event.event_type == TYPE_WINDOW_STATE_CHANGED:
            self._handle_window_state_event(event, now)
        elif event.event_type in (
            TYPE_WINDOW_CONTENT_CHANGED,
            TYPE_ANNOUNCEMENT,
            TYPE_NOTIFICATION_STATE_CHANGED,
        ):
            self._handle_message_event(event, now)

    def _track_event_mode_button(self, event: UiEvent) -> None:
        """Запомнить состояние кнопки buttonBottomPanel из событий."""
        element = event.to_element()
        if element.is_editable:
            return
        text = (event.text or event.content_desc or "").strip()
        if not text or len(text) > 40:
            return
        if looks_like_hint(text):
            return
        normalized = text.lower().replace(" ", "")
        if any(
            marker in normalized
            for marker in ("selectlist", "input", "другое", "other", "список", "ввод")
        ):
            with self._step_lock:
                previous = self._events_mode_text
                self._events_mode_text = text
            if previous and previous != text:
                old_mode = UiElement(mode_text=previous).field_mode
                new_mode = UiElement(mode_text=text).field_mode
                if old_mode != new_mode:
                    self._append_form_change_step(
                        f"режим поля «{old_mode}» → «{new_mode}»"
                    )
                    self._schedule_hybrid_refresh(0.35)

    def _track_event_hint_text(self, event: UiEvent) -> None:
        element = event.to_element()
        if element.is_editable:
            return
        text = (event.text or event.content_desc or "").strip()
        if not looks_like_hint(text):
            return
        with self._step_lock:
            previous_hint = self._events_hint_text
            self._events_hint_text = text
            field = self._events_field
            old_field_hint = field.hint if field is not None else ""
            if field is not None and not field.content_desc:
                field.hint = text
            last = self._steps[-1] if self._steps else None
            if (
                last is not None
                and last.action == "input"
                and not last.raw_only
                and last.element is not None
                and not last.element.content_desc
            ):
                last.element.hint = text
                last.description = input_description(last.element, last.input_text)
        if (
            field is not None
            and old_field_hint
            and previous_hint
            and previous_hint != text
            and old_field_hint != text
        ):
            self._append_form_change_step(f"подсказка поля «{text}»")

    def _looks_like_message(self, text: str, event_type: str) -> bool:
        if event_type in (TYPE_ANNOUNCEMENT, TYPE_NOTIFICATION_STATE_CHANGED):
            return True
        lowered = (text or "").lower()
        return any(marker in lowered for marker in _MESSAGE_MARKERS)

    def _latest_snapshot_has_label(self, text: str) -> bool:
        snapshot, _ = self._latest_snapshot()
        if snapshot is None:
            return False
        target = " ".join((text or "").split()).lower()
        if not target:
            return False
        for element in snapshot.elements:
            label = " ".join((element.label or "").split()).lower()
            if label and label == target:
                return True
        return False

    def _result_target_locked(self, step: Step | None) -> Step | None:
        """Заменить скрытый шаг свёрнутого сценария его итоговым шагом."""
        if step is None:
            return None
        return self._scan_aliases.get(id(step), step)

    def _maybe_compact_scan_chain(self) -> None:
        """Свернуть завершённую цепочку сканирования ШК в один шаг."""
        if not self._recording:
            return
        with self._step_lock:
            compacted = compact_scan_chain(self._steps)
            if compacted is None:
                return
            synthetic, send_step, chain_steps = compacted
            moment = next(
                (
                    action_moment
                    for step_id, action_moment in reversed(self._action_events)
                    if step_id == id(send_step)
                ),
                None,
            )
            if moment is not None:
                self._action_events.append((id(synthetic), moment))
            for step in chain_steps:
                self._scan_aliases[id(step)] = synthetic
            self._count("scan_chains_compacted")

    def _set_recent_event_result(self, result: str, now: float) -> None:
        """Приписать результат последнему действию или отложить его до шага."""
        if not result:
            return
        with self._step_lock:
            action_events = list(self._action_events)
            if action_events:
                step_id, moment = action_events[-1]
                if now - moment <= 2.0:
                    target = next(
                        (step for step in self._steps if id(step) == step_id),
                        None,
                    )
                    target = self._result_target_locked(target)
                    if target is not None:
                        if target.action in _RESULT_ACTIONS:
                            target.result = merge_result_text(
                                target.result, result
                            )
                        return
            self._pending_event_results.append((now, result))
            while (
                self._pending_event_results
                and now - self._pending_event_results[0][0] > 2.0
            ):
                self._count("pending_results_expired")
                self._pending_event_results.popleft()

    def _apply_pending_event_result(self, step: Step) -> None:
        """Дописать шагу результат, пришедший из событий чуть раньше него."""
        with self._step_lock:
            step = self._result_target_locked(step) or step
        if step.action not in _RESULT_ACTIONS:
            return
        now = time.monotonic()
        with self._step_lock:
            while (
                self._pending_event_results
                and now - self._pending_event_results[0][0] > 2.0
            ):
                self._count("pending_results_expired")
                self._pending_event_results.popleft()
            if not self._pending_event_results:
                return
            step.result = merge_result_text(
                step.result, self._pending_event_results[-1][1]
            )
            self._pending_event_results.clear()

    def _handle_message_event(self, event: UiEvent, now: float) -> None:
        """Поймать всплывающее сообщение/плашку/тост из событий."""
        element = event.to_element()
        if element.is_editable:
            return
        text = (event.text or event.content_desc or "").strip()
        if not text or len(text) > 300:
            return
        if not self._looks_like_message(text, event.event_type):
            return
        class_lower = (event.class_name or "").lower()
        if any(
            marker in class_lower
            for marker in ("button", "checkbox", "switch", "edittext")
        ):
            return
        if looks_like_hint(text) and not any(
            marker in text.lower()
            for marker in (
                "ошибк",
                "неверн",
                "не удалось",
                "нельзя",
                "недопустим",
                "обязательн",
                "коррект",
                "заполните",
            )
        ):
            return
        if self._latest_snapshot_has_label(text):
            return
        self._set_recent_event_result(f"появилось сообщение «{text}»", now)

    def _append_form_change_step(self, change: str) -> None:
        if self._stop_event.is_set() or not self._recording:
            return
        context = self._tracker.context()
        step = Step(
            action="form_change",
            description=f"Форма изменилась: {change}",
            timestamp=now_local(),
            screen_title=context.title,
            activity=context.activity,
            fragment=context.fragment,
        )
        with self._step_lock:
            self._steps.append(step)
            self._maybe_compact_scan_chain()
        self._queue.put((step, self._screenshot_delay))

    def _schedule_hybrid_refresh(self, delay: float = 0.4) -> None:
        """В режиме событий кратко приостановить поток и снять иерархию UI."""
        if (
            not self._uses_events()
            or self._ui_dump is None
            or not self._recording
            or self._stop_event.is_set()
        ):
            return

        def task() -> None:
            if self._stop_event.wait(max(0.05, delay)):
                return
            if (
                not self._uses_events()
                or not self._recording
                or self._stop_event.is_set()
            ):
                return
            with self._hybrid_lock:
                if (
                    not self._uses_events()
                    or not self._recording
                    or self._stop_event.is_set()
                ):
                    return
                self._stop_ui_events()
                try:
                    snapshot = self._fetch_snapshot()
                    if (
                        snapshot is not None
                        and self._recording
                        and not self._stop_event.is_set()
                    ):
                        self._apply_hybrid_snapshot(snapshot)
                finally:
                    if self._recording and not self._stop_event.is_set():
                        if not self._start_ui_events():
                            self._handle_events_stream_lost()

        threading.Thread(
            target=task,
            name="ath-hybrid-ui",
            daemon=True,
        ).start()

    def _apply_hybrid_snapshot(self, snapshot: UiSnapshot) -> None:
        with self._snapshot_lock:
            previous_entry = (
                self._snapshot_history[-1] if self._snapshot_history else None
            )
        previous_context = self._tracker.context()
        self._tracker.update_from_ui(snapshot, self._display)
        self._store_snapshot(snapshot)
        if previous_entry is not None:
            _, previous_snapshot, previous_snapshot_context = previous_entry
            if previous_snapshot_context.key == previous_context.key:
                change = detect_form_change(previous_snapshot, snapshot)
                if change:
                    self._append_form_change_step(change)
        with self._step_lock:
            field = self._events_field
            key = self._events_field_key
        if field is None:
            return
        enriched = replace(field)
        self._enrich_event_element_from_snapshot(enriched)
        if enriched.hint:
            self._events_hint_text = enriched.hint
        with self._step_lock:
            if self._events_field_key == key:
                self._events_field = enriched
            if key:
                for step in reversed(self._steps):
                    if step.action != "input" or step.raw_only:
                        continue
                    if step.input_field != key:
                        continue
                    if step.element is not None:
                        self._copy_field_meta(step.element, enriched)
                        if not step.element.hint and enriched.hint:
                            step.element.hint = enriched.hint
                        if not step.element.content_desc and enriched.content_desc:
                            step.element.content_desc = enriched.content_desc
                        if not step.element.resource_id and enriched.resource_id:
                            step.element.resource_id = enriched.resource_id
                        if not step.element.mode_text and enriched.mode_text:
                            step.element.mode_text = enriched.mode_text
                        step.description = input_description(
                            step.element, step.input_text
                        )
                    break

    def _enrich_touch_step(self, step: Step, action: str, element: UiElement) -> None:
        if not element.label and not element.class_name:
            return
        with self._step_lock:
            step.raw_only = False
            step.element = element
            if action == "long_press":
                step.description = f"Долгое нажатие: {describe_element(element)}"
            else:
                step.description = f"Тап: {describe_element(element)}"
            self._maybe_compact_scan_chain()
        self._apply_pending_event_result(step)

    @staticmethod
    def _click_matches_touch(
        element: UiElement, point: tuple[int, int] | None
    ) -> bool | None:
        """Попадает ли точка касания в границы элемента.

        ``None`` означает, что геометрии недостаточно (например, событие
        uiautomator events не содержит bounds) и нужно оставить прежнее
        сопоставление только по типу действия.
        """
        if point is None:
            return None
        left, top, right, bottom = element.bounds
        if right <= left or bottom <= top:
            return None
        x, y = point
        return left <= x <= right and top <= y <= bottom

    def _touch_sequence(self) -> int:
        with self._touch_lock:
            return self._touch_seq

    @staticmethod
    def _bounds_overlap(first: UiElement, second: UiElement) -> bool:
        return (
            min(first.right, second.right) > max(first.left, second.left)
            and min(first.bottom, second.bottom) > max(first.top, second.top)
        )

    @classmethod
    def _same_click_target(
        cls, first: UiElement | None, second: UiElement | None
    ) -> bool:
        """Относятся ли два элемента к одному видимому элементу списка/формы."""
        if first is None or second is None:
            return False
        if element_key(first) == element_key(second):
            return True
        label_first = " ".join((first.label or "").split()).lower()
        label_second = " ".join((second.label or "").split()).lower()
        if not label_first or label_first != label_second:
            return False
        if (
            first.width <= 0
            or first.height <= 0
            or second.width <= 0
            or second.height <= 0
        ):
            return (
                first.class_name == second.class_name
                and first.package == second.package
            )
        return cls._bounds_overlap(first, second)

    def _remember_click_locked(
        self,
        action: str,
        element: UiElement,
        moment: float,
        event_time: int,
    ) -> None:
        self._last_click_signature = (
            action,
            replace(element),
            moment,
            int(event_time or 0),
            self._touch_sequence(),
        )

    def _is_duplicate_click_locked(
        self,
        action: str,
        element: UiElement,
        now: float,
        event_time: int,
    ) -> bool:
        last = self._last_click_signature
        if last is None:
            return False
        (
            last_action,
            last_element,
            last_moment,
            last_event_time,
            last_touch_seq,
        ) = last
        if last_action != action or not self._same_click_target(
            last_element, element
        ):
            return False
        current_seq = self._touch_sequence()
        if current_seq and last_touch_seq:
            return current_seq == last_touch_seq
        if event_time and last_event_time:
            return abs(int(event_time) - last_event_time) <= 300
        return now - last_moment <= 0.35

    @staticmethod
    def _pending_clicks_close(
        first_moment: float,
        first_event_time: int,
        now: float,
        second_event_time: int,
    ) -> bool:
        if first_event_time and second_event_time:
            return abs(int(first_event_time) - int(second_event_time)) <= 300
        return now - first_moment <= 0.35

    def _handle_click_event(
        self, event: UiEvent, now: float, from_helper: bool = False
    ) -> None:
        action = "long_press" if event.event_type == TYPE_VIEW_LONG_CLICKED else "tap"
        element = event.to_element()
        if not element.label and not element.class_name:
            return
        with self._step_lock:
            if self._is_duplicate_click_locked(
                action, element, now, event.event_time
            ):
                return
        if element.is_editable:
            if self._events_mode_text and not element.mode_text:
                element.mode_text = self._events_mode_text
            with self._step_lock:
                field = self._events_field
            same = (
                field is not None
                and field.package == element.package
                and field.class_name == element.class_name
                and field.content_desc.lower() == element.content_desc.lower()
                and field.password == element.password
                and field.mode_text == element.mode_text
            )
            self._set_event_field(element, force_new=not same)
        else:
            self._clear_event_field()
        matched: Step | None = None
        with self._step_lock:
            for index in range(len(self._pending_touch_steps) - 1, -1, -1):
                step, moment, point = self._pending_touch_steps[index]
                if now - moment > 2.0:
                    continue
                if step.action != action:
                    continue
                if self._click_matches_touch(element, point) is False:
                    if not self._same_click_target(element, step.element):
                        self._count("click_touch_geometry_mismatch")
                        continue
                try:
                    del self._pending_touch_steps[index]
                except IndexError:
                    pass
                matched = step
                break
            if matched is None:
                for entry in self._pending_click_events:
                    if (
                        entry[0] == action
                        and self._same_click_target(entry[1], element)
                        and self._pending_clicks_close(
                            entry[2], entry[8], now, event.event_time
                        )
                    ):
                        return
                snapshot, _ = self._latest_snapshot()
                context = self._tracker.context()
                delay = 0.25 if from_helper else 0.8
                self._pending_click_events.append(
                    (
                        action,
                        element,
                        now,
                        delay,
                        from_helper,
                        snapshot,
                        context,
                        event.scroll_container,
                        event.event_time,
                    )
                )
        if matched is not None:
            self._enrich_touch_step(matched, action, element)
            with self._step_lock:
                self._remember_click_locked(
                    action, element, now, event.event_time
                )
            return
        delay = 0.25 if from_helper else 0.8
        timer = threading.Timer(
            delay, lambda: self._flush_pending_click_events(time.monotonic())
        )
        timer.daemon = True
        timer.start()

    def _match_pending_click_to_touch(
        self,
        step: Step,
        action: str,
        now: float,
        point: tuple[int, int] | None = None,
    ) -> None:
        matched: UiElement | None = None
        matched_event_time = 0
        with self._step_lock:
            for index, entry in enumerate(list(self._pending_click_events)):
                event_action, element, moment = entry[0], entry[1], entry[2]
                if event_action != action or now - moment > 2.0:
                    continue
                if self._click_matches_touch(element, point) is False:
                    if not self._same_click_target(element, step.element):
                        self._count("click_touch_geometry_mismatch")
                        continue
                try:
                    del self._pending_click_events[index]
                except IndexError:
                    pass
                matched = element
                matched_event_time = entry[8]
                break
        if matched is not None:
            self._enrich_touch_step(step, action, matched)
            with self._step_lock:
                self._remember_click_locked(
                    action, matched, now, matched_event_time
                )

    def _flush_pending_click_events(self, now: float) -> None:
        if self._stop_event.is_set():
            return
        pending: list[
            tuple[
                str,
                UiElement,
                float,
                float,
                bool,
                UiSnapshot | None,
                ScreenContext,
                str,
                int,
            ]
        ] = []
        with self._step_lock:
            while (
                self._pending_click_events
                and now - self._pending_click_events[0][2]
                >= self._pending_click_events[0][3]
            ):
                entry = self._pending_click_events.popleft()
                pending.append(entry)
        for (
            action,
            element,
            moment,
            delay,
            from_helper,
            snapshot,
            context,
            scroll_container,
            event_time,
        ) in pending:
            if from_helper and not self._helper_click_allowed(event_time, now):
                if self._is_touch_dragging(now):
                    self._count("helper_clicks_suppressed_drag")
                else:
                    self._count("helper_clicks_without_touch")
                continue
            if action == "long_press":
                description = f"Долгое нажатие: {describe_element(element)}"
            else:
                description = f"Тап: {describe_element(element)}"
            step = Step(
                action=action,
                description=description,
                timestamp=now_local(),
                element=element,
                screen_title=context.title,
                activity=context.activity,
                fragment=context.fragment,
            )
            with self._step_lock:
                self._steps.append(step)
                self._action_events.append((id(step), moment))
                self._step_pre[id(step)] = (snapshot, context, moment)
                self._remember_click_locked(
                    action, element, moment, event_time
                )
                if from_helper:
                    self._helper_click_steps.append((step, action, moment))
                self._maybe_compact_scan_chain()
            self._queue.put((step, self._screenshot_delay))
            self._apply_pending_event_result(step)

    def _consume_helper_click_step(self, action: str, now: float) -> bool:
        with self._step_lock:
            for index in range(len(self._helper_click_steps) - 1, -1, -1):
                step, helper_action, moment = self._helper_click_steps[index]
                if now - moment > 1.5:
                    try:
                        del self._helper_click_steps[index]
                    except IndexError:
                        pass
                    continue
                if helper_action != action:
                    continue
                try:
                    del self._helper_click_steps[index]
                except IndexError:
                    pass
                return True
        return False

    def _consume_helper_scroll_step(self, now: float) -> bool:
        with self._step_lock:
            while self._helper_scroll_steps:
                step, moment = self._helper_scroll_steps[0]
                if now - moment > 1.5:
                    self._helper_scroll_steps.popleft()
                    continue
                self._helper_scroll_steps.popleft()
                return True
        return False

    @staticmethod
    def _scroll_container_of(element: UiElement | None) -> str:
        if element is None:
            return ""
        class_name = (element.class_name or "").lower()
        if not element.scrollable and not any(
            marker in class_name
            for marker in ("recyclerview", "scrollview", "listview", "viewpager")
        ):
            return ""
        if element.resource_id:
            return element.resource_id
        return (
            f"{element.class_name}|{element.left},{element.top},"
            f"{element.right},{element.bottom}"
        )

    def _open_scroll_step_locked(self) -> Step | None:
        for step in reversed(self._steps):
            if step.action in ("ui_change", "form_change"):
                continue
            if step.action in ("swipe", "multi"):
                return step
            return None
        return None

    def _scroll_step_matches(
        self,
        step: Step,
        scroll_key: str,
        target: UiElement | None,
    ) -> bool:
        if step.action not in ("swipe", "multi"):
            return False
        if target is not None and step.element is not None:
            if element_key(step.element) == element_key(target):
                return True
        if step is self._last_scroll_step:
            if not scroll_key or not self._last_scroll_container:
                return True
            if scroll_key == self._last_scroll_container:
                return True
        step_container = self._scroll_container_of(step.element)
        return bool(step_container) and step_container == scroll_key

    def _handle_scroll_event(self, event: UiEvent, now: float) -> None:
        if not self._has_real_scroll_touch(now):
            # Событие прокрутки от layout/фокуса списка после перехода —
            # не действие пользователя: без реального касания его не пишем.
            self._count("scroll_without_touch")
            return
        self._last_scroll_time = now
        element = event.to_element()
        scroll_key = event.scroll_container or element.resource_id or ""
        target = element if element.label or element.class_name else None
        with self._step_lock:
            touch_log_seen = self._touch_log_seen
            kept = []
            cancelled_by_scroll = 0
            for entry in self._pending_click_events:
                if (
                    not touch_log_seen
                    and entry[4]
                    and now - entry[2] <= 1.0
                ):
                    entry_key = entry[7]
                    if not scroll_key or not entry_key or entry_key == scroll_key:
                        cancelled_by_scroll += 1
                        continue
                kept.append(entry)
            self._pending_click_events.clear()
            self._pending_click_events.extend(kept)
            if cancelled_by_scroll:
                self._count("clicks_cancelled_by_scroll", cancelled_by_scroll)
            open_step = self._open_scroll_step_locked()
            if open_step is not None and self._scroll_step_matches(
                open_step, scroll_key, target
            ):
                self._last_scroll_step = open_step
                self._last_scroll_step_time = now
                if scroll_key:
                    self._last_scroll_container = scroll_key
                return
            self._last_scroll_step_time = now
            self._last_scroll_container = scroll_key or self._scroll_container_of(target)
        snapshot, _ = self._latest_snapshot()
        context = self._tracker.context()
        description = (
            f"Свайп: {describe_element(target)}"
            if target is not None
            else "Прокрутил экран"
        )
        step = Step(
            action="swipe",
            description=description,
            timestamp=now_local(),
            element=target,
            screen_title=context.title,
            activity=context.activity,
            fragment=context.fragment,
        )
        with self._step_lock:
            self._steps.append(step)
            self._action_events.append((id(step), now))
            self._step_pre[id(step)] = (snapshot, context, now)
            self._helper_scroll_steps.append((step, now))
            self._last_scroll_step = step
        self._queue.put((step, self._screenshot_delay))
        self._apply_pending_event_result(step)

    def _has_real_scroll_touch(self, now: float) -> bool:
        """Подтверждено ли событие прокрутки реальным касанием/свайпом."""
        if self._is_touch_dragging(now):
            return True
        return now - self._last_swipe_gesture_time <= 1.5

    def _set_event_field(self, element: UiElement, force_new: bool = False) -> None:
        self._enrich_event_element_from_snapshot(element)
        with self._step_lock:
            current = self._events_field
            base = (
                element.package,
                element.class_name,
                element.content_desc.lower(),
                element.password,
            )
            current_base = (
                (
                    current.package,
                    current.class_name,
                    current.content_desc.lower(),
                    current.password,
                )
                if current is not None
                else None
            )
            if current is not None and current_base == base:
                self._copy_field_meta(element, current)
                if not element.mode_text and current.mode_text:
                    element.mode_text = current.mode_text
            if element.is_editable and self._events_mode_text and not element.mode_text:
                element.mode_text = self._events_mode_text
            if (
                element.is_editable
                and not element.hint
                and not element.content_desc
                and looks_like_hint(element.text)
            ):
                element.hint = element.text
            if (
                element.is_editable
                and self._events_hint_text
                and not element.hint
                and not element.content_desc
                and (not element.text.strip() or looks_like_hint(element.text))
            ):
                element.hint = self._events_hint_text
            identity = (
                element.package,
                element.class_name,
                element.content_desc.lower(),
                element.password,
                element.mode_text,
            )
            current_identity = (
                (
                    current.package,
                    current.class_name,
                    current.content_desc.lower(),
                    current.password,
                    current.mode_text,
                )
                if current is not None
                else None
            )
            if force_new or current_identity != identity:
                self._events_field_seq += 1
                key = (
                    f"event|{element.package}|{element.class_name}|"
                    f"{element.content_desc}|{self._events_field_seq}"
                )
                previous_initial = (
                    self._events_field_initial_text
                    if current is not None and current_base == base
                    else ""
                )
                self._events_field = element
                self._events_field_key = key
                self._event_known_texts[key] = element.text
                self._events_field_initial_text = element.text or previous_initial
                self._ime_buffer = (
                    ""
                    if self._password_text_is_hidden(element, element.text)
                    else element.text
                )
            else:
                if current is not None and current.text:
                    element.text = current.text
                self._events_field = element
                if not self._events_field_initial_text and element.text:
                    self._events_field_initial_text = element.text

    def _enrich_event_element_from_snapshot(self, element: UiElement) -> None:
        """Дополнить событие-элемент подсказкой/режимом из последнего снимка того же экрана."""
        if not element.is_editable:
            return
        with self._snapshot_lock:
            entry = self._snapshot_history[-1] if self._snapshot_history else None
        if entry is None:
            return
        _, snapshot, snapshot_context = entry
        if snapshot_context.key != self._tracker.context().key:
            return
        candidates = [item for item in snapshot.elements if item.is_editable]
        if not candidates:
            return
        match = None
        if element.content_desc:
            match = next(
                (
                    item
                    for item in candidates
                    if item.content_desc
                    and item.content_desc.lower() == element.content_desc.lower()
                ),
                None,
            )
        if match is None:
            focused = [item for item in candidates if item.focused]
            if len(focused) == 1:
                match = focused[0]
        if match is None:
            same_class = [
                item for item in candidates if item.class_name == element.class_name
            ]
            if len(same_class) == 1:
                match = same_class[0]
        if match is None:
            return
        if not element.hint and match.hint:
            element.hint = match.hint
        if not element.content_desc and match.content_desc:
            element.content_desc = match.content_desc
        if not element.resource_id and match.resource_id:
            element.resource_id = match.resource_id
        if not element.mode_text and match.mode_text:
            element.mode_text = match.mode_text
        if not element.class_name and match.class_name:
            element.class_name = match.class_name
        element.editable = element.editable or match.editable
        element.password = element.password or match.password

    def _clear_event_field(self) -> None:
        with self._step_lock:
            self._events_field = None
            self._events_field_key = ""
            self._events_field_initial_text = ""
            self._ime_buffer = ""

    def _handle_focus_event(self, event: UiEvent) -> None:
        element = event.to_element()
        if not element.is_editable and not event.is_password:
            return
        if element.is_editable and self._events_mode_text and not element.mode_text:
            element.mode_text = self._events_mode_text
        with self._step_lock:
            field = self._events_field
        same_identity = (
            field is not None
            and field.package == element.package
            and field.class_name == element.class_name
            and field.content_desc.lower() == element.content_desc.lower()
            and field.password == element.password
            and field.mode_text == element.mode_text
        )
        same_text = field is not None and field.text == element.text
        if same_identity and same_text and (element.text or field.text):
            self._set_event_field(element, force_new=False)
        else:
            self._set_event_field(element, force_new=True)

    def _handle_text_changed_event(self, event: UiEvent) -> None:
        element = event.to_element()
        self._enrich_event_element_from_snapshot(element)
        if element.is_editable and self._events_mode_text and not element.mode_text:
            element.mode_text = self._events_mode_text
        with self._step_lock:
            field = self._events_field
            same_field = (
                field is not None
                and (not element.package or field.package == element.package)
                and (not element.class_name or field.class_name == element.class_name)
                and (
                    not element.content_desc
                    or not field.content_desc
                    or element.content_desc == field.content_desc
                )
                and (not event.is_password or field.password)
            )
            if same_field:
                if (
                    not field.hint
                    and not field.content_desc
                    and self._events_hint_text
                ):
                    field.hint = self._events_hint_text
                source_hint = self._events_field_initial_text or field.text
                if (
                    not field.hint
                    and not field.content_desc
                    and source_hint
                    and event.text
                    and source_hint != event.text
                    and not source_hint.startswith(event.text)
                    and not event.text.startswith(source_hint)
                    and not self._password_text_is_hidden(field, source_hint)
                ):
                    field.hint = source_hint
                if not self._password_text_is_hidden(field, event.text):
                    field.text = event.text
                field.password = field.password or event.is_password
                element = field
                key = self._events_field_key
            else:
                previous_field = field
                previous_initial = self._events_field_initial_text
                if (
                    previous_field is not None
                    and previous_field.package == element.package
                    and previous_field.class_name == element.class_name
                    and (
                        not element.content_desc
                        or not previous_field.content_desc
                        or element.content_desc == previous_field.content_desc
                    )
                ):
                    self._copy_field_meta(element, previous_field)
                    if not element.mode_text and previous_field.mode_text:
                        element.mode_text = previous_field.mode_text
                if (
                    not element.hint
                    and not element.content_desc
                    and self._events_hint_text
                ):
                    element.hint = self._events_hint_text
                if (
                    not element.hint
                    and not element.content_desc
                    and previous_initial
                    and event.text
                    and previous_initial != event.text
                    and not previous_initial.startswith(event.text)
                    and not event.text.startswith(previous_initial)
                    and not self._password_text_is_hidden(element, previous_initial)
                ):
                    element.hint = previous_initial
                self._events_field_seq += 1
                element.text = event.text
                key = (
                    f"event|{element.package}|{element.class_name}|"
                    f"{element.content_desc}|{self._events_field_seq}"
                )
                self._events_field = element
                self._events_field_key = key
                self._events_field_initial_text = (
                    "" if element.hint else previous_initial
                )
                self._ime_buffer = ""
                self._event_known_texts[key] = ""
            if self._password_text_is_hidden(element, event.text):
                return
            if (
                key in self._event_known_texts
                and self._event_known_texts[key] == event.text
            ):
                return
            self._event_known_texts[key] = event.text
            self._ime_buffer = event.text
            if not event.text:
                # Очистка поля приложением (например, после отправки значения)
                # не является действием пользователя и не должна создавать шаг.
                return
            last = self._steps[-1] if self._steps else None
            if (
                last is not None
                and last.action in ("tap", "long_press")
                and last.element is not None
                and last.element.is_editable
                and not last.raw_only
            ):
                self._copy_field_meta(element, last.element)
                last.raw_only = True
            self._record_input_locked(event.text, element, key)

    def _handle_ime_click_event(self, event: UiEvent) -> None:
        token = (event.text or event.content_desc or "").strip()
        if not token:
            return
        lower = token.lower()
        with self._step_lock:
            field = self._events_field
            key = self._events_field_key
            if field is None or not key:
                return
            if not (field.password or field.input_mode == "пароль"):
                return
            buffer = self._ime_buffer
            if lower in ("пробел", "space", "spacebar", "␣"):
                new_text = buffer + " "
            elif lower in ("удалить", "delete", "backspace", "стереть", "del", "⌫"):
                new_text = buffer[:-1] if buffer else ""
            elif len(token) == 1:
                new_text = buffer + token
            else:
                return
            self._ime_buffer = new_text
            self._event_known_texts[key] = new_text
            self._record_input_locked(new_text, field, key)

    def _handle_window_state_event(self, event: UiEvent, now: float) -> None:
        if (
            self._package
            and event.package
            and event.package != self._package
            and not event.package.startswith(
                ("android", "com.android", "com.google.android")
            )
        ):
            return
        self._clear_event_field()
        with self._step_lock:
            self._events_mode_text = ""
            self._events_hint_text = ""
        class_short = event.short_class
        if class_short.lower().endswith("activity"):
            activity = (
                f"{event.package}/.{class_short}"
                if event.package
                else event.class_name
            )
            self._tracker.set_activity(activity)
        if event.text:
            self._tracker.set_title(event.text)
        self._schedule_hybrid_refresh(0.35)
        if self._activity_fetcher is not None:
            threading.Thread(
                target=self._refresh_activity,
                name="ath-activity-refresh",
                daemon=True,
            ).start()
        context = self._tracker.context()
        class_lower = class_short.lower()
        if not class_lower.endswith("activity") and any(
            marker in class_lower for marker in _DIALOG_CLASS_MARKERS
        ):
            title = (event.text or "").strip()
            result = (
                f"открылся диалог «{title}»" if title else "открылся диалог"
            )
            self._set_recent_event_result(result, now)
            return
        title = (
            event.text
            or context.title
            or activity_short(context.activity)
            or class_short
        )
        if title:
            self._set_recent_event_result(f"открылся экран «{title}»", now)

    # ------------------------------------------------------------------ снимки интерфейса
    def _fetch_snapshot(self) -> UiSnapshot | None:
        helper = self._helper_client
        use_helper = helper is not None and (
            self._helper_active or self._helper_seen or self._helper_available
        )
        if use_helper:
            try:
                with self._ui_lock:
                    xml = helper.request_snapshot(timeout=3.0)
            except Exception:
                return None
        else:
            if self._ui_dump is None:
                return None
            try:
                with self._ui_lock:
                    xml = self._ui_dump(self._serial)
            except Exception:
                return None
        if not isinstance(xml, str) or not xml.strip():
            return None
        snapshot = UiSnapshot.from_xml(xml)
        if snapshot.is_empty:
            return None
        return snapshot

    def _store_snapshot(self, snapshot: UiSnapshot) -> None:
        now = time.monotonic()
        context = self._tracker.context()
        with self._snapshot_lock:
            self._ui_snapshot = snapshot
            self._ui_snapshot_time = now
            self._snapshot_history.append((now, snapshot, context))

    def _latest_snapshot(self) -> tuple[UiSnapshot | None, float]:
        with self._snapshot_lock:
            return self._ui_snapshot, self._ui_snapshot_time

    def _request_ui_refresh(self) -> None:
        if not (self._recording and self._ui_enabled and self._ui_dump is not None):
            return
        threading.Thread(
            target=self._poll_ui_once,
            name="ath-ui-refresh",
            daemon=True,
        ).start()

    def _record_action(self, step: Step, moment: float) -> None:
        with self._step_lock:
            self._action_events.append((id(step), moment))

    def _next_action_time(self, step_id: int, action_time: float) -> float | None:
        with self._step_lock:
            events = list(self._action_events)
        for index, (other_id, moment) in enumerate(events):
            if other_id == step_id and moment == action_time:
                if index + 1 < len(events):
                    return events[index + 1][1]
                return None
        times = [
            moment
            for other_id, moment in events
            if other_id != step_id and moment > action_time
        ]
        return min(times) if times else None

    def _history_snapshot(
        self, start: float, deadline: float | None
    ) -> tuple[float, UiSnapshot, ScreenContext] | None:
        with self._snapshot_lock:
            candidates = [
                entry
                for entry in self._snapshot_history
                if entry[0] > start
                and (deadline is None or entry[0] <= deadline)
            ]
        if not candidates:
            return None
        return max(candidates, key=lambda entry: entry[0])

    def _refresh_activity(self) -> None:
        fetcher = self._activity_fetcher
        if fetcher is None:
            return
        try:
            try:
                activity = fetcher(self._serial, self._package)
            except TypeError:
                activity = fetcher(self._serial)
        except Exception:
            return
        if isinstance(activity, str) and activity:
            self._tracker.set_activity(activity)

    def _context_kwargs(self) -> dict:
        context = self._tracker.context()
        return {
            "screen_title": context.title,
            "activity": context.activity,
            "fragment": context.fragment,
        }

    def _is_keyboard_gesture(self, gesture: Gesture, snapshot: UiSnapshot) -> bool:
        action = gesture.action
        if action in ("tap", "long_press"):
            if gesture.start is None:
                return False
            x, y = gesture.start
            element = snapshot.find_at(x, y)
            return self._looks_like_keyboard_tap(snapshot, x, y, element)
        if action in ("swipe", "multi"):
            if gesture.start is None:
                return False
            x, y = gesture.start
            element = snapshot.find_at(x, y)
            return self._looks_like_keyboard_tap(snapshot, x, y, element)
        return False

    def _ui_loop(self, delay_first: bool = False, stop_event: threading.Event | None = None) -> None:
        stop = stop_event or self._ui_stop
        if delay_first and stop.wait(self._ui_poll_interval):
            return
        while not stop.is_set():
            self._poll_ui_once()
            interval = self._ui_poll_interval
            if self._ui_failures >= 3:
                interval = max(interval, 2.0)
            if interval <= 0:
                # Опрос идёт сразу после предыдущего dump. Небольшая уступка
                # планировщику нужна только чтобы не выжигать CPU.
                time.sleep(0.005)
                continue
            if stop.wait(interval):
                break

    def _poll_ui_once(self) -> None:
        snapshot = self._fetch_snapshot()
        if snapshot is not None:
            self._ui_failures = 0
            previous, _ = self._latest_snapshot()
            if previous is None or not self._snapshots_equal(previous, snapshot):
                with self._snapshot_lock:
                    previous_entry = (
                        self._snapshot_history[-1]
                        if self._snapshot_history
                        else None
                    )
                self._tracker.update_from_ui(snapshot, self._display)
                self._store_snapshot(snapshot)
                if previous_entry is not None:
                    self._record_ui_diff(previous_entry, snapshot)
                self._process_snapshot_for_input(snapshot, time.monotonic())
        else:
            self._ui_failures += 1
        now = time.monotonic()
        if (
            self._activity_fetcher is not None
            and now - self._last_activity_poll >= self._activity_poll_interval
        ):
            self._last_activity_poll = now
            self._refresh_activity()

    @staticmethod
    def _snapshot_signature(snapshot: UiSnapshot) -> tuple:
        return tuple(
            (
                element.package,
                element.class_name,
                element.resource_id,
                element.text,
                element.content_desc,
                element.hint,
                element.bounds,
                element.clickable,
                element.long_clickable,
                element.scrollable,
                element.focusable,
                element.enabled,
                element.focused,
                element.checked,
                element.checkable,
                element.selected,
                element.password,
                element.editable,
                element.mode_text,
            )
            for element in snapshot.elements
        )

    def _snapshots_equal(self, first: UiSnapshot, second: UiSnapshot) -> bool:
        return self._snapshot_signature(first) == self._snapshot_signature(second)

    def _record_ui_diff(
        self,
        previous_entry: tuple[float, UiSnapshot, ScreenContext],
        snapshot: UiSnapshot,
        force_attach: bool = False,
    ) -> None:
        _, pre_snapshot, pre_context = previous_entry
        details = describe_ui_changes(
            pre_snapshot,
            snapshot,
            pre_context,
            self._tracker.context(),
        )
        if not details:
            return
        result = "; ".join(details)
        now = time.monotonic()
        with self._step_lock:
            if self._pending_click_events:
                # Действие ещё не оформлено как шаг; результат подхватит его анализ.
                self._count("ui_diff_deferred")
                return
            if now - self._last_scroll_time <= 0.6:
                # Изменения содержимого при прокрутке не являются отдельными шагами.
                return
            action_events = list(self._action_events)
            if action_events and (
                force_attach or now - action_events[-1][1] <= 2.0
            ):
                step_id = action_events[-1][0]
                target = next(
                    (step for step in self._steps if id(step) == step_id),
                    None,
                )
                target = self._result_target_locked(target)
                if target is not None:
                    if target.action in _RESULT_ACTIONS:
                        target.result = merge_result_text(target.result, result)
                        return
                    if (target.result or "").strip().lower() == result.lower():
                        return
                return
            significant_prefixes = (
                "открылся экран",
                "открылся фрагмент",
                "открылась активность",
                "открылся диалог",
                "появилось сообщение",
            )
            significant = any(
                detail.startswith(significant_prefixes) for detail in details
            )
            if not significant:
                return
            description = result[:1].upper() + result[1:]
            last = self._steps[-1] if self._steps else None
            if (
                last is not None
                and last.action == "ui_change"
                and last.description == description
            ):
                return
            if last is not None and (last.result or "").strip().lower() == result.lower():
                return
        context = self._tracker.context()
        transition_only = all(
            detail.startswith(
                (
                    "открылся экран",
                    "открылся фрагмент",
                    "открылась активность",
                )
            )
            for detail in details
        )
        step = Step(
            action="ui_change",
            description=description,
            timestamp=now_local(),
            raw_only=transition_only,
            screen_title=context.title,
            activity=context.activity,
            fragment=context.fragment,
        )
        with self._step_lock:
            self._steps.append(step)
        self._queue.put((step, self._screenshot_delay))

    def _process_snapshot_for_input(self, snapshot: UiSnapshot, moment: float) -> None:
        if not self._recording or self._stop_event.is_set():
            return
        editable = snapshot.editable_elements()
        entries: dict[str, UiElement] = {}
        for element in editable:
            entries[ui_field_key(element)] = element
        with self._step_lock:
            if moment < self._last_input_check:
                return
            self._last_input_check = moment
            if not self._inputs_initialized:
                self._known_texts = {key: element.text for key, element in entries.items()}
                self._inputs_initialized = True
                return
            for key, element in entries.items():
                if key not in self._known_texts:
                    continue
                if element.text != self._known_texts[key]:
                    if not self._password_text_is_hidden(element, element.text):
                        self._record_input_locked(element.text, element, key)
            self._known_texts = {key: element.text for key, element in entries.items()}

    @staticmethod
    def _password_text_is_hidden(element: UiElement, text: str) -> bool:
        """UI-иерархия может отдавать пароль пустым или точками — это не значение."""
        stripped = (text or "").strip()
        mask_chars = "•●·*▪■◦✱"
        is_password = element.password or element.input_mode == "пароль"
        if not stripped:
            return is_password
        if is_password and any(char in mask_chars for char in stripped):
            return True
        return all(char in mask_chars for char in stripped)

    @staticmethod
    def _copy_field_meta(target: UiElement, source: UiElement | None) -> None:
        """Дополнить поле подсказкой/идентификатором из предыдущего тапа по нему."""
        if source is None or not source.is_editable:
            return
        if not target.hint and source.hint:
            target.hint = source.hint
        if not target.content_desc and source.content_desc:
            target.content_desc = source.content_desc
        if not target.resource_id and source.resource_id:
            target.resource_id = source.resource_id
        target.password = target.password or source.password

    @staticmethod
    def _can_merge_input(last: Step, field_key: str) -> bool:
        if last.action != "input":
            return False
        if field_key and last.input_field and field_key != last.input_field:
            return False
        return True

    def _inputs_compatible(
        self,
        candidate: Step,
        field_key: str,
        element: UiElement | None,
        text: str,
    ) -> bool:
        if self._can_merge_input(candidate, field_key):
            return True
        if not self._same_field_elements(candidate.element, element):
            return False
        old_text = candidate.input_text or ""
        if old_text and text and (text.startswith(old_text) or old_text.startswith(text)):
            return True
        return False

    def _queue_input_screenshot_locked(self, step: Step) -> None:
        step_id = id(step)
        if step_id in self._pending_shot_ids:
            return
        self._pending_shot_ids.add(step_id)
        self._queue.put((step, self._screenshot_delay))

    def _record_input_locked(self, text: str, element: UiElement | None, field_key: str) -> Step | None:
        if not text:
            # Пустое значение — это очистка поля, обычно программная. Шаг
            # «Очистил поле» не записываем и не затираем введённое значение.
            return None
        last = self._steps[-1] if self._steps else None
        if (
            last is not None
            and last.action in ("tap", "long_press")
            and last.element is not None
            and last.element.is_editable
            and not last.raw_only
            and (not field_key or ui_field_key(last.element) == field_key)
        ):
            # Тап по полю перед вводом склеиваем с вводом: в сырых шагах
            # он остаётся, в пользовательских будет только «В поле ... ввел ...».
            if element is None:
                element = replace(last.element)
            else:
                self._copy_field_meta(element, last.element)
                self._capture_hint_from_text(element, last.element, text)
            last.raw_only = True
        merge_target: Step | None = None
        if last is not None:
            if last.action == "input" and self._inputs_compatible(
                last, field_key, element, text
            ):
                merge_target = last
            elif (
                last.action in ("tap", "long_press")
                and last.raw_only
                and last.element is not None
                and last.element.is_editable
            ):
                # Повторный тап по тому же полю не должен разрывать ввод:
                # ищем предыдущий пользовательский шаг ввода этого поля.
                for candidate in reversed(self._steps[:-1]):
                    if candidate.raw_only:
                        continue
                    if candidate.action == "input" and self._inputs_compatible(
                        candidate,
                        field_key,
                        element if element is not None else last.element,
                        text,
                    ):
                        merge_target = candidate
                    break
        if merge_target is not None:
            if element is not None:
                merge_target.element = element
            if field_key:
                merge_target.input_field = field_key
            merge_target.input_text = text
            merge_target.timestamp = now_local()
            merge_target.description = input_description(merge_target.element, text)
            self._queue_input_screenshot_locked(merge_target)
            return merge_target
        if text:
            late_target = self._find_late_input_merge(field_key, element, text)
            if late_target is not None:
                if element is not None:
                    late_target.element = element
                late_target.input_text = text
                late_target.description = input_description(late_target.element, text)
                self._queue_input_screenshot_locked(late_target)
                return late_target
        if not text and element is None and not field_key:
            return None
        context = self._tracker.context()
        action_time = time.monotonic()
        step = Step(
            action="input",
            description=input_description(element, text),
            timestamp=now_local(),
            element=element,
            input_text=text,
            input_field=field_key or "",
            screen_title=context.title,
            activity=context.activity,
            fragment=context.fragment,
        )
        self._steps.append(step)
        self._action_events.append((id(step), action_time))
        self._queue_input_screenshot_locked(step)
        self._apply_pending_event_result(step)
        return step

    @classmethod
    def _capture_hint_from_text(
        cls, element: UiElement, source: UiElement | None, text: str
    ) -> None:
        """Если до ввода в поле отображалась подсказка — сохранить её как hint."""
        if element.hint or element.content_desc or source is None:
            return
        if not source.is_editable:
            return
        old_text = (source.text or "").strip()
        new_text = (text or "").strip()
        if not old_text or not new_text or old_text == new_text:
            return
        if old_text.startswith(new_text) or new_text.startswith(old_text):
            return
        if cls._password_text_is_hidden(source, old_text):
            return
        element.hint = old_text

    @staticmethod
    def _same_field_elements(first: UiElement | None, second: UiElement | None) -> bool:
        if first is None or second is None:
            return False
        if (
            first.package != second.package
            or first.class_name != second.class_name
            or first.content_desc.lower() != second.content_desc.lower()
            or first.password != second.password
        ):
            return False
        if first.hint and second.hint and first.hint != second.hint:
            return False
        if first.mode_text and second.mode_text and first.mode_text != second.mode_text:
            return False
        return True

    def _find_late_input_merge(
        self,
        field_key: str,
        element: UiElement | None,
        text: str,
    ) -> Step | None:
        """Найти предыдущий шаг того же поля, если текст пришёл с опозданием.

        Например, IME присылает финальное значение поля уже после нажатия
        кнопки «INPUT». Такой текст дописывается в предыдущий шаг ввода,
        чтобы порядок действий оставался правильным.
        """
        now = now_local()
        non_input_seen = 0
        for candidate in reversed(self._steps):
            if candidate.raw_only:
                continue
            if candidate.action == "input":
                key_compatible = self._can_merge_input(candidate, field_key)
                same_elements = self._same_field_elements(candidate.element, element)
                old_text = candidate.input_text or ""
                extends = bool(
                    old_text and len(text) > len(old_text) and text.startswith(old_text)
                )
                compatible = key_compatible or same_elements
                if not compatible:
                    return None
                elapsed = (now - candidate.timestamp).total_seconds()
                if non_input_seen == 0:
                    # Пауза при вводе в то же поле может быть любой длительности.
                    if not (key_compatible or extends):
                        return None
                else:
                    if not extends or elapsed < 0 or elapsed > 2.5:
                        return None
                return candidate
            non_input_seen += 1
            if non_input_seen > 1:
                return None
            elapsed = (now - candidate.timestamp).total_seconds()
            if elapsed < 0 or elapsed > 2.5:
                return None
        return None

    # ------------------------------------------------------------------ определение элементов
    def _is_keyboard_element(self, element: UiElement) -> bool:
        package = (element.package or "").lower()
        if self._package and package and package == self._package.lower():
            return False
        if any(marker in package for marker in _KEYBOARD_PACKAGE_MARKERS):
            return True
        class_name = (element.class_name or "").lower()
        if "keyboard" in class_name or "inputmethodservice" in class_name:
            return True
        return False

    def _looks_like_keyboard_tap(self, snapshot: UiSnapshot, x: int, y: int, element: UiElement | None) -> bool:
        if element is not None and self._is_keyboard_element(element):
            return True
        focused = snapshot.focused_editable()
        if focused is None:
            return False
        # Клавиатура обычно занимает нижнюю часть экрана. Если под пальцем
        # нет интерактивного элемента приложения — это нажатие по клавише.
        if y < self._display.height * 0.55:
            return False
        if element is None:
            return True
        return not element.clickable and not element.is_editable

    @staticmethod
    def _duration_text(duration: float) -> str:
        return f"{duration:.1f}".replace(".", ",")

    def _describe_gesture(
        self, gesture: Gesture, snapshot: UiSnapshot
    ) -> tuple[str, UiElement] | None:
        """Описание касания по элементу интерфейса или ``None``, если его нет."""
        action = gesture.action
        if action in ("tap", "long_press"):
            if gesture.start is None:
                return None
            x, y = gesture.start
            element = snapshot.find_at(x, y)
            if self._looks_like_keyboard_tap(snapshot, x, y, element):
                return None
            if element is None:
                # Касание без элемента интерфейса не несёт смысловой нагрузки —
                # координатный шаг не записываем.
                return None
            if (
                element.is_editable
                and not element.hint
                and not element.content_desc
                and looks_like_hint(element.text)
            ):
                element.hint = element.text
            if action == "tap":
                description = f"Тап: {describe_element(element)}"
            else:
                description = f"Долгое нажатие: {describe_element(element)}"
                if gesture.duration > 0:
                    description += f", {self._duration_text(gesture.duration)} с"
            return description, element

        if action == "swipe":
            if gesture.start is None or gesture.end is None:
                return None
            start_x, start_y = gesture.start
            end_x, end_y = gesture.end
            start_element = snapshot.find_at(start_x, start_y)
            end_element = snapshot.find_at(end_x, end_y)
            if self._looks_like_keyboard_tap(snapshot, start_x, start_y, start_element):
                return None
            scrollable = snapshot.find_scrollable_containing(start_x, start_y, end_x, end_y)
            element: UiElement | None = None
            if scrollable is not None:
                element = scrollable
                description = f"Свайп (прокрутка): {describe_element(scrollable)}"
            elif start_element is not None and end_element is not None:
                element = start_element
                if element_key(start_element) == element_key(end_element):
                    description = f"Свайп: {describe_element(start_element)}"
                else:
                    description = (
                        f"Свайп: {describe_element(start_element)} → "
                        f"{describe_element(end_element)}"
                    )
            elif start_element is not None:
                element = start_element
                description = f"Свайп: {describe_element(start_element)}"
            elif end_element is not None:
                element = end_element
                description = f"Свайп до: {describe_element(end_element)}"
            else:
                return None
            return description, element

        if action == "multi":
            if gesture.start is None:
                return None
            element = snapshot.find_at(*gesture.start)
            if element is not None and self._looks_like_keyboard_tap(
                snapshot, gesture.start[0], gesture.start[1], element
            ):
                return None
            if element is None:
                return None
            word = plural_ru(gesture.fingers, "палец", "пальца", "пальцев")
            description = (
                f"Мультитач ({gesture.fingers} {word}): {describe_element(element)}"
            )
            return description, element
        return None

    # ------------------------------------------------------------------ потоки
    def _analyze_step_result(
        self,
        step: Step,
        pre_snapshot: UiSnapshot | None,
        pre_context: ScreenContext,
        action_time: float,
    ) -> None:
        if self._stop_event.is_set():
            return
        with self._step_lock:
            step = self._result_target_locked(step) or step
        if (
            step.action == "swipe"
            and step.element is not None
            and step.element.scrollable
        ):
            # Прокрутка меняет видимые элементы списка, но это не результат шага.
            return
        deadline = self._next_action_time(id(step), action_time)
        entry = self._history_snapshot(action_time, deadline)
        if entry is None:
            if deadline is not None:
                # Следующее действие уже произошло, а снимок после текущего
                # не успел появиться. Приписывать изменение экрана этому шагу
                # было бы ошибкой.
                self._count("results_without_post_snapshot")
                return
            if not (self._ui_enabled and self._ui_dump is not None):
                return
            fetched = self._fetch_snapshot()
            if fetched is None:
                return
            self._tracker.update_from_ui(fetched, self._display)
            self._store_snapshot(fetched)
            self._process_snapshot_for_input(fetched, time.monotonic())
            if self._next_action_time(id(step), action_time) is not None:
                self._count("results_without_post_snapshot")
                return
            entry = self._history_snapshot(action_time, None)
            if entry is None:
                return
        _, post_snapshot, post_context = entry
        if post_snapshot is None:
            return
        result = describe_ui_change(
            pre_snapshot, post_snapshot, pre_context, post_context
        )
        if result:
            with self._step_lock:
                step.result = merge_result_text(step.result, result)

    def _read_loop(self) -> None:
        try:
            stream = self._proc.stdout
            if stream is None:
                raise RuntimeError("Поток событий недоступен.")
            for raw_line in stream:
                if self._stop_event.is_set():
                    break
                line = raw_line.strip()
                if not line:
                    continue
                gestures = self._parser.feed(line)
                if gestures:
                    for gesture in gestures:
                        self._append_gesture(gesture)
                else:
                    lower = line.lower()
                    if any(marker in lower for marker in _ERROR_MARKERS):
                        self._diagnostic = line
        except Exception as exc:  # pragma: no cover - защита от неожиданного обрыва
            if not self._stop_event.is_set():
                self._error = f"Ошибка чтения событий getevent: {exc}"
        finally:
            stopped_by_user = self._stop_event.is_set()
            self._recording = False
            if not stopped_by_user and not self._error:
                if self._diagnostic:
                    self._error = f"Поток событий getevent завершился: {self._diagnostic}"
                else:
                    self._error = "Поток событий getevent завершился неожиданно. Проверьте подключение эмулятора."

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is self._SENTINEL:
                    return
                step, delay = item
                if self._closing:
                    continue
                if delay > 0 and self._closing_event.wait(delay):
                    continue
                if self._closing:
                    continue
                with self._step_lock:
                    pre = self._step_pre.pop(id(step), None)
                with self._step_lock:
                    self._pending_shot_ids.discard(id(step))
                if pre is not None and not self._closing:
                    self._analyze_step_result(step, pre[0], pre[1], pre[2])
            finally:
                self._queue.task_done()
