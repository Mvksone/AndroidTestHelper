"""Обновление Android Test Helper из git-репозитория или подписанного релиза GitHub."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .metadata import find_git
from .utils import hidden_subprocess_kwargs

UPDATER_EXECUTABLE = "AndroidTestHelper.Updater.exe"
INSTALL_STATE_FILE = "install.json"

FETCH_TIMEOUT = 60.0
GIT_TIMEOUT = 15.0
MAX_COMMITS = 50
RELEASE_CHECK_TIMEOUT = 180.0

_Version = tuple[int, int, int]
_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_VERSION_LINE_RE = re.compile(
    r'^__version__\s*=\s*["\']([^"\']+)["\']', re.MULTILINE
)


class UpdateError(RuntimeError):
    """Ошибка обновления с понятным пользователю текстом."""


@dataclass(frozen=True)
class UpdateResult:
    """Результат проверки и установки обновления."""

    repo_path: str
    status: str
    branch: str = ""
    upstream: str = ""
    old_commit: str = ""
    new_commit: str = ""
    commits: tuple[str, ...] = ()
    mode: str = ""
    old_version: str = ""
    new_version: str = ""
    release_notes: str = ""

    @property
    def updated(self) -> bool:
        return self.status == "updated"

    @property
    def available(self) -> bool:
        return self.status == "available"

    @property
    def old_short(self) -> str:
        return self.old_commit[:7]

    @property
    def new_short(self) -> str:
        return self.new_commit[:7]


def app_repository_path() -> Path:
    """Папка с исходниками программы (корень её git-репозитория)."""
    return Path(__file__).resolve().parent.parent


def parse_version(value: str) -> _Version | None:
    """Разобрать стабильную версию вида ``1.2.3`` (допускается префикс v)."""
    match = _VERSION_RE.match((value or "").strip())
    if match is None:
        return None
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def _read_version_from_source(root: Path) -> str:
    init_file = root / "android_test_helper" / "__init__.py"
    try:
        text = init_file.read_text(encoding="utf-8")
    except OSError:
        return ""
    match = _VERSION_LINE_RE.search(text)
    return match.group(1).strip() if match else ""


def _expand_path(value: str | os.PathLike[str]) -> Path:
    text = os.path.expandvars(os.path.expanduser(str(value)))
    return Path(text).expanduser()


# --------------------------------------------------------------------------- git-копия
def _run_git(
    git: str,
    repo: Path,
    args: list[str],
    *,
    timeout: float,
) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    # Git Credential Manager иначе может открыть своё окно ввода пароля,
    # и фоновая проверка обновлений будет ждать пользователя.
    env["GCM_INTERACTIVE"] = "never"
    try:
        return subprocess.run(
            [git, "-c", "core.quotepath=false", "-C", str(repo), *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            **hidden_subprocess_kwargs(),
        )
    except subprocess.TimeoutExpired as exc:
        raise UpdateError(
            f"Git не ответил за {int(timeout)} с. Проверьте подключение к сети и повторите обновление."
        ) from exc
    except OSError as exc:
        raise UpdateError(f"Не удалось запустить Git: {exc}") from exc


def _error_detail(proc: subprocess.CompletedProcess) -> str:
    text = (proc.stderr or proc.stdout or "").strip()
    if not text:
        return f"код возврата {proc.returncode}"
    if len(text) > 600:
        text = text[-600:]
    return text


def _git_output(
    git: str,
    repo: Path,
    args: list[str],
    *,
    timeout: float,
    failure: str,
) -> str:
    proc = _run_git(git, repo, args, timeout=timeout)
    if proc.returncode != 0:
        raise UpdateError(f"{failure}: {_error_detail(proc)}")
    return proc.stdout.strip()


def _git_ok(git: str, repo: Path, args: list[str], *, timeout: float) -> bool:
    return _run_git(git, repo, args, timeout=timeout).returncode == 0


def _resolve_upstream_remote(git: str, repo: Path, branch: str) -> tuple[str, str]:
    """Вернуть (remote, upstream) или remote и пустой upstream для фолбэка."""
    proc = _run_git(
        git,
        repo,
        ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
        timeout=GIT_TIMEOUT,
    )
    upstream = proc.stdout.strip() if proc.returncode == 0 else ""
    if upstream:
        remote = upstream.split("/", 1)[0]
        if remote:
            return remote, upstream

    remotes = _git_output(
        git,
        repo,
        ["remote"],
        timeout=GIT_TIMEOUT,
        failure="Не удалось получить список удалённых репозиториев",
    ).splitlines()
    remotes = [item.strip() for item in remotes if item.strip()]
    if len(remotes) == 1:
        return remotes[0], ""
    if not remotes:
        raise UpdateError(
            "У репозитория приложения нет удалённого репозитория. "
            "Добавьте его командой git remote add origin <адрес>."
        )
    names = ", ".join(remotes[:4])
    raise UpdateError(
        f"У ветки «{branch}» не настроена отслеживаемая ветка, "
        f"а удалённых репозиториев несколько ({names}). "
        f"Настройте её командой git branch --set-upstream-to=<remote>/{branch}."
    )


def _update_via_git(
    app_root: Path,
    git: str,
    *,
    timeout: float,
) -> UpdateResult:
    old_version = _read_version_from_source(app_root)
    inside = _run_git(
        git, app_root, ["rev-parse", "--is-inside-work-tree"], timeout=GIT_TIMEOUT
    )
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        raise UpdateError(
            "Папка приложения не является git-репозиторием. "
            "Обновление возможно только для версии, полученной через git."
        )
    top = _git_output(
        git,
        app_root,
        ["rev-parse", "--show-toplevel"],
        timeout=GIT_TIMEOUT,
        failure="Не удалось определить корень git-репозитория",
    )
    repo = Path(top)

    branch = _git_output(
        git,
        repo,
        ["branch", "--show-current"],
        timeout=GIT_TIMEOUT,
        failure="Не удалось определить текущую ветку",
    )
    if not branch:
        raise UpdateError(
            "Репозиторий находится в состоянии detached HEAD. "
            "Переключитесь на ветку и повторите обновление."
        )

    dirty = _git_output(
        git,
        repo,
        ["status", "--porcelain", "--untracked-files=no"],
        timeout=GIT_TIMEOUT,
        failure="Не удалось проверить состояние рабочей копии",
    )
    if dirty:
        raise UpdateError(
            "В рабочей копии приложения есть незакоммиченные изменения. "
            "Сохраните их (commit или git stash) и повторите обновление."
        )

    remote, upstream = _resolve_upstream_remote(git, repo, branch)
    _git_output(
        git,
        repo,
        ["fetch", "--prune", remote],
        timeout=timeout,
        failure=f"Не удалось получить обновления из репозитория «{remote}»",
    )

    target = upstream or f"{remote}/{branch}"
    if not _git_ok(
        git, repo, ["rev-parse", "--verify", "--quiet", target], timeout=GIT_TIMEOUT
    ):
        if upstream:
            raise UpdateError(
                f"Отслеживаемая ветка «{upstream}» не найдена после получения данных."
            )
        raise UpdateError(
            f"В удалённом репозитории «{remote}» нет ветки «{branch}». "
            "Настройте отслеживаемую ветку вручную."
        )

    old_commit = _git_output(
        git,
        repo,
        ["rev-parse", "HEAD"],
        timeout=GIT_TIMEOUT,
        failure="Не удалось определить текущий коммит",
    )
    new_commit = _git_output(
        git,
        repo,
        ["rev-parse", target],
        timeout=GIT_TIMEOUT,
        failure="Не удалось определить коммит в удалённой ветке",
    )
    if old_commit == new_commit:
        return UpdateResult(
            repo_path=str(app_root),
            status="up_to_date",
            branch=branch,
            upstream=target,
            old_commit=old_commit,
            new_commit=new_commit,
            mode="git",
            old_version=old_version,
            new_version=old_version,
        )

    behind_text = _git_output(
        git,
        repo,
        ["rev-list", "--count", f"HEAD..{target}"],
        timeout=GIT_TIMEOUT,
        failure="Не удалось сравнить локальную и удалённую ветки",
    )
    ahead_text = _git_output(
        git,
        repo,
        ["rev-list", "--count", f"{target}..HEAD"],
        timeout=GIT_TIMEOUT,
        failure="Не удалось сравнить локальную и удалённую ветки",
    )
    try:
        behind = int(behind_text)
        ahead = int(ahead_text)
    except ValueError as exc:
        raise UpdateError("Git вернул неожиданный результат при сравнении веток.") from exc
    if behind == 0:
        return UpdateResult(
            repo_path=str(app_root),
            status="up_to_date",
            branch=branch,
            upstream=target,
            old_commit=old_commit,
            new_commit=old_commit,
            mode="git",
            old_version=old_version,
            new_version=old_version,
        )
    if ahead > 0:
        raise UpdateError(
            f"Локальная ветка «{branch}» разошлась с «{target}»: "
            f"впереди на {ahead}, позади на {behind}. "
            "Обновление остановлено, чтобы не потерять локальные коммиты."
        )

    log = _git_output(
        git,
        repo,
        ["log", "--reverse", "--format=%h%x09%s", f"HEAD..{target}"],
        timeout=GIT_TIMEOUT,
        failure="Не удалось получить список новых коммитов",
    )
    commits = tuple(line for line in log.splitlines() if line.strip())
    if len(commits) > MAX_COMMITS:
        commits = commits[:MAX_COMMITS]

    _git_output(
        git,
        repo,
        ["merge", "--ff-only", target],
        timeout=GIT_TIMEOUT,
        failure=(
            "Не удалось применить обновление. "
            "Возможно, новые файлы конфликтуют с локальными"
        ),
    )
    merged_commit = _git_output(
        git,
        repo,
        ["rev-parse", "HEAD"],
        timeout=GIT_TIMEOUT,
        failure="Не удалось проверить результат обновления",
    )
    if merged_commit != new_commit:
        raise UpdateError(
            "Обновление применилось не полностью. "
            "Проверьте состояние репозитория командой git status."
        )

    return UpdateResult(
        repo_path=str(app_root),
        status="updated",
        branch=branch,
        upstream=target,
        old_commit=old_commit,
        new_commit=new_commit,
        commits=commits,
        mode="git",
        old_version=old_version,
        new_version=_read_version_from_source(app_root) or old_version,
    )


# --------------------------------------------------------------------------- установленная версия
def installed_updater_path(
    app_root: str | os.PathLike[str] | None = None,
) -> Path | None:
    """Путь к подписанному обновлятору, если это установленная копия."""
    root = _expand_path(app_root if app_root is not None else app_repository_path())
    marker = root / INSTALL_STATE_FILE
    updater = root / UPDATER_EXECUTABLE
    if marker.is_file() and updater.is_file():
        return updater
    return None


def _read_update_report(path: Path) -> dict | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _request_signed_update_report(
    updater: Path,
    app_root: Path,
    current_version: str,
) -> dict:
    try:
        descriptor, report_name = tempfile.mkstemp(
            prefix="ath_update_check_", suffix=".json"
        )
        os.close(descriptor)
    except OSError as exc:
        raise UpdateError(f"Не удалось создать временный файл для проверки: {exc}") from exc
    report_path = Path(report_name)
    try:
        command = [
            str(updater),
            "--check",
            f"--report={report_path}",
            f"--install-dir={app_root}",
            f"--current-version={current_version}",
        ]
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=RELEASE_CHECK_TIMEOUT,
                cwd=str(app_root),
                **hidden_subprocess_kwargs(),
            )
        except subprocess.TimeoutExpired as exc:
            raise UpdateError(
                "Проверка обновлений не завершилась за отведённое время."
            ) from exc
        except OSError as exc:
            raise UpdateError(f"Не удалось запустить обновлятор: {exc}") from exc

        report = _read_update_report(report_path)
        if report is None:
            detail = (completed.stderr or completed.stdout or "").strip()
            if len(detail) > 500:
                detail = detail[-500:]
            message = (
                "Обновлятор не вернул результат проверки "
                f"(код {completed.returncode})."
            )
            if detail:
                message += f" {detail}"
            raise UpdateError(message)
        if report.get("ok") is not True:
            raise UpdateError(
                str(report.get("error") or "Обновлятор вернул ошибку проверки.")
            )
        if completed.returncode != 0:
            raise UpdateError(
                f"Проверка обновлений завершилась с кодом {completed.returncode}."
            )
        return report
    finally:
        try:
            report_path.unlink()
        except OSError:
            pass


def _result_from_report(app_root: Path, report: dict, current_version: str) -> UpdateResult:
    available = report.get("update_available")
    if not isinstance(available, bool):
        raise UpdateError("Обновлятор вернул некорректный результат проверки.")
    latest_text = str(
        report.get("latest_version") or report.get("current_version") or current_version
    ).strip()
    latest = parse_version(latest_text)
    current = parse_version(current_version)
    if latest is None:
        raise UpdateError(f"Некорректная версия обновления: {latest_text}")
    if current is None:
        raise UpdateError(f"Некорректная текущая версия: {current_version}")
    if available and latest <= current:
        raise UpdateError(
            "Обновлятор сообщил о версии, которая не новее установленной. "
            "Обновление отменено."
        )
    return UpdateResult(
        repo_path=str(app_root),
        status="available" if available else "up_to_date",
        upstream=str(report.get("tag") or ""),
        mode="release",
        old_version=current_version,
        new_version=latest_text if available else current_version,
        release_notes=str(report.get("notes") or ""),
    )


def _update_via_signed_release(app_root: Path, updater: Path) -> UpdateResult:
    report = _request_signed_update_report(updater, app_root, __version__)
    return _result_from_report(app_root, report, __version__)


def install_installed_update(
    repo_path: str | os.PathLike[str],
    *,
    parent_pid: int | None = None,
    updater_executable: str | os.PathLike[str] | None = None,
) -> subprocess.Popen:
    """Запустить скачивание, проверку и установку обновления установленной версии.

    Приложение должно закрыться: установщик ждёт завершения процесса с
    ``parent_pid`` и после обновления снова запускает программу.
    """
    app_root = _expand_path(repo_path)
    updater = (
        Path(updater_executable)
        if updater_executable is not None
        else installed_updater_path(app_root)
    )
    if updater is None or not updater.is_file():
        raise UpdateError(
            "Обновлятор не найден. Установите Android Test Helper заново."
        )
    current = parse_version(__version__)
    if current is None:
        raise UpdateError(f"Некорректная версия приложения: {__version__}")
    if parent_pid is None:
        parent_pid = os.getpid()
    command = [
        str(updater),
        "--apply",
        f"--install-dir={app_root}",
        f"--current-version={__version__}",
    ]
    if parent_pid and parent_pid > 0:
        command.append(f"--parent-pid={parent_pid}")
    try:
        return subprocess.Popen(
            command,
            cwd=str(app_root),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **hidden_subprocess_kwargs(),
        )
    except OSError as exc:
        raise UpdateError(f"Не удалось запустить обновление: {exc}") from exc


def update_application(
    repo_path: str | os.PathLike[str] | None = None,
    *,
    git_executable: str | None = None,
    fetch_timeout: float = FETCH_TIMEOUT,
) -> UpdateResult:
    """Проверить обновления приложения и установить их.

    Для установленной версии проверяется подписанный релиз GitHub через
    AndroidTestHelper.Updater.exe. Для git-копии используется fetch и
    fast-forward-мерж. Для обычной копии без установщика и без git
    автоматическое обновление не выполняется.
    Обновляется только сам Android Test Helper, а не тестируемое приложение
    из поля «Проект (git)».
    """
    repo = _expand_path(repo_path if repo_path is not None else app_repository_path())
    if not repo.exists():
        raise UpdateError(f"Папка приложения не найдена: {repo}")
    if not repo.is_dir():
        raise UpdateError(f"Путь к приложению не является папкой: {repo}")

    updater = installed_updater_path(repo)
    if updater is not None:
        return _update_via_signed_release(repo, updater)

    if (repo / ".git").exists():
        git = git_executable or find_git()
        if not git:
            raise UpdateError(
                "Папка приложения является git-репозиторием, но Git не найден. "
                "Установите Git и повторите обновление."
            )
        return _update_via_git(repo, git, timeout=fetch_timeout)

    raise UpdateError(
        "Папка приложения не является установленной версией или git-репозиторием. "
        "Установите Android Test Helper через установщик; для git-копии "
        "проверьте наличие .git."
    )


def restart_application(repo_path: str | os.PathLike[str]) -> None:
    """Запустить новую копию приложения из обновлённого репозитория."""
    if getattr(sys, "frozen", False):
        raise UpdateError(
            "Перезапуск доступен только при запуске из исходников."
        )
    repo = _expand_path(repo_path)
    entry = repo / "app.py"
    if not entry.is_file():
        raise UpdateError(
            f"Не найден файл запуска приложения: {entry}. "
            "Запустите app.py вручную."
        )
    kwargs = hidden_subprocess_kwargs()
    if os.name != "nt":
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(
            [sys.executable, str(entry)],
            cwd=str(repo),
            stdin=subprocess.DEVNULL,
            **kwargs,
        )
    except OSError as exc:
        raise UpdateError(f"Не удалось запустить новую версию приложения: {exc}") from exc
