"""Сбор шапки баг-репорта: Android, приложение, git."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from .models import AndroidInfo, AppInfo, GitInfo, ReportMeta, now_local
from .utils import hidden_subprocess_kwargs


def find_git() -> str | None:
    which = shutil.which("git")
    if which:
        return which
    candidates: list[Path] = []
    if sys.platform.startswith("win"):
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA")):
            if base:
                candidates.append(Path(base) / "Git" / "cmd" / "git.exe")
        candidates.append(Path("C:/Program Files/Git/cmd/git.exe"))
    else:
        candidates.extend([Path("/usr/bin/git"), Path("/usr/local/bin/git"), Path("/opt/homebrew/bin/git")])
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def _run_git(git: str, project_path: str, args: list[str], timeout: float = 10.0) -> subprocess.CompletedProcess | None:
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    command = [git, "-c", "core.quotepath=false", "-C", project_path, *args]
    try:
        return subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            **hidden_subprocess_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def get_git_info(project_path: str, git_executable: str | None = None, timeout: float = 10.0) -> GitInfo:
    """Получить ветку, коммит и признак изменений рабочей копии.

    Функция не выбрасывает исключений: при ошибке возвращает GitInfo с текстом
    в поле ``error``.
    """
    raw_path = (project_path or "").strip().strip('"')
    if not raw_path:
        return GitInfo(error="Папка проекта не выбрана.")
    expanded = os.path.expandvars(os.path.expanduser(raw_path))
    path = Path(expanded)
    if not path.exists():
        return GitInfo(repo_path=expanded, error=f"Папка проекта не найдена: {expanded}")
    if not path.is_dir():
        return GitInfo(repo_path=expanded, error=f"Путь к проекту не является папкой: {expanded}")

    git = git_executable or find_git()
    if not git:
        return GitInfo(repo_path=str(path), error="Git не найден. Установите Git и добавьте его в PATH.")

    inside = _run_git(git, str(path), ["rev-parse", "--is-inside-work-tree"], timeout)
    if inside is None:
        return GitInfo(repo_path=str(path), error="Git не ответил на запрос. Проверьте установку Git.")
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return GitInfo(repo_path=str(path), error="Папка не является git-репозиторием.")

    top = _run_git(git, str(path), ["rev-parse", "--show-toplevel"], timeout)
    repo_path = top.stdout.strip() if top is not None and top.returncode == 0 and top.stdout.strip() else str(path)

    commit_proc = _run_git(git, repo_path, ["rev-parse", "HEAD"], timeout)
    commit = commit_proc.stdout.strip() if commit_proc is not None and commit_proc.returncode == 0 else ""
    if not commit:
        branch_proc = _run_git(git, repo_path, ["branch", "--show-current"], timeout)
        branch = branch_proc.stdout.strip() if branch_proc is not None else ""
        return GitInfo(
            repo_path=repo_path,
            branch=branch,
            error="В репозитории ещё нет коммитов — ветку и коммит определить нельзя.",
        )

    branch_proc = _run_git(git, repo_path, ["branch", "--show-current"], timeout)
    branch = branch_proc.stdout.strip() if branch_proc is not None and branch_proc.returncode == 0 else ""
    if not branch:
        branch = "HEAD (detached)"

    short_proc = _run_git(git, repo_path, ["rev-parse", "--short", "HEAD"], timeout)
    short_commit = short_proc.stdout.strip() if short_proc is not None and short_proc.returncode == 0 else commit[:7]
    if not short_commit:
        short_commit = commit[:7]

    status_proc = _run_git(git, repo_path, ["status", "--porcelain"], timeout)
    dirty = bool(status_proc.stdout.strip()) if status_proc is not None and status_proc.returncode == 0 else None

    return GitInfo(
        repo_path=repo_path,
        branch=branch,
        commit=commit,
        short_commit=short_commit,
        dirty=dirty,
    )


def compose_report_meta(
    android: AndroidInfo,
    app: AppInfo,
    git: GitInfo,
    serial: str,
    title: str = "",
    description: str = "",
    generated_at: datetime | None = None,
    expected_result: str = "",
    actual_result: str = "",
    platform_version: str = "",
    configuration: str = "",
    ib_type: str = "",
    login_password: str = "",
    dt_path: str = "",
) -> ReportMeta:
    """Собрать ReportMeta из сведений об устройстве, приложении и репозитории."""
    return ReportMeta(
        title=title.strip(),
        description=description.strip(),
        expected_result=expected_result.strip(),
        actual_result=actual_result.strip(),
        generated_at=generated_at or now_local(),
        android_version=android.version,
        api_level=android.api_level,
        device_model=android.model,
        device_serial=serial,
        package_name=app.package,
        app_version_name=app.version_name,
        app_version_code=app.version_code,
        branch=git.branch,
        commit=git.commit,
        commit_short=git.short_commit or git.commit[:7],
        repo_path=git.repo_path,
        working_tree_dirty=git.dirty,
        platform_version=platform_version.strip(),
        configuration=configuration.strip(),
        ib_type=ib_type.strip(),
        login_password=login_password.strip(),
        dt_path=dt_path.strip(),
    )
