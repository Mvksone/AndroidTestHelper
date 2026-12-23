"""Тесты обновления приложения из git-репозитория и подписанного релиза."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from android_test_helper import __version__ as APP_VERSION
from android_test_helper.updater import (
    UpdateError,
    install_installed_update,
    installed_updater_path,
    parse_version,
    restart_application,
    update_application,
)

GIT = shutil.which("git")


def git(cwd: Path, *args: str) -> str:
    completed = subprocess.run(
        [GIT, "-C", str(cwd), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return completed.stdout.strip()


class VersionParsingTests(unittest.TestCase):
    def test_parse_stable_versions(self) -> None:
        self.assertEqual(parse_version("1.2.3"), (1, 2, 3))
        self.assertEqual(parse_version("v0.1.1"), (0, 1, 1))
        self.assertEqual(parse_version(" 2.0.0 "), (2, 0, 0))
        self.assertIsNone(parse_version("main"))
        self.assertIsNone(parse_version("1.2"))
        self.assertIsNone(parse_version("1.2.3-rc1"))

@unittest.skipUnless(GIT, "git не установлен")
class UpdateApplicationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ath_update_")
        self.base = Path(self._tmp.name)
        self.remote = self.base / "remote.git"
        subprocess.run(
            [GIT, "init", "--bare", str(self.remote)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        git(self.remote, "symbolic-ref", "HEAD", "refs/heads/main")

        self.seed = self.base / "seed"
        subprocess.run(
            [GIT, "init", str(self.seed)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        current = git(self.seed, "symbolic-ref", "--short", "HEAD")
        if current != "main":
            git(self.seed, "checkout", "-b", "main")
        self._configure(self.seed)
        (self.seed / "README.md").write_text("initial\n", encoding="utf-8")
        git(self.seed, "add", "README.md")
        git(self.seed, "commit", "-m", "initial")
        git(self.seed, "remote", "add", "origin", str(self.remote))
        git(self.seed, "push", "-u", "origin", "main")

        self.app = self.base / "app"
        subprocess.run(
            [GIT, "clone", str(self.remote), str(self.app)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        self._configure(self.app)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _configure(self, repo: Path) -> None:
        git(repo, "config", "user.email", "tester@example.com")
        git(repo, "config", "user.name", "Tester")

    def _push_remote_file(self, name: str, text: str, message: str) -> str:
        (self.seed / name).write_text(text, encoding="utf-8")
        git(self.seed, "add", name)
        git(self.seed, "commit", "-m", message)
        git(self.seed, "push")
        return git(self.seed, "rev-parse", "HEAD")

    def _make_plain_app(self, version: str = "1.0.0") -> Path:
        app = self.base / "plain"
        (app / "android_test_helper").mkdir(parents=True)
        (app / "app.py").write_text("print('old app')\n", encoding="utf-8")
        (app / "android_test_helper" / "__init__.py").write_text(
            f'__version__ = "{version}"\n', encoding="utf-8"
        )
        (app / "user-file.txt").write_text("keep me\n", encoding="utf-8")
        return app

    def test_up_to_date_reports_no_changes(self) -> None:
        result = update_application(self.app)
        self.assertEqual(result.status, "up_to_date")
        self.assertFalse(result.updated)
        self.assertEqual(result.mode, "git")
        self.assertEqual(result.old_commit, result.new_commit)
        self.assertEqual(result.branch, "main")
        self.assertEqual(result.upstream, "origin/main")

    def test_fast_forwards_to_new_remote_commit(self) -> None:
        old_commit = git(self.app, "rev-parse", "HEAD")
        new_commit = self._push_remote_file(
            "version.txt", "new version\n", "add version"
        )

        result = update_application(self.app)

        self.assertTrue(result.updated)
        self.assertEqual(result.old_commit, old_commit)
        self.assertEqual(result.new_commit, new_commit)
        self.assertEqual(result.old_short, old_commit[:7])
        self.assertEqual(result.new_short, new_commit[:7])
        self.assertTrue(any("add version" in item for item in result.commits))
        self.assertEqual(
            (self.app / "version.txt").read_text(encoding="utf-8"), "new version\n"
        )
        self.assertEqual(git(self.app, "rev-parse", "HEAD"), new_commit)

        second = update_application(self.app)
        self.assertEqual(second.status, "up_to_date")
        self.assertEqual(second.new_commit, new_commit)

    def test_refuses_dirty_working_tree(self) -> None:
        (self.app / "README.md").write_text("local changes\n", encoding="utf-8")
        with self.assertRaises(UpdateError) as raised:
            update_application(self.app)
        self.assertIn("незакоммиченные", str(raised.exception))

    def test_refuses_detached_head(self) -> None:
        git(self.app, "checkout", "--detach", "HEAD")
        with self.assertRaises(UpdateError) as raised:
            update_application(self.app)
        self.assertIn("detached HEAD", str(raised.exception))

    def test_refuses_diverged_branch(self) -> None:
        self._push_remote_file("remote.txt", "remote\n", "remote change")
        (self.app / "local.txt").write_text("local\n", encoding="utf-8")
        git(self.app, "add", "local.txt")
        git(self.app, "commit", "-m", "local change")
        with self.assertRaises(UpdateError) as raised:
            update_application(self.app)
        self.assertIn("разошлась", str(raised.exception))
        self.assertTrue((self.app / "local.txt").is_file())
        self.assertFalse((self.app / "remote.txt").exists())

    def test_uses_single_remote_when_upstream_is_not_configured(self) -> None:
        git(self.app, "checkout", "-b", "feature")
        (self.app / "feature.txt").write_text("first\n", encoding="utf-8")
        git(self.app, "add", "feature.txt")
        git(self.app, "commit", "-m", "feature start")
        git(self.app, "push", "origin", "feature")

        git(self.seed, "fetch", "origin")
        git(self.seed, "checkout", "-b", "feature", "origin/feature")
        new_commit = self._push_remote_file(
            "feature.txt", "second\n", "feature update"
        )

        result = update_application(self.app)

        self.assertTrue(result.updated)
        self.assertEqual(result.branch, "feature")
        self.assertEqual(result.upstream, "origin/feature")
        self.assertEqual(result.new_commit, new_commit)
        self.assertEqual(
            (self.app / "feature.txt").read_text(encoding="utf-8"), "second\n"
        )

    def test_missing_folder_is_reported(self) -> None:
        with self.assertRaises(UpdateError) as raised:
            update_application(self.base / "missing")
        self.assertIn("не найдена", str(raised.exception))

    def test_plain_copy_without_installer_is_rejected(self) -> None:
        app = self._make_plain_app()
        with self.assertRaises(UpdateError) as raised:
            update_application(app)
        self.assertIn("не является установленной", str(raised.exception))

    def test_git_copy_without_git_is_reported(self) -> None:
        app = self._make_plain_app()
        (app / ".git").mkdir()
        with patch("android_test_helper.updater.find_git", return_value=None):
            with self.assertRaises(UpdateError) as raised:
                update_application(app)
        self.assertIn("Git не найден", str(raised.exception))

    def test_restart_launches_app_py_in_repository(self) -> None:
        (self.app / "app.py").write_text("print('app')\n", encoding="utf-8")
        with patch("android_test_helper.updater.subprocess.Popen") as popen:
            restart_application(self.app)
        command = popen.call_args.args[0]
        self.assertEqual(command[1], str((self.app / "app.py").resolve()))
        self.assertEqual(popen.call_args.kwargs["cwd"], str(self.app.resolve()))


class InstalledUpdateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ath_installed_")
        self.base = Path(self._tmp.name)
        self.app = self.base / "installed"
        self.app.mkdir()
        (self.app / "app.py").write_text("print('app')\n", encoding="utf-8")
        package = self.app / "android_test_helper"
        package.mkdir()
        (package / "__init__.py").write_text(
            f'__version__ = "{APP_VERSION}"\n', encoding="utf-8"
        )
        (self.app / "install.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "product": "AndroidTestHelper",
                    "version": APP_VERSION,
                    "files": [],
                }
            ),
            encoding="utf-8",
        )
        self.updater = self.app / "AndroidTestHelper.Updater.exe"
        self.updater.write_bytes(b"fake updater")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _fake_check(self, report: dict, returncode: int = 0):
        seen: dict[str, object] = {}

        def fake_run(command, **kwargs):
            seen["command"] = command
            seen["kwargs"] = kwargs
            report_path = ""
            for item in command:
                if item.startswith("--report="):
                    report_path = item.split("=", 1)[1]
            if report_path:
                Path(report_path).write_text(
                    json.dumps(report, ensure_ascii=False), encoding="utf-8"
                )
                seen["report_path"] = report_path
            return subprocess.CompletedProcess(command, returncode)

        return fake_run, seen

    def _report(self, *, available: bool, latest: str, tag: str = "v99.0.0") -> dict:
        return {
            "schema": 1,
            "ok": True,
            "update_available": available,
            "current_version": APP_VERSION,
            "latest_version": latest,
            "tag": tag,
            "notes": "Текст обновления",
            "installer": {
                "name": "AndroidTestHelper-Setup-99.0.0.exe",
                "sha256": "0" * 64,
                "size": 100,
            },
        }

    def test_detects_installed_layout(self) -> None:
        self.assertEqual(installed_updater_path(self.app), self.updater)
        (self.app / "install.json").unlink()
        self.assertIsNone(installed_updater_path(self.app))

    def test_installed_copy_uses_signed_update_report(self) -> None:
        report = self._report(available=True, latest="99.0.0")
        fake_run, seen = self._fake_check(report)
        with patch(
            "android_test_helper.updater.subprocess.run", side_effect=fake_run
        ):
            result = update_application(self.app)

        self.assertTrue(result.available)
        self.assertEqual(result.status, "available")
        self.assertEqual(result.mode, "release")
        self.assertEqual(result.upstream, "v99.0.0")
        self.assertEqual(result.old_version, APP_VERSION)
        self.assertEqual(result.new_version, "99.0.0")
        self.assertEqual(result.release_notes, "Текст обновления")
        command = seen["command"]
        self.assertIn("--check", command)
        self.assertIn(f"--current-version={APP_VERSION}", command)
        self.assertIn(f"--install-dir={self.app}", command)
        self.assertTrue(Path(seen["report_path"]).name.startswith("ath_update_check_"))
        self.assertFalse(Path(seen["report_path"]).exists())

    def test_installed_copy_reports_no_update(self) -> None:
        report = self._report(available=False, latest="0.0.1", tag="v0.0.1")
        fake_run, _ = self._fake_check(report)
        with patch(
            "android_test_helper.updater.subprocess.run", side_effect=fake_run
        ):
            result = update_application(self.app)
        self.assertFalse(result.available)
        self.assertEqual(result.status, "up_to_date")
        self.assertEqual(result.mode, "release")
        self.assertEqual(result.new_version, APP_VERSION)

    def test_installed_copy_does_not_accept_older_version(self) -> None:
        report = self._report(available=True, latest="0.0.1")
        fake_run, _ = self._fake_check(report)
        with patch(
            "android_test_helper.updater.subprocess.run", side_effect=fake_run
        ):
            with self.assertRaises(UpdateError) as raised:
                update_application(self.app)
        self.assertIn("не новее установленной", str(raised.exception))

    def test_installed_copy_returns_updater_error(self) -> None:
        fake_run, _ = self._fake_check(
            {"schema": 1, "ok": False, "error": "Нет связи с GitHub"},
            returncode=2,
        )
        with patch(
            "android_test_helper.updater.subprocess.run", side_effect=fake_run
        ):
            with self.assertRaises(UpdateError) as raised:
                update_application(self.app)
        self.assertIn("Нет связи с GitHub", str(raised.exception))

    def test_installed_copy_requires_report(self) -> None:
        def no_report(command, **kwargs):
            return subprocess.CompletedProcess(command, 1)

        with patch(
            "android_test_helper.updater.subprocess.run", side_effect=no_report
        ):
            with self.assertRaises(UpdateError) as raised:
                update_application(self.app)
        self.assertIn("не вернул результат", str(raised.exception))

    def test_install_launches_updater_for_parent_process(self) -> None:
        with patch("android_test_helper.updater.subprocess.Popen") as popen:
            install_installed_update(self.app, parent_pid=4321)
        command = popen.call_args.args[0]
        self.assertEqual(command[0], str(self.updater))
        self.assertIn("--apply", command)
        self.assertIn(f"--install-dir={self.app}", command)
        self.assertIn(f"--current-version={APP_VERSION}", command)
        self.assertIn("--parent-pid=4321", command)
        self.assertEqual(popen.call_args.kwargs["cwd"], str(self.app))


if __name__ == "__main__":
    unittest.main()
