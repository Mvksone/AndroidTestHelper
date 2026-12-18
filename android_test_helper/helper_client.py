"""Клиент отдельного APK-помощника (AccessibilityService).

Помощник слушает только localhost:47654. Настольная программа пробрасывает
этот порт через ``adb forward`` и читает события построчно в JSON.
"""

from __future__ import annotations

import json
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from .ui_events import UiEvent
from .utils import hidden_subprocess_kwargs

HELPER_PORT = 47654
HELPER_PROTOCOL = 1
HELPER_PACKAGE = "ru.axelot.athhelper"
HELPER_SERVICE = f"{HELPER_PACKAGE}/{HELPER_PACKAGE}.AthAccessibilityService"


def find_helper_apk(root: str | Path | None = None) -> Path | None:
    """Найти APK помощника в репозитории или в результате Gradle-сборки."""
    base = Path(root) if root is not None else Path(__file__).resolve().parent.parent
    prebuilt = base / "android_helper" / "prebuilt"
    candidates: list[Path] = []
    if prebuilt.is_dir():
        candidates.extend(
            path
            for path in prebuilt.glob("AthAccessibilityHelper*.apk")
            if path.is_file()
        )
    if not candidates:
        outputs = base / "android_helper" / "build" / "outputs" / "apk"
        for variant in ("release", "debug"):
            folder = outputs / variant
            if folder.is_dir():
                candidates.extend(
                    path
                    for path in folder.glob("AthAccessibilityHelper*.apk")
                    if path.is_file()
                )
    if not candidates:
        return None
    return max(candidates, key=lambda path: (path.stat().st_mtime, path.name))


def _clean_text(value: Any) -> str:
    text = "" if value is None else str(value)
    text = text.strip()
    if not text or text.lower() == "null":
        return ""
    return " ".join(text.split())


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    return default


def parse_helper_event(payload: Mapping[str, Any]) -> UiEvent | None:
    """Превратить JSON-объект помощника в событие интерфейса."""
    if not isinstance(payload, Mapping) or payload.get("type") != "event":
        return None
    bounds_raw = payload.get("bounds") or (0, 0, 0, 0)
    try:
        values = [int(value) for value in list(bounds_raw)[:4]]
    except (TypeError, ValueError):
        values = []
    if len(values) != 4:
        values = [0, 0, 0, 0]
    try:
        event_time = int(payload.get("eventTime") or 0)
    except (TypeError, ValueError):
        event_time = 0
    try:
        window_id = int(payload.get("windowId") or 0)
    except (TypeError, ValueError):
        window_id = 0
    event_type = _clean_text(payload.get("event"))
    return UiEvent(
        event_type=event_type,
        event_time=event_time,
        package=_clean_text(payload.get("package")),
        class_name=_clean_text(payload.get("class")),
        text=_clean_text(payload.get("text")),
        content_desc=_clean_text(payload.get("contentDescription")),
        is_password=_as_bool(payload.get("password")),
        enabled=_as_bool(payload.get("enabled"), True),
        resource_id=_clean_text(payload.get("resourceId")),
        bounds=(values[0], values[1], values[2], values[3]),
        clickable=_as_bool(payload.get("clickable")),
        editable=_as_bool(payload.get("editable"))
        or event_type == "TYPE_VIEW_TEXT_CHANGED",
        focused=_as_bool(payload.get("focused")),
        checked=_as_bool(payload.get("checked")),
        selected=_as_bool(payload.get("selected")),
        scrollable=_as_bool(payload.get("scrollable")),
        window_id=window_id,
        scroll_container=_clean_text(payload.get("scrollContainer")),
    )


class HelperClient:
    """Фоновое подключение к APK-помощнику с переподключением."""

    def __init__(
        self,
        adb_path: str,
        serial: str,
        port: int = HELPER_PORT,
        retry_interval: float = 2.0,
        popen_factory=subprocess.Popen,
        run_factory=subprocess.run,
    ) -> None:
        self.adb_path = str(adb_path or "")
        self.serial = str(serial or "")
        self.port = int(port)
        self.retry_interval = max(0.2, float(retry_interval))
        self._popen_factory = popen_factory
        self._run_factory = run_factory
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._socket: socket.socket | None = None
        self._lock = threading.Lock()
        self._connected = False
        self._on_event: Callable[[UiEvent], None] | None = None
        self._on_state: Callable[[bool], None] | None = None
        self._snapshot_cond = threading.Condition()
        self._pending_snapshots: dict[int, str | None] = {}
        self._next_snapshot_id = 0
        self._write_lock = threading.Lock()

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._connected

    def start(
        self,
        on_event: Callable[[UiEvent], None],
        on_state: Callable[[bool], None] | None = None,
    ) -> None:
        if not self.adb_path:
            return
        thread = self._thread
        if thread is not None and thread.is_alive():
            return
        self._on_event = on_event
        self._on_state = on_state
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="ath-helper-client",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        sock = self._socket
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            if thread.is_alive():
                thread.join(timeout=3.0)
        self._thread = None
        self._fail_pending_snapshots()
        self._remove_forward()
        self._set_state(False)

    def is_service_enabled(self) -> bool:
        """Проверить, включена ли служба помощника в настройках Android."""
        try:
            completed = self._run_factory(
                self._adb_command(
                    ["shell", "settings", "get", "secure", "enabled_accessibility_services"]
                ),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=8,
                **hidden_subprocess_kwargs(),
            )
        except (OSError, subprocess.SubprocessError):
            return False
        output = completed.stdout or b""
        if isinstance(output, bytes):
            text = output.decode("utf-8", errors="replace")
        else:
            text = str(output)
        return HELPER_PACKAGE in text

    def request_snapshot(self, timeout: float = 3.0) -> str | None:
        """Запросить у помощника XML текущей иерархии интерфейса."""
        if not self.connected:
            return None
        with self._snapshot_cond:
            self._next_snapshot_id += 1
            request_id = self._next_snapshot_id
        sock = self._socket
        if sock is None:
            return None
        line = json.dumps({"type": "dump", "id": request_id}) + "\n"
        try:
            with self._write_lock:
                sock.sendall(line.encode("utf-8"))
        except OSError:
            return None
        deadline = time.monotonic() + max(0.1, timeout)
        with self._snapshot_cond:
            while request_id not in self._pending_snapshots:
                if self._stop_event.is_set():
                    self._pending_snapshots.pop(request_id, None)
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._pending_snapshots.pop(request_id, None)
                    return None
                self._snapshot_cond.wait(remaining)
            return self._pending_snapshots.pop(request_id)

    def _adb_command(self, args: list[str]) -> list[str]:
        command = [self.adb_path]
        if self.serial:
            command.extend(["-s", self.serial])
        command.extend(args)
        return command

    def _run_adb(self, args: list[str]) -> None:
        try:
            self._run_factory(
                self._adb_command(args),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=8,
                **hidden_subprocess_kwargs(),
            )
        except (OSError, subprocess.SubprocessError):
            pass

    def _ensure_forward(self) -> None:
        self._run_adb(["forward", f"tcp:{self.port}", f"tcp:{self.port}"])

    def _remove_forward(self) -> None:
        self._run_adb(["forward", "--remove", f"tcp:{self.port}"])

    def _run(self) -> None:
        while not self._stop_event.is_set():
            self._ensure_forward()
            try:
                sock = socket.create_connection(
                    ("127.0.0.1", self.port),
                    timeout=1.5,
                )
            except OSError:
                self._set_state(False)
                self._stop_event.wait(self.retry_interval)
                continue
            self._socket = sock
            try:
                sock.settimeout(0.5)
                self._read_loop(sock)
            finally:
                try:
                    sock.close()
                except OSError:
                    pass
                if self._socket is sock:
                    self._socket = None
                self._fail_pending_snapshots()
                self._set_state(False)
            if not self._stop_event.is_set():
                self._stop_event.wait(self.retry_interval)

    def _read_loop(self, sock: socket.socket) -> None:
        buffer = b""
        while not self._stop_event.is_set():
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                return
            if not chunk:
                return
            buffer += chunk
            if len(buffer) > 4_000_000:
                buffer = b""
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                if line.strip():
                    self._handle_line(line)

    def _handle_line(self, line: bytes) -> None:
        try:
            payload = json.loads(line.decode("utf-8", errors="replace"))
        except (ValueError, TypeError):
            return
        if not isinstance(payload, Mapping):
            return
        if payload.get("type") == "hello":
            self._set_state(True)
            return
        if payload.get("type") == "snapshot":
            try:
                request_id = int(payload.get("id") or 0)
            except (TypeError, ValueError):
                return
            xml = payload.get("xml")
            with self._snapshot_cond:
                self._pending_snapshots[request_id] = xml if isinstance(xml, str) else None
                self._snapshot_cond.notify_all()
            return
        event = parse_helper_event(payload)
        if event is None:
            return
        callback = self._on_event
        if callback is None:
            return
        try:
            callback(event)
        except Exception:
            pass

    def _set_state(self, connected: bool) -> None:
        changed = False
        with self._lock:
            if self._connected != connected:
                self._connected = connected
                changed = True
        if not changed:
            return
        callback = self._on_state
        if callback is not None:
            try:
                callback(connected)
            except Exception:
                pass

    def _fail_pending_snapshots(self) -> None:
        with self._snapshot_cond:
            for request_id in list(self._pending_snapshots):
                self._pending_snapshots[request_id] = None
            self._snapshot_cond.notify_all()
