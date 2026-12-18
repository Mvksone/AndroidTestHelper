"""Тесты запуска фоновых потоков adb."""

from __future__ import annotations

import unittest

from android_test_helper.adb_client import AdbClient


class AdbClientStreamTests(unittest.TestCase):
    def test_getevent_forces_pty_for_line_buffering(self) -> None:
        captured: dict[str, object] = {}

        def factory(command, **kwargs):
            captured["command"] = command
            captured["kwargs"] = kwargs
            return object()

        client = AdbClient("adb.exe", popen_factory=factory)
        client.start_getevent("emulator-5554")
        self.assertEqual(
            captured["command"],
            [
                "adb.exe",
                "-s",
                "emulator-5554",
                "shell",
                "-t",
                "-t",
                "getevent",
                "-lt",
            ],
        )


if __name__ == "__main__":
    unittest.main()
