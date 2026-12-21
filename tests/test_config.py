"""Тесты сохранения настроек и поиска adb."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from android_test_helper.config import (
    AppConfig,
    _android_studio_sdk_roots,
    find_adb,
    load_config,
    resolve_adb,
    save_config,
)


class ConfigTests(unittest.TestCase):
    def test_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "settings.json"
            original = AppConfig(
                adb_path="C:/Android/Sdk/platform-tools/adb.exe",
                device_serial="emulator-5554",
                package_name="com.example.app",
                project_path="C:/repo",
                export_dir="C:/reports",
                platform_version="8.3.27.1859",
                configuration="УТ 11.5",
                ib_type="Клиент-серверная",
                login_password="admin/admin",
                dt_path="C:/DT",
            )
            save_config(original, path)
            self.assertTrue(path.is_file())
            self.assertEqual(load_config(path), original)

    def test_missing_file_returns_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing.json"
            self.assertEqual(load_config(path), AppConfig())

    def test_broken_json_returns_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text("{not json", encoding="utf-8")
            self.assertEqual(load_config(path), AppConfig())

    def test_unknown_fields_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text('{"adb_path": "adb", "unknown": 1, "package_name": null}', encoding="utf-8")
            config = load_config(path)
            self.assertEqual(config.adb_path, "adb")
            self.assertEqual(config.package_name, "")
            self.assertFalse(hasattr(config, "unknown"))


class ResolveAdbTests(unittest.TestCase):
    def test_explicit_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ("adb.exe" if os.name == "nt" else "adb")
            path.write_bytes(b"fake")
            self.assertEqual(Path(resolve_adb(str(path))).resolve(), path.resolve())

    def test_directory_containing_adb(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            name = "adb.exe" if os.name == "nt" else "adb"
            path = Path(tmp) / name
            path.write_bytes(b"fake")
            self.assertEqual(Path(resolve_adb(tmp)).resolve(), path.resolve())

    def test_missing_path(self) -> None:
        self.assertIsNone(resolve_adb("C:/definitely/not/here/adb.exe"))
        self.assertIsNone(resolve_adb(""))
        self.assertIsNone(resolve_adb(None))

    def test_path_with_quotes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            name = "adb.exe" if os.name == "nt" else "adb"
            path = Path(tmp) / name
            path.write_bytes(b"fake")
            self.assertEqual(Path(resolve_adb(f'"{path}"')).resolve(), path.resolve())


class AndroidStudioDetectionTests(unittest.TestCase):
    def test_reads_sdk_path_from_android_studio_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            options = Path(tmp) / "Google" / "AndroidStudio2026.2.3" / "options"
            options.mkdir(parents=True)
            (options / "android.sdk.path.xml").write_text(
                '<application><component name="AndroidSdkPathStore">'
                '<option name="androidSdkAbsolutePath" value="D:\\Work\\Sdk" />'
                "</component></application>",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"APPDATA": tmp}):
                roots = _android_studio_sdk_roots()
            self.assertEqual(roots, [Path("D:\\Work\\Sdk")])

    def test_find_adb_uses_android_studio_sdk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sdk = tmp_path / "sdk"
            platform_tools = sdk / "platform-tools"
            platform_tools.mkdir(parents=True)
            adb_name = "adb.exe" if os.name == "nt" else "adb"
            adb_path = platform_tools / adb_name
            adb_path.write_bytes(b"fake")
            options = tmp_path / "Google" / "AndroidStudio2026.2.3" / "options"
            options.mkdir(parents=True)
            (options / "android.sdk.path.xml").write_text(
                '<application><component name="AndroidSdkPathStore">'
                f'<option name="androidSdkAbsolutePath" value="{sdk}" />'
                "</component></application>",
                encoding="utf-8",
            )
            env = {
                "APPDATA": str(tmp_path),
                "LOCALAPPDATA": str(tmp_path / "local"),
            }
            with patch.dict(os.environ, env, clear=True):
                with patch("android_test_helper.config.shutil.which", return_value=None):
                    with patch("android_test_helper.config.Path.home", return_value=tmp_path / "home"):
                        found = find_adb()
            self.assertEqual(Path(found).resolve(), adb_path.resolve())


if __name__ == "__main__":
    unittest.main()
