#!/usr/bin/env python3
"""Публикация подписанного релиза через GitHub Releases API.

Скрипт создаёт черновик релиза, загружает в него установщик, манифест и подпись,
а затем публикует релиз. Токен берётся из переменной GITHUB_TOKEN или файла.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPOSITORY = "Mvksone/AndroidTestHelper"
API_ROOT = "https://api.github.com"
UPLOAD_ROOT = "https://uploads.github.com"
USER_AGENT = "AndroidTestHelper-ReleasePublisher/1.0"


class PublishError(RuntimeError):
    """Ошибка публикации с понятным пользователю текстом."""


class ApiError(PublishError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _create_ssl_context() -> ssl.SSLContext:
    """Доверять также сертификатам из хранилища Windows.

    На Windows Python может не использовать системные корневые сертификаты,
    из-за чего обращение к GitHub падает с CERTIFICATE_VERIFY_FAILED.
    """
    context = ssl.create_default_context()
    if sys.platform == "win32" and hasattr(ssl, "enum_certificates"):
        for store in ("ROOT", "CA"):
            try:
                certificates = ssl.enum_certificates(store)
            except OSError:
                continue
            for certificate, encoding, _trust in certificates:
                if encoding != "x509_asn":
                    continue
                try:
                    context.load_verify_locations(cadata=certificate)
                except (ssl.SSLError, ValueError):
                    pass
    return context


_SSL_CONTEXT = _create_ssl_context()


def request_json(
    method: str,
    url: str,
    token: str,
    *,
    payload: dict | None = None,
) -> object:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    return _open_json(request)


def _open_json(request: urllib.request.Request) -> object:
    try:
        with urllib.request.urlopen(request, timeout=120, context=_SSL_CONTEXT) as response:
            body = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:2000]
        raise ApiError(exc.code, f"GitHub API вернул {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PublishError(f"Не удалось подключиться к GitHub: {exc}") from exc
    if not body:
        return {}
    try:
        result = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise PublishError("GitHub API вернул повреждённый JSON.") from exc
    return result


def api_url(repository: str, suffix: str) -> str:
    return f"{API_ROOT}/repos/{repository}{suffix}"


def asset_paths(release_dir: Path, manifest: dict) -> list[tuple[str, Path]]:
    installer_name = str(manifest["installer"]["name"])
    names = [
        installer_name,
        "SHA256SUMS.txt",
        "update.json",
        "update.json.sig",
    ]
    result = []
    for name in names:
        path = release_dir / name
        if not path.is_file():
            raise PublishError(f"В папке релиза нет файла {name}")
        result.append((name, path))
    return result


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def validate_release(release_dir: Path) -> tuple[dict, list[tuple[str, Path]]]:
    manifest_path = release_dir / "update.json"
    signature_path = release_dir / "update.json.sig"
    if not manifest_path.is_file():
        raise PublishError("В папке релиза нет update.json.")
    if not signature_path.is_file() or signature_path.stat().st_size == 0:
        raise PublishError("В папке релиза нет подписи update.json.sig.")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PublishError("update.json не удалось разобрать.") from exc
    if not isinstance(manifest, dict) or manifest.get("schema") != 1:
        raise PublishError("update.json имеет неверный формат.")
    if manifest.get("product") != "AndroidTestHelper":
        raise PublishError("update.json относится к другому продукту.")
    installer = manifest.get("installer")
    if not isinstance(installer, dict):
        raise PublishError("В update.json нет описания установщика.")
    installer_name = str(installer.get("name") or "")
    installer_path = release_dir / installer_name
    if not installer_name or not installer_path.is_file():
        raise PublishError(f"В папке релиза нет установщика {installer_name}")
    if installer_path.stat().st_size != int(installer.get("size", -1)):
        raise PublishError("Размер установщика не совпадает с update.json.")
    if sha256_file(installer_path) != str(installer.get("sha256", "")).lower():
        raise PublishError("SHA-256 установщика не совпадает с update.json.")
    tag = str(manifest.get("tag") or "")
    version = str(manifest.get("version") or "")
    if tag != f"v{version}":
        raise PublishError("Тег в update.json должен иметь вид v<версия>.")
    files = asset_paths(release_dir, manifest)
    for name, path in files:
        if name == "SHA256SUMS.txt":
            expected = sha256_file(installer_path)
            line = next(
                (
                    item
                    for item in path.read_text(encoding="utf-8").splitlines()
                    if item.endswith("  " + installer_name)
                ),
                "",
            )
            if not line.startswith(expected):
                raise PublishError("SHA256SUMS.txt не совпадает с установщиком.")
    return manifest, files


def find_release(repository: str, tag: str, token: str) -> dict | None:
    url = api_url(repository, f"/releases/tags/{urllib.parse.quote(tag, safe='')}")
    try:
        result = request_json("GET", url, token)
        if not isinstance(result, dict):
            raise PublishError("GitHub API вернул неожиданное описание релиза.")
        return result
    except ApiError as exc:
        if exc.status == 404:
            return None
        raise


def delete_asset(asset: dict, token: str) -> None:
    asset_id = asset.get("id")
    upload_url = asset.get("url")
    if not asset_id or not isinstance(upload_url, str):
        return
    request = urllib.request.Request(
        upload_url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="DELETE",
    )
    try:
        with urllib.request.urlopen(request, timeout=120, context=_SSL_CONTEXT) as response:
            response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1000]
        raise PublishError(
            f"Не удалось удалить старый файл релиза {asset.get('name')}: {detail}"
        ) from exc


def upload_asset(
    repository: str,
    release_id: int,
    name: str,
    path: Path,
    token: str,
) -> None:
    query = urllib.parse.urlencode({"name": name})
    url = f"{UPLOAD_ROOT}/repos/{repository}/releases/{release_id}/assets?{query}"
    content = path.read_bytes()
    request = urllib.request.Request(
        url,
        data=content,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(content)),
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="POST",
    )
    result = _open_json(request)
    if not isinstance(result, dict):
        raise PublishError(f"GitHub API вернул неожиданный ответ при загрузке {name}.")
    if int(result.get("size", -1)) != len(content):
        raise PublishError(f"GitHub загрузил {name} не полностью.")


def publish(release_dir: Path, repository: str, token: str, target: str, dry_run: bool) -> None:
    manifest, files = validate_release(release_dir)
    version = str(manifest["version"])
    tag = str(manifest["tag"])
    name = f"Android Test Helper {version}"
    notes = str(manifest.get("notes") or "")

    if dry_run:
        print(f"Черновик релиза {tag} ({name}), целевая ветка {target}.")
        print("Файлы для загрузки:")
        for asset_name, path in files:
            print(f"  {asset_name} ({path.stat().st_size:,} байт)")
        print("Релиз не опубликован: включён --dry-run.")
        return

    release = find_release(repository, tag, token)
    if release is not None:
        if not release.get("draft"):
            raise PublishError(
                f"Релиз {tag} уже опубликован. Выпустите новую версию, "
                "не заменяя файлы существующего релиза."
            )
        release_id = int(release["id"])
        print(f"Используется черновик релиза {tag} (id {release_id}).")
        request_json(
            "PATCH",
            api_url(repository, f"/releases/{release_id}"),
            token,
            payload={
                "name": name,
                "body": notes,
                "draft": True,
                "prerelease": False,
            },
        )
    else:
        created = request_json(
            "POST",
            api_url(repository, "/releases"),
            token,
            payload={
                "tag_name": tag,
                "target_commitish": target,
                "name": name,
                "body": notes,
                "draft": True,
                "prerelease": False,
            },
        )
        if not isinstance(created, dict):
            raise PublishError("GitHub API не вернул сведения о созданном релизе.")
        release_id = int(created["id"])
        print(f"Создан черновик релиза {tag} (id {release_id}).")

    assets = request_json(
        "GET", api_url(repository, f"/releases/{release_id}/assets"), token
    )
    existing = assets if isinstance(assets, list) else []
    by_name = {str(item.get("name")): item for item in existing if isinstance(item, dict)}
    for asset_name, path in files:
        if asset_name in by_name:
            print(f"Удаляется старый файл черновика: {asset_name}")
            delete_asset(by_name[asset_name], token)
        print(f"Загрузка: {asset_name} ({path.stat().st_size:,} байт)")
        upload_asset(repository, release_id, asset_name, path, token)

    published = request_json(
        "PATCH",
        api_url(repository, f"/releases/{release_id}"),
        token,
        payload={"draft": False, "prerelease": False},
    )
    if not isinstance(published, dict):
        published = {}
    html_url = published.get("html_url") or f"https://github.com/{repository}/releases/tag/{tag}"
    print(f"Релиз опубликован: {html_url}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Публикация подписанного релиза Android Test Helper на GitHub."
    )
    parser.add_argument(
        "--release-dir",
        type=Path,
        required=True,
        help="Папка installer/release/<версия> с четырьмя файлами релиза.",
    )
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY") or REPOSITORY,
        help="Репозиторий GitHub в формате владелец/имя.",
    )
    parser.add_argument(
        "--target",
        default="main",
        help="Ветка или коммит для тега, если тег ещё не создан.",
    )
    parser.add_argument(
        "--token-env",
        default="GITHUB_TOKEN",
        help="Имя переменной окружения с токеном GitHub.",
    )
    parser.add_argument(
        "--token-file",
        type=Path,
        default=None,
        help="Файл с токеном GitHub (если не используется переменная окружения).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Проверить файлы и показать план без обращения к GitHub.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    if not sys.stdout.isatty():
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except (AttributeError, ValueError):
            pass
    args = parse_args(argv)
    try:
        token = os.environ.get(args.token_env, "").strip()
        if not token and args.token_file is not None:
            token = args.token_file.read_text(encoding="utf-8").strip()
        if not args.dry_run and not token:
            raise PublishError(
                f"Не задан токен GitHub: установите {args.token_env} "
                "или укажите --token-file."
            )
        publish(
            args.release_dir.resolve(),
            args.repo.strip(),
            token,
            args.target,
            args.dry_run,
        )
        return 0
    except PublishError as error:
        print(f"Ошибка публикации: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PublishError as error:
        print(f"Ошибка публикации: {error}", file=sys.stderr)
        raise SystemExit(1)
