"""Тесты определения ветки/коммита и сборки шапки."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path

from android_test_helper.metadata import compose_report_meta, get_git_info
from android_test_helper.models import AndroidInfo, AppInfo, GitInfo

GIT = shutil.which("git")


def git(cwd: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(cwd), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return completed.stdout.strip()


@unittest.skipUnless(GIT, "git не установлен")
class GitInfoTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ath_git_")
        self.repo = Path(self._tmp.name)
        subprocess.run(
            ["git", "init", "-b", "main", str(self.repo)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if not (self.repo / ".git").exists():
            subprocess.run(
                ["git", "init", str(self.repo)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
            )
            git(self.repo, "checkout", "-b", "main")
        git(self.repo, "config", "user.email", "tester@example.com")
        git(self.repo, "config", "user.name", "Tester")
        (self.repo / "README.md").write_text("hello\n", encoding="utf-8")
        git(self.repo, "add", "README.md")
        git(self.repo, "commit", "-m", "initial")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_detects_branch_commit_and_clean_tree(self) -> None:
        info = get_git_info(str(self.repo))
        self.assertTrue(info.available)
        self.assertEqual(info.branch, "main")
        self.assertEqual(len(info.commit), 40)
        self.assertEqual(info.short_commit, info.commit[:7])
        self.assertFalse(info.dirty)
        self.assertEqual(Path(info.repo_path).resolve(), self.repo.resolve())

    def test_detects_dirty_tree(self) -> None:
        (self.repo / "README.md").write_text("changed\n", encoding="utf-8")
        info = get_git_info(str(self.repo))
        self.assertTrue(info.available)
        self.assertTrue(info.dirty)

    def test_detached_head(self) -> None:
        git(self.repo, "checkout", "--detach", "HEAD")
        info = get_git_info(str(self.repo))
        self.assertTrue(info.available)
        self.assertEqual(info.branch, "HEAD (detached)")

    def test_subdirectory_uses_repository_root(self) -> None:
        subdir = self.repo / "src" / "nested"
        subdir.mkdir(parents=True)
        info = get_git_info(str(subdir))
        self.assertTrue(info.available)
        self.assertEqual(Path(info.repo_path).resolve(), self.repo.resolve())

    def test_non_repository(self) -> None:
        other = Path(tempfile.mkdtemp(prefix="ath_no_git_"))
        try:
            info = get_git_info(str(other))
            self.assertFalse(info.available)
            self.assertIn("не является git-репозиторием", info.error)
        finally:
            shutil.rmtree(other, ignore_errors=True)

    def test_missing_path(self) -> None:
        info = get_git_info(str(self.repo / "does-not-exist"))
        self.assertFalse(info.available)
        self.assertIn("не найдена", info.error)

    def test_empty_path(self) -> None:
        info = get_git_info("")
        self.assertFalse(info.available)
        self.assertIn("не выбрана", info.error)


class ComposeMetaTests(unittest.TestCase):
    def test_compose(self) -> None:
        moment = datetime(2026, 12, 14, 16, 50, 23, tzinfo=timezone(timedelta(hours=3)))
        meta = compose_report_meta(
            AndroidInfo(version="15", api_level="35", model="Pixel 7"),
            AppInfo(package="com.example.app", version_name="1.2.3", version_code="45"),
            GitInfo(
                repo_path="C:/repo",
                branch="feature/login",
                commit="abcdef1234567890abcdef1234567890abcdef12",
                short_commit="abcdef1",
                dirty=True,
            ),
            "emulator-5554",
            title="  Не сохраняется вход  ",
            description="  Шаги: 1. Открыть...\n2. Нажать...  ",
            generated_at=moment,
            expected_result="  Открылся главный экран  ",
            actual_result="  Ошибка подключения  ",
            platform_version=" 8.3.27.1859 ",
            configuration=" Управление торговлей 11.5 ",
            ib_type=" Клиент-серверная ",
            login_password=" admin/admin ",
            dt_path=" C:/DT ",
        )
        self.assertEqual(meta.title, "Не сохраняется вход")
        self.assertEqual(meta.description, "Шаги: 1. Открыть...\n2. Нажать...")
        self.assertEqual(meta.expected_result, "Открылся главный экран")
        self.assertEqual(meta.actual_result, "Ошибка подключения")
        self.assertEqual((meta.android_version, meta.api_level, meta.device_model), ("15", "35", "Pixel 7"))
        self.assertEqual((meta.package_name, meta.app_version_name, meta.app_version_code), ("com.example.app", "1.2.3", "45"))
        self.assertEqual((meta.branch, meta.commit, meta.commit_short), ("feature/login", "abcdef1234567890abcdef1234567890abcdef12", "abcdef1"))
        self.assertEqual(meta.device_serial, "emulator-5554")
        self.assertTrue(meta.working_tree_dirty)
        self.assertEqual(meta.generated_at, moment)
        self.assertEqual(meta.platform_version, "8.3.27.1859")
        self.assertEqual(meta.configuration, "Управление торговлей 11.5")
        self.assertEqual(meta.ib_type, "Клиент-серверная")
        self.assertEqual(meta.login_password, "admin/admin")
        self.assertEqual(meta.dt_path, "C:/DT")


if __name__ == "__main__":
    unittest.main()
