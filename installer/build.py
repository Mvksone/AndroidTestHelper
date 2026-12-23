#!/usr/bin/env python3
"""Сборка установщика Android Test Helper для Windows.

Скрипт собирает переносимый Python, payload, C#-обновлятор и WinForms-установщик,
подписывает манифест обновления RSA-PSS и кладёт готовые файлы релиза в
installer/release/<версия>.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
INSTALLER_DIR = ROOT / "installer"
BUILD_DIR = INSTALLER_DIR / "build"
PAYLOAD_DIR = BUILD_DIR / "payload"
PAYLOAD_ZIP = BUILD_DIR / "payload.zip"
RELEASE_ROOT = INSTALLER_DIR / "release"
PUBLIC_KEY = INSTALLER_DIR / "update-key.public.xml"
DEFAULT_PRIVATE_KEY = ROOT / ".secrets" / "update-key.private.xml"

BUILD_PS1 = INSTALLER_DIR / "build.ps1"
SIGN_PS1 = INSTALLER_DIR / "sign_release.ps1"
VERIFY_PS1 = INSTALLER_DIR / "verify_release.ps1"

VERSION_RE = re.compile(
    r'^__version__\s*=\s*["\']([^"\']+)["\']', re.MULTILINE
)
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")

LIB_EXCLUDED_NAMES = {
    "site-packages",
    "test",
    "tests",
    "idlelib",
    "turtledemo",
    "ensurepip",
    "venv",
    "lib2to3",
    "__pycache__",
}

FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)


class BuildError(RuntimeError):
    """Ошибка сборки с понятным текстом."""


def run(command: list[str], **kwargs) -> subprocess.CompletedProcess:
    print("> " + " ".join(str(item) for item in command))
    return subprocess.run(command, check=True, **kwargs)


def app_version() -> str:
    init_file = ROOT / "android_test_helper" / "__init__.py"
    match = VERSION_RE.search(init_file.read_text(encoding="utf-8"))
    if match is None:
        raise BuildError("Не удалось определить версию в android_test_helper/__init__.py")
    version = match.group(1).strip()
    if SEMVER_RE.match(version) is None:
        raise BuildError(f"Версия приложения должна быть стабильной (x.y.z): {version}")
    return version


def powershell() -> str:
    executable = shutil.which("powershell") or shutil.which("powershell.exe")
    if not executable:
        raise BuildError("Не найден Windows PowerShell.")
    return executable


def ensure_ps1_bom(*paths: Path) -> None:
    """Windows PowerShell 5.1 читает UTF-8 без BOM как ANSI и портит русский текст."""
    for path in paths:
        data = path.read_bytes()
        if data.startswith(b"\xef\xbb\xbf"):
            continue
        path.write_bytes(b"\xef\xbb\xbf" + data)
        print(f"Добавлен UTF-8 BOM: {path.relative_to(ROOT)}")


def ensure_icon() -> Path:
    icon = ROOT / "assets" / "icon.ico"
    if icon.is_file():
        return icon
    png_path = ROOT / "assets" / "icon.png"
    if not png_path.is_file():
        raise BuildError("Не найден assets/icon.png.")
    png = png_path.read_bytes()
    if len(png) < 24 or png[:8] != b"\x89PNG\r\n\x1a\n":
        raise BuildError("assets/icon.png повреждён.")
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png), 6 + 16)
    icon.write_bytes(header + entry + png)
    print(f"Создана иконка: {icon.relative_to(ROOT)}")
    return icon


def ensure_signing_key(path: Path) -> Path:
    if not PUBLIC_KEY.is_file():
        raise BuildError(
            "Не найден открытый ключ installer/update-key.public.xml. "
            "Запустите: powershell -ExecutionPolicy Bypass -File installer\\generate_keys.ps1"
        )
    if not path.is_file():
        raise BuildError(
            f"Не найден закрытый ключ подписи: {path}. "
            "Запустите: powershell -ExecutionPolicy Bypass -File installer\\generate_keys.ps1"
        )
    return path


def copied_python_info() -> tuple[Path, str]:
    base = Path(sys.base_prefix)
    major = sys.version_info.major
    minor = sys.version_info.minor
    version_tag = f"{major}{minor}"
    required = [
        base / "python.exe",
        base / "pythonw.exe",
        base / "DLLs" / "_tkinter.pyd",
        base / "tcl" / "tcl8.6",
        base / "tcl" / "tk8.6",
        base / "Lib" / "tkinter",
    ]
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        raise BuildError(
            "Python для сборки должен быть полной установкой с Tkinter. "
            "Не найдены: " + ", ".join(missing)
        )
    return base, version_tag


def ignore_caches(directory: str, names: list[str]) -> set[str]:
    return {
        name
        for name in names
        if name == "__pycache__" or name.endswith((".pyc", ".pyo"))
    }


def ignore_lib(directory: str, names: list[str]) -> set[str]:
    ignored = set()
    for name in names:
        if name in LIB_EXCLUDED_NAMES or name.endswith((".pyc", ".pyo")):
            ignored.add(name)
    return ignored


def copy_runtime(base: Path, version_tag: str, runtime: Path) -> None:
    runtime.mkdir(parents=True, exist_ok=True)
    root_files = [
        "python.exe",
        "pythonw.exe",
        "python3.dll",
        f"python{version_tag}.dll",
        "vcruntime140.dll",
        "vcruntime140_1.dll",
        "LICENSE.txt",
    ]
    for name in root_files:
        source = base / name
        if source.is_file():
            shutil.copy2(source, runtime / name)
    for name in (f"vcruntime140_1.dll", "vcruntime140.dll"):
        source = base / name
        if source.is_file():
            shutil.copy2(source, runtime / name)

    dlls_source = base / "DLLs"
    dlls_target = runtime / "DLLs"
    dlls_target.mkdir(parents=True, exist_ok=True)
    for path in sorted(dlls_source.iterdir()):
        if path.is_file() and path.suffix.lower() in {".pyd", ".dll"}:
            shutil.copy2(path, dlls_target / path.name)

    shutil.copytree(
        base / "Lib",
        runtime / "Lib",
        ignore=ignore_lib,
        dirs_exist_ok=True,
    )
    tcl_target = runtime / "tcl"
    tcl_target.mkdir(parents=True, exist_ok=True)
    for name in ("tcl8", "tcl8.6", "tk8.6"):
        source = base / "tcl" / name
        if source.is_dir():
            shutil.copytree(source, tcl_target / name, ignore=ignore_caches, dirs_exist_ok=True)

    pth = runtime / f"python{version_tag}._pth"
    pth.write_text("..\nLib\nDLLs\n", encoding="utf-8")

    for cache in list(runtime.rglob("__pycache__")):
        shutil.rmtree(cache, ignore_errors=True)
    for cache in list(runtime.rglob("*.pyc")):
        try:
            cache.unlink()
        except OSError:
            pass


def verify_runtime(runtime: Path) -> None:
    python = runtime / "python.exe"
    if not python.is_file():
        raise BuildError("В переносимом Python нет python.exe.")
    environment = os.environ.copy()
    for name in ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP"):
        environment.pop(name, None)
    command = [
        str(python),
        "-E",
        "-s",
        "-B",
        "-c",
        (
            "import sys, tkinter, ssl, sqlite3; "
            "import android_test_helper; "
            "tkinter.Tcl(); "
            "print(sys.version.split()[0])"
        ),
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        completed = subprocess.run(
            command,
            cwd=str(runtime),
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
    except OSError as exc:
        raise BuildError(f"Не удалось запустить переносимый Python: {exc}") from exc
    if completed.returncode != 0:
        raise BuildError(
            "Переносимый Python не прошёл проверку Tkinter/импорта приложения.\n"
            f"stdout: {completed.stdout}\nstderr: {completed.stderr}"
        )
    stdout = completed.stdout.strip()
    if not stdout.startswith(f"{sys.version_info.major}.{sys.version_info.minor}."):
        raise BuildError(f"Неожиданный ответ переносимого Python: {stdout!r}")
    print(f"Переносимый Python проверен: {stdout} (Tkinter, ssl, sqlite3, приложение)")


def prepare_payload(updater_exe: Path) -> None:
    if PAYLOAD_DIR.exists():
        shutil.rmtree(PAYLOAD_DIR)
    PAYLOAD_DIR.mkdir(parents=True)

    shutil.copy2(ROOT / "app.py", PAYLOAD_DIR / "app.py")
    shutil.copytree(
        ROOT / "android_test_helper",
        PAYLOAD_DIR / "android_test_helper",
        ignore=ignore_caches,
    )
    shutil.copytree(ROOT / "assets", PAYLOAD_DIR / "assets", ignore=ignore_caches)
    prebuilt = ROOT / "android_helper" / "prebuilt"
    if not prebuilt.is_dir():
        raise BuildError("Не найдена папка android_helper/prebuilt с APK-помощником.")
    shutil.copytree(prebuilt, PAYLOAD_DIR / "android_helper" / "prebuilt", ignore=ignore_caches)
    for name in ("README.md", "LICENSE"):
        source = ROOT / name
        if source.is_file():
            shutil.copy2(source, PAYLOAD_DIR / name)

    base, version_tag = copied_python_info()
    runtime = PAYLOAD_DIR / "runtime"
    copy_runtime(base, version_tag, runtime)
    verify_runtime(runtime)

    shutil.copy2(updater_exe, PAYLOAD_DIR / updater_exe.name)
    if (PAYLOAD_DIR / "install.json").exists():
        raise BuildError("В payload попал install.json.")
    print(f"Payload подготовлен: {PAYLOAD_DIR.relative_to(ROOT)}")


def create_payload_zip() -> None:
    files = sorted(
        path for path in PAYLOAD_DIR.rglob("*") if path.is_file()
    )
    if not files:
        raise BuildError("Payload пуст.")
    if PAYLOAD_ZIP.exists():
        PAYLOAD_ZIP.unlink()
    with zipfile.ZipFile(
        PAYLOAD_ZIP, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as archive:
        for path in files:
            relative = path.relative_to(PAYLOAD_DIR).as_posix()
            info = zipfile.ZipInfo(relative, date_time=FIXED_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            with path.open("rb") as source, archive.open(info, "w") as target:
                shutil.copyfileobj(source, target, 1024 * 1024)
    size_mb = PAYLOAD_ZIP.stat().st_size / (1024 * 1024)
    print(f"Payload-архив: {PAYLOAD_ZIP.relative_to(ROOT)} ({size_mb:.1f} МБ)")


def compile_updater(run_tests: bool) -> None:
    arguments = [
        powershell(),
        "-NoLogo",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(BUILD_PS1),
        "-BuildDirectory",
        str(BUILD_DIR),
        "-PublicKeyPath",
        str(PUBLIC_KEY),
    ]
    if run_tests:
        arguments.append("-RunTests")
    run(arguments)


def compile_installer(payload: Path) -> None:
    run(
        [
            powershell(),
            "-NoLogo",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(BUILD_PS1),
            "-BuildDirectory",
            str(BUILD_DIR),
            "-PublicKeyPath",
            str(PUBLIC_KEY),
            "-PayloadZip",
            str(payload),
            "-SkipTests",
        ]
    )


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def release_notes(version: str, notes_file: Path | None) -> str:
    if notes_file is not None:
        if not notes_file.is_file():
            raise BuildError(f"Не найден файл описания обновления: {notes_file}")
        return notes_file.read_text(encoding="utf-8").strip()
    default_file = INSTALLER_DIR / "release_notes" / f"{version}.md"
    if default_file.is_file():
        return default_file.read_text(encoding="utf-8").strip()
    return f"Обновление Android Test Helper до версии {version}."


def sign_manifest(manifest: Path, signature: Path, private_key: Path) -> None:
    run(
        [
            powershell(),
            "-NoLogo",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(SIGN_PS1),
            "-ManifestPath",
            str(manifest),
            "-SignaturePath",
            str(signature),
            "-PrivateKeyPath",
            str(private_key),
        ]
    )
    if not signature.is_file() or signature.stat().st_size == 0:
        raise BuildError("Не удалось создать подпись манифеста.")


def verify_release(manifest: Path, signature: Path, installer: Path) -> None:
    run(
        [
            powershell(),
            "-NoLogo",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(VERIFY_PS1),
            "-ManifestPath",
            str(manifest),
            "-SignaturePath",
            str(signature),
            "-PublicKeyPath",
            str(PUBLIC_KEY),
            "-InstallerPath",
            str(installer),
        ]
    )


def build_release(
    version: str,
    private_key: Path,
    notes_file: Path | None,
    output_root: Path,
) -> Path:
    setup_built = BUILD_DIR / "AndroidTestHelper.Setup.exe"
    if not setup_built.is_file():
        raise BuildError("Установщик не был собран.")
    release_dir = output_root / version
    if release_dir.exists():
        shutil.rmtree(release_dir)
    release_dir.mkdir(parents=True)

    installer_name = f"AndroidTestHelper-Setup-{version}.exe"
    installer_path = release_dir / installer_name
    shutil.copy2(setup_built, installer_path)
    installer_hash = sha256_file(installer_path)
    installer_size = installer_path.stat().st_size

    manifest_data = {
        "schema": 1,
        "product": "AndroidTestHelper",
        "version": version,
        "tag": f"v{version}",
        "published_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "notes": release_notes(version, notes_file),
        "installer": {
            "name": installer_name,
            "sha256": installer_hash,
            "size": installer_size,
        },
    }
    manifest_path = release_dir / "update.json"
    manifest_path.write_bytes(
        (json.dumps(manifest_data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    )
    signature_path = release_dir / "update.json.sig"
    sign_manifest(manifest_path, signature_path, private_key)
    verify_release(manifest_path, signature_path, installer_path)

    checksums = [
        (installer_hash, installer_name),
        (sha256_file(manifest_path), "update.json"),
        (sha256_file(signature_path), "update.json.sig"),
    ]
    (release_dir / "SHA256SUMS.txt").write_text(
        "\n".join(f"{digest}  {name}" for digest, name in checksums) + "\n",
        encoding="utf-8",
    )
    return release_dir


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Сборка установщика и подписанного релиза Android Test Helper."
    )
    parser.add_argument(
        "--signing-key",
        type=Path,
        default=None,
        help="Закрытый ключ RSA для подписи манифеста (по умолчанию .secrets/update-key.private.xml).",
    )
    parser.add_argument(
        "--notes-file",
        type=Path,
        default=None,
        help="Файл с текстом описания обновления (Markdown).",
    )
    parser.add_argument(
        "--skip-tests",
        action="store_true",
        help="Не собирать и не запускать тесты обновлятора.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Папка для готовых файлов релиза (по умолчанию installer/release).",
    )
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    if os.name != "nt":
        raise BuildError("Установщик собирается только в Windows.")
    if not sys.stdout.isatty():
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except (AttributeError, ValueError):
            pass
    args = parse_args(argv)
    version = app_version()
    private_key = (
        args.signing_key.resolve()
        if args.signing_key is not None
        else Path(
            os.environ.get("ATH_UPDATE_SIGNING_KEY")
            or DEFAULT_PRIVATE_KEY
        ).resolve()
    )
    ensure_ps1_bom(BUILD_PS1, SIGN_PS1, VERIFY_PS1, INSTALLER_DIR / "generate_keys.ps1")
    ensure_icon()
    ensure_signing_key(private_key)
    BUILD_DIR.mkdir(parents=True, exist_ok=True)

    print(f"Версия Android Test Helper: {version}")
    print("Шаг 1/4: сборка обновлятора и тестов")
    compile_updater(run_tests=not args.skip_tests)

    updater = BUILD_DIR / "AndroidTestHelper.Updater.exe"
    if not updater.is_file():
        raise BuildError("Обновлятор не был собран.")

    print("Шаг 2/4: подготовка переносимого Python и payload")
    prepare_payload(updater)
    create_payload_zip()

    print("Шаг 3/4: сборка WinForms-установщика")
    compile_installer(PAYLOAD_ZIP)

    print("Шаг 4/4: подпись релиза RSA-PSS и SHA-256")
    output_root = (
        args.output_dir.resolve() if args.output_dir is not None else RELEASE_ROOT
    )
    release_dir = build_release(version, private_key, args.notes_file, output_root)
    print()
    print("Готово. Файлы для GitHub Release:")
    for path in sorted(release_dir.iterdir()):
        print(f"  {path} ({path.stat().st_size:,} байт)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BuildError as error:
        print(f"Ошибка сборки: {error}", file=sys.stderr)
        raise SystemExit(1)
