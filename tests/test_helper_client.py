"""Тесты клиента APK-помощника."""

from __future__ import annotations

import json
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from android_test_helper.helper_client import (
    HelperClient,
    find_helper_apk,
    parse_helper_event,
)


def wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


class ParseHelperEventTests(unittest.TestCase):
    def test_parses_node_fields(self) -> None:
        event = parse_helper_event(
            {
                "type": "event",
                "event": "TYPE_VIEW_CLICKED",
                "eventTime": 123,
                "package": "ru.axelot.wmsx5",
                "class": "android.widget.Button",
                "text": "Войти",
                "contentDescription": "Кнопка входа",
                "resourceId": "ru.axelot.wmsx5:id/connect_button",
                "bounds": [8, 572, 472, 612],
                "windowId": 7,
                "clickable": True,
                "enabled": True,
                "focused": False,
                "editable": False,
                "password": False,
            }
        )
        self.assertIsNotNone(event)
        assert event is not None
        self.assertEqual(event.event_type, "TYPE_VIEW_CLICKED")
        self.assertEqual(event.event_time, 123)
        self.assertEqual(event.package, "ru.axelot.wmsx5")
        self.assertEqual(event.text, "Войти")
        self.assertEqual(event.resource_id, "ru.axelot.wmsx5:id/connect_button")
        self.assertEqual(event.bounds, (8, 572, 472, 612))
        self.assertEqual(event.window_id, 7)
        self.assertTrue(event.clickable)
        element = event.to_element()
        self.assertEqual(element.resource_id, "ru.axelot.wmsx5:id/connect_button")
        self.assertEqual(element.text, "Войти")
        self.assertTrue(element.clickable)

    def test_ignores_non_event(self) -> None:
        self.assertIsNone(parse_helper_event({"type": "hello"}))

    def test_text_changed_event_is_editable(self) -> None:
        event = parse_helper_event(
            {
                "type": "event",
                "event": "TYPE_VIEW_TEXT_CHANGED",
                "package": "ru.axelot.wmsx5",
                "text": "p",
                "password": True,
            }
        )
        self.assertIsNotNone(event)
        assert event is not None
        self.assertTrue(event.editable)
        self.assertTrue(event.is_password)
        element = event.to_element()
        self.assertTrue(element.is_editable)


class HelperClientTests(unittest.TestCase):
    def test_receives_event_and_snapshot_over_socket(self) -> None:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        stop_server = threading.Event()

        def serve() -> None:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                conn.sendall(
                    (json.dumps({"type": "hello", "protocol": 1}) + "\n").encode()
                )
                conn.sendall(
                    (
                        json.dumps(
                            {
                                "type": "event",
                                "event": "TYPE_VIEW_CLICKED",
                                "package": "com.example.app",
                                "resourceId": "com.example.app:id/go",
                                "text": "Готово",
                                "bounds": [1, 2, 3, 4],
                            }
                        )
                        + "\n"
                    ).encode()
                )
                buffer = b""
                conn.settimeout(0.2)
                while not stop_server.is_set():
                    try:
                        chunk = conn.recv(4096)
                    except socket.timeout:
                        continue
                    if not chunk:
                        break
                    buffer += chunk
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        command = json.loads(line.decode())
                        if command.get("type") == "dump":
                            response = {
                                "type": "snapshot",
                                "id": command.get("id"),
                                "xml": "<hierarchy rotation=\"0\"></hierarchy>",
                            }
                            conn.sendall((json.dumps(response) + "\n").encode())

        server_thread = threading.Thread(target=serve, daemon=True)
        server_thread.start()

        def fake_run(*args, **kwargs):
            return subprocess.CompletedProcess(args=[], returncode=0, stdout=b"", stderr=b"")

        events = []
        states = []
        client = HelperClient(
            "adb",
            "emulator-5554",
            port=port,
            retry_interval=0.1,
            run_factory=fake_run,
        )
        try:
            client.start(events.append, states.append)
            self.assertTrue(wait_until(lambda: client.connected))
            self.assertTrue(wait_until(lambda: len(events) == 1))
            self.assertEqual(events[0].resource_id, "com.example.app:id/go")
            xml = client.request_snapshot(timeout=2.0)
            self.assertIn("<hierarchy", xml or "")
            self.assertEqual(states[0], True)
            client.stop()
            self.assertFalse(client.connected)
            self.assertEqual(states[-1], False)
        finally:
            stop_server.set()
            try:
                server.close()
            except OSError:
                pass


class FindHelperApkTests(unittest.TestCase):
    def test_prefers_prebuilt_apk(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_apk_") as tmp:
            root = Path(tmp)
            prebuilt = root / "android_helper" / "prebuilt"
            prebuilt.mkdir(parents=True)
            apk = prebuilt / "AthAccessibilityHelper-1.0.apk"
            apk.write_bytes(b"apk")
            build_dir = root / "android_helper" / "build" / "outputs" / "apk" / "debug"
            build_dir.mkdir(parents=True)
            (build_dir / "AthAccessibilityHelper-debug.apk").write_bytes(b"apk")
            self.assertEqual(find_helper_apk(root), apk)

    def test_falls_back_to_build_output(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_apk_") as tmp:
            root = Path(tmp)
            build_dir = root / "android_helper" / "build" / "outputs" / "apk" / "debug"
            build_dir.mkdir(parents=True)
            apk = build_dir / "AthAccessibilityHelper-debug.apk"
            apk.write_bytes(b"apk")
            self.assertEqual(find_helper_apk(root), apk)

    def test_ignores_other_apk_files(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_apk_") as tmp:
            root = Path(tmp)
            prebuilt = root / "android_helper" / "prebuilt"
            prebuilt.mkdir(parents=True)
            (prebuilt / "SomeOtherApp.apk").write_bytes(b"apk")
            self.assertIsNone(find_helper_apk(root))


if __name__ == "__main__":
    unittest.main()
