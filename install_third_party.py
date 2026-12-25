"""
Video_Downloader
Copyright (C) 2026-Present Klochay Alexander

This file is part of Video_Downloader.
It is licensed under the GNU General Public License v3.0 or later.
See the LICENSE file for details.
"""

import hashlib
import json
import os
import platform
import shutil
import subprocess
import tempfile
import time
import urllib.request
from urllib.parse import urlparse
import zipfile
import importlib.metadata
import sys
import argparse
import importlib

from common import (
    PROJECT_ROOT,
    THIRD_PARTY_APPS_DIR,
    THIRD_PARTY_LICENSES_DIR,
    THIRD_PARTY_MANIFEST_PATH,
    THIRD_PARTY_DIR,
    log_line,
    ask,
    clean_tab_in_text,
    run_with_crash_guard,
)


# ---------------------------------------------------------------------------
# Закреплённые версии и источники.
# URL и SHA-256 необходимо обновлять вместе после независимой проверки.
# ---------------------------------------------------------------------------

YTDLP_VERSION = "2026.12.12"
YTDLP_SHA256 = "4ecf269cf8d492df9a1e5c8b52658a2b531bb18cb7739045229707fa3d8c76b6"
YTDLP_SOURCES = [
    {
        "url": f"https://github.com/yt-dlp/yt-dlp/releases/download/{YTDLP_VERSION}/yt-dlp.exe",
        "sha256": YTDLP_SHA256,
        "archive": "exe",
    },
]
YTDLP_EXTRA_FILES = {
    "LICENSE": f"https://raw.githubusercontent.com/yt-dlp/yt-dlp/{YTDLP_VERSION}/LICENSE",
    "THIRD_PARTY_LICENSES.txt": f"https://raw.githubusercontent.com/yt-dlp/yt-dlp/{YTDLP_VERSION}/THIRD_PARTY_LICENSES.txt",
    "Maintainers.md": f"https://raw.githubusercontent.com/yt-dlp/yt-dlp/{YTDLP_VERSION}/Maintainers.md",
}

FFMPEG_VERSION = "9.1"
FFMPEG_SHA256 = "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd"
FFMPEG_SOURCES = [
    {
        "url": f"https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-{FFMPEG_VERSION}-essentials_build.zip",
        "sha256": FFMPEG_SHA256,
        "archive": "zip",
    },
    {
        "url": f"https://github.com/GyanD/codexffmpeg/releases/download/{FFMPEG_VERSION}/ffmpeg-{FFMPEG_VERSION}-essentials_build.zip",
        "sha256": FFMPEG_SHA256,
        "archive": "zip",
    },
]
FFMPEG_EXTRA_FILES = {
    "LICENSE": f"https://raw.githubusercontent.com/FFmpeg/FFmpeg/n{FFMPEG_VERSION}/COPYING.GPLv3",
}

ARIA2_VERSION = "1.37.0"
ARIA2_SHA256 = "67d015301eef0b612191212d564c5bb0a14b5b9c4796b76454276a4d28d9b288"
ARIA2_SOURCES = [
    {
        "url": f"https://github.com/aria2/aria2/releases/download/release-{ARIA2_VERSION}/aria2-{ARIA2_VERSION}-win-64bit-build1.zip",
        "sha256": ARIA2_SHA256,
        "archive": "zip",
    },
    {
        "url": f"https://sourceforge.net/projects/aria2.mirror/files/release-{ARIA2_VERSION}/aria2-{ARIA2_VERSION}-win-64bit-build1.zip/download",
        "sha256": ARIA2_SHA256,
        "archive": "zip",
    },
]
ARIA2_EXTRA_FILES = {
    "COPYING": f"https://raw.githubusercontent.com/aria2/aria2/release-{ARIA2_VERSION}/COPYING",
    "AUTHORS": f"https://raw.githubusercontent.com/aria2/aria2/release-{ARIA2_VERSION}/AUTHORS",
    "LICENSE.OpenSSL": f"https://raw.githubusercontent.com/aria2/aria2/release-{ARIA2_VERSION}/LICENSE.OpenSSL",
}

TRUSTSTORE_VERSION = "0.10.5"
TRUSTSTORE_EXTRA_FILES = {
    "LICENSE": f"https://raw.githubusercontent.com/sethmlarson/truststore/v{TRUSTSTORE_VERSION}/LICENSE",
}

USER_AGENT = "ThirdPartyDependencyInstaller"
CHUNK_SIZE = 1024 * 1024
REQUEST_TIMEOUT = 35

COMPONENTS = {
    "yt-dlp": {
        "kind": "executable",
        "title": "yt-dlp",
        "version": YTDLP_VERSION,
        "description": "загрузка видео и аудио",
        "license": "Unlicense",
        "source_code_url": f"https://github.com/yt-dlp/yt-dlp/tree/{YTDLP_VERSION}",
        "sources": YTDLP_SOURCES,
        "executables": {
            "yt-dlp.exe": ["--version"],
        },
        "extra_files": YTDLP_EXTRA_FILES,
    },
    "ffmpeg": {
        "kind": "executable",
        "title": "FFmpeg",
        "version": FFMPEG_VERSION,
        "description": "обработка и объединение аудио/видео",
        "license": "GPL-3.0-only",
        "source_code_url": f"https://github.com/FFmpeg/FFmpeg/tree/n{FFMPEG_VERSION}",
        "sources": FFMPEG_SOURCES,
        "executables": {
            "ffmpeg.exe": ["-version"],
            "ffprobe.exe": ["-version"],
        },
        "extra_files": FFMPEG_EXTRA_FILES,
        "notes": [],  #
    },
    "aria2": {
        "kind": "executable",
        "title": "aria2",
        "version": ARIA2_VERSION,
        "description": "параллельный загрузчик для ускорения загрузки",
        "license": "GPL-2.0-or-later",
        "source_code_url": f"https://github.com/aria2/aria2/tree/release-{ARIA2_VERSION}",
        "sources": ARIA2_SOURCES,
        "executables": {
            "aria2c.exe": ["--version"],
        },
        "extra_files": ARIA2_EXTRA_FILES,
    },
    "truststore": {
        "kind": "python_package",
        "title": "truststore",
        "version": TRUSTSTORE_VERSION,
        "description": "проверка TLS-сертификатов через хранилища доверенных сертификатов ОС",
        "license": "MIT",
        "distribution": "truststore",
        "import_name": "truststore",
        "source_code_url": f"https://github.com/sethmlarson/truststore/tree/v{TRUSTSTORE_VERSION}",
        "extra_files": TRUSTSTORE_EXTRA_FILES
    },
}


def section(name: str) -> None:
    print(f"{'-' * (len(name) + 2)}\n[{name}]\n{'-' * (len(name) + 2)}")


# ---------------------------------------------------------------------------
# Проверка установленных программ
# ---------------------------------------------------------------------------


def run_version(executable: str, args: list[str] | None = None) -> str:
    command = [executable] + (
        args if args is not None else ["--version"]
    )

    completed = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    completed.check_returncode()

    return (completed.stdout or "").strip()


def validate_component(name: str, directory: str) -> None:
    """Проверяет наличие EXE и заявленную версию компонента."""
    config = COMPONENTS[name]
    expected = config["version"]

    for filename, args in config["executables"].items():
        executable = os.path.join(directory, filename)

        if not os.path.isfile(executable):
            raise RuntimeError(f"Не найден файл: {executable}")

        reported = run_version(executable, args)
        first_line = reported.splitlines()[0] if reported else ""
        words = first_line.split()

        if name == "yt-dlp":
            actual = words[0] if words else ""
        else:
            # ffmpeg version ..., ffprobe version ..., aria2 version ...
            actual = words[2] if len(words) >= 3 and words[1] == "version" else ""

        if name == "ffmpeg":
            # Например: 9.1-essentials_build-www.gyan.dev
            actual = actual.split("-", 1)[0]

        if actual != expected:
            raise RuntimeError(f"Версия {filename} отличается от ожидаемой: ожидалось {expected}, получено {first_line[:300]!r}")


def python_package_is_importable(import_name: str) -> bool:
    """Проверяет, доступен ли Python-модуль в текущем окружении."""
    try:
        importlib.import_module(import_name)
        return True
    except ImportError as exc:
        log_line(f"[dependencies] Не удалось импортировать {import_name}: {exc}")
        return False


def find_current_python_package(name: str) -> dict[str, str] | None:
    config = COMPONENTS[name]

    # В собранном приложении пакет должен быть встроен в EXE.
    # Метаданные pip-дистрибутива при этом могут отсутствовать.
    if getattr(sys, "frozen", False) or "__compiled__" in globals():
        import_name = config["import_name"]

        if python_package_is_importable(import_name):
            return {}

        return None

    distribution = config["distribution"]
    expected = config["version"]

    try:
        installed = importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        return None

    if installed != expected:
        return None

    # Дополнительно проверяем, что пакет действительно импортируется.
    if not python_package_is_importable(config["import_name"]):
        return None

    return {}


def find_current_component(name: str) -> dict[str, str] | None:
    config = COMPONENTS[name]

    if config["kind"] == "python_package":
        return find_current_python_package(name)

    if config["kind"] == "executable":
        directory = os.path.join(THIRD_PARTY_APPS_DIR, name)

        try:
            validate_component(name, directory)
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            log_line(f"[dependencies] {name}: {exc}")
            return None

        return {filename: os.path.join(directory, filename) for filename in config["executables"]}
    raise ValueError(f"Неизвестный тип компонента: {config['kind']!r}")


def directory_has_files(directory: str) -> bool:
    if not os.path.isdir(directory):
        return False

    return any(
        os.path.isfile(os.path.join(directory, name))
        for name in os.listdir(directory)
    )


# ---------------------------------------------------------------------------
# Загрузка и проверка целостности
# ---------------------------------------------------------------------------


def remove_if_exists(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()

    with open(path, "rb") as file:
        for chunk in iter(lambda: file.read(CHUNK_SIZE), b""):
            digest.update(chunk)

    return digest.hexdigest()


def download_file(url: str, destination: str) -> None:
    parent = os.path.dirname(destination)
    if parent:
        os.makedirs(parent, exist_ok=True)

    temporary = destination + ".part"
    remove_if_exists(temporary)

    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})

    print(f"Скачиваю из: {url}")

    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            total_header = response.headers.get("Content-Length")
            total = int(total_header) if total_header and total_header.isdigit() else 0

            downloaded = 0
            last_print = 0.0

            with open(temporary, "wb") as output:
                while True:
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break

                    output.write(chunk)
                    downloaded += len(chunk)
                    now = time.monotonic()

                    if now - last_print >= 0.25:
                        if total:
                            percent = downloaded * 100 / total
                            text = f"Загрузка: {downloaded / 1048576:.1f} / {total / 1048576:.1f} MB ({percent:.1f}%)"
                        else:
                            text = f"Загружено: {downloaded / 1048576:.1f} MB"

                        print("\r" + text, end="", flush=True)
                        last_print = now

            if downloaded == 0:
                raise RuntimeError("Источник вернул пустой файл.")

            if total and downloaded != total:
                raise RuntimeError(f"Загрузка неполная: получено {downloaded} из {total} байт.")

        # Убираем незавершённую строку прогресса из буфера логирования.
        print("\r", end="", flush=True)
        print()

        os.replace(temporary, destination)
        print(f"Загружено: {downloaded / 1048576:.2f} MB")
    except BaseException:
        print("\r", end="", flush=True)
        print()

        try:
            remove_if_exists(temporary)
        except OSError:
            pass

        raise


def download_verified(url: str, expected_sha256: str, destination: str) -> None:
    download_file(url, destination)
    actual = sha256_file(destination)

    if actual.lower() != expected_sha256.lower():
        remove_if_exists(destination)

        raise RuntimeError(
            "SHA-256 не совпадает!\n"
            f"Ожидалось: {expected_sha256}\n"
            f"Получено:  {actual}"
        )

    print(f"SHA-256 совпадает: {actual}")


def fetch_text_file(url: str, destination: str) -> bool:
    try:
        download_file(url, destination)
        return True
    except Exception as exc:
        print(f"Не удалось получить {os.path.basename(destination)}: {exc}")
        return False


def fetch_missing_extra_files(extra_files: dict, directory: str) -> bool:
    """Дополняет дополнительные файлы, не скачанные из архива."""
    os.makedirs(directory, exist_ok=True)
    extra_files_ok = True

    for filename, url in extra_files.items():
        if url == "[url_unknown]":
            continue
        destination = os.path.join(directory, filename)

        if not os.path.isfile(destination):
            downloaded = fetch_text_file(url, destination)
            extra_files_ok = downloaded and extra_files_ok
    return extra_files_ok


# ---------------------------------------------------------------------------
# Распаковка архивов
# ---------------------------------------------------------------------------


def safe_zip_members(archive: zipfile.ZipFile):
    """Возвращает (ZipInfo, части_пути) для обычных относительных имён.

    Файлы затем сохраняются только под разрешёнными именами:
    пути из архива напрямую для записи не используются.
    """
    for info in archive.infolist():
        if info.is_dir():
            continue

        normalized = info.filename.replace("\\", "/")

        if normalized.startswith("/"):
            continue

        raw_parts = normalized.split("/")

        if ".." in raw_parts:
            continue

        # Отсекаем Windows drive-префиксы и альтернативные потоки NTFS.
        if any(":" in part for part in raw_parts):
            continue

        parts = tuple(
            part for part in raw_parts
            if part not in {"", "."}
        )

        if parts:
            yield info, parts


def save_zip_member(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    destination: str,
) -> None:
    parent = os.path.dirname(destination)
    if parent:
        os.makedirs(parent, exist_ok=True)

    with archive.open(info, "r") as source:
        with open(destination, "wb") as output:
            shutil.copyfileobj(source, output, length=CHUNK_SIZE)


def extract_component_zip(
        name: str, archive_path: str, app_stage: str, license_stage: str,
        executables_files: dict, extra_files: dict
) -> None:
    found = set()

    with zipfile.ZipFile(archive_path) as archive:
        for info, parts in safe_zip_members(archive):
            basename = parts[-1]

            if basename in executables_files:
                save_zip_member(archive, info, os.path.join(app_stage, basename))
                found.add(basename)
            elif basename in extra_files:
                save_zip_member(archive, info, os.path.join(license_stage, basename))

    missing = sorted(set(executables_files) - found)
    if missing:
        raise RuntimeError(f"В архиве {name} не найдены: " + ", ".join(missing))


# ---------------------------------------------------------------------------
# Замена установленного каталога
# ---------------------------------------------------------------------------


def retry_windows_operation(operation, description: str, *, attempts: int = 8, delay: float = 0.75):
    """
    Повторяет файловую операцию, если Windows временно отказала из-за блокировки файла антивирусом или другим процессом.
    """
    last_error = None

    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except OSError as exc:
            last_error = exc

            winerror = getattr(exc, "winerror", None)
            retryable = (
                isinstance(exc, PermissionError)
                or winerror in {
                    5,   # ERROR_ACCESS_DENIED
                    32,  # ERROR_SHARING_VIOLATION
                    33,  # ERROR_LOCK_VIOLATION
                }
            )

            if not retryable or attempt >= attempts:
                raise

            remaining = attempts - attempt
            print(
                f"Файл временно занят или заблокирован: {description}. "
                f"Повтор через {delay:.1f} сек. "
                f"Осталось попыток: {remaining}"
            )
            time.sleep(delay)
            delay = min(delay * 1.5, 5.0)

    if last_error is not None:
        raise last_error


def commit_directory(staged: str, destination: str) -> None:
    os.makedirs(os.path.dirname(destination), exist_ok=True)

    backup = destination + ".previous"

    if os.path.exists(backup):
        retry_windows_operation(lambda: shutil.rmtree(backup), f"удаление старой резервной копии {backup}")

    had_old = os.path.exists(destination)

    if had_old:
        retry_windows_operation(lambda: os.replace(destination, backup), f"перемещение старого каталога {destination}")

    try:
        retry_windows_operation(lambda: os.replace(staged, destination), f"установка каталога {destination}",)

    except BaseException:
        # Если новая версия не установилась, возвращаем старую.
        if had_old and os.path.exists(backup) and not os.path.exists(destination):
            try:
                retry_windows_operation(lambda: os.replace(backup, destination), f"восстановление старого каталога {destination}")
            except Exception as rollback_error:
                raise RuntimeError(f"Не удалось установить {destination}, а также не удалось восстановить старую версию: {rollback_error}") from rollback_error

        raise

    else:
        if os.path.exists(backup):
            try:
                retry_windows_operation(lambda: shutil.rmtree(backup), f"удаление резервной копии {backup}", attempts=5, delay=1.0)
            except OSError as exc:
                # Удаление backup не должно считаться ошибкой успешной установки.
                print(f"ПРЕДУПРЕЖДЕНИЕ: не удалось удалить резервную копию {backup}: {exc}")


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


def write_manifest(results: dict[str, dict]) -> None:
    os.makedirs(THIRD_PARTY_DIR, exist_ok=True)

    existing = {}

    if os.path.isfile(THIRD_PARTY_MANIFEST_PATH):
        try:
            with open(THIRD_PARTY_MANIFEST_PATH, "r", encoding="utf-8") as file:
                existing = json.load(file)
        except (OSError, ValueError):
            existing = {}

    components = existing.get("components", {}) if isinstance(existing, dict) else {}

    if not isinstance(components, dict):
        components = {}

    # При already-installed не теряем записанные ранее URL и SHA-256.
    for name, result in results.items():
        previous = components.get(name, {})
        if not isinstance(previous, dict):
            previous = {}

        components[name] = {**previous, **result}

    manifest = {
        "schema_version": 1,
        "managed_by": "install_third_party.py",
        "components": components,
    }

    temporary = THIRD_PARTY_MANIFEST_PATH + ".tmp"

    with open(temporary, "w", encoding="utf-8", newline="\n") as file:
        json.dump(manifest, file, ensure_ascii=False, indent=2)
        file.write("\n")

    os.replace(temporary, THIRD_PARTY_MANIFEST_PATH)


# ---------------------------------------------------------------------------
# Установка
# ---------------------------------------------------------------------------
def save_ffmpeg_buildconf_notes(app_dir: str, name: str) -> None:
    executable = os.path.join(app_dir, "ffmpeg.exe")
    output = run_version(executable, ["-version"])

    for line in output.split("\n"):
        if line.startswith("configuration: "):
            notes = COMPONENTS[name].get("notes", [])

            if isinstance(notes, list):
                notes.append(line)
                COMPONENTS[name]["notes"] = notes
                break
            else:
                raise RuntimeError(f"В 'notes' должен быть список! Получено {notes}")


def install_python_package(name: str) -> dict:
    config = COMPONENTS[name]

    if getattr(sys, "frozen", False) or "__compiled__" in globals():
        import_name = config["import_name"]

        if python_package_is_importable(import_name):
            print(f"{config['distribution']} доступен во встроенном приложении через импорт {import_name}.")
            return {
                "version": config["version"],
                "status": "already-installed",
                "package_manager": "bundled",
                "distribution": config["distribution"],
                "extra_files_downloaded": True,
            }

        raise RuntimeError(f"{name}: встроенный модуль {import_name!r} не удалось импортировать.")

    requirement = f"{config['distribution']}=={config['version']}"

    command = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-input", requirement]

    print(f"Скачиваю {requirement} с помощью pip...")

    completed = subprocess.run(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        timeout=300, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )

    if completed.returncode != 0:
        raise RuntimeError(f"Не удалось установить {requirement}:\n{(completed.stdout or '')[-3000:]}")

    found = find_current_python_package(name)
    if found is None:
        raise RuntimeError(f"После установки не найдена ожидаемая версия {requirement}.")

    print(f"{config['distribution']} {config['version']} успешно установлен.")

    license_destination = os.path.join(THIRD_PARTY_LICENSES_DIR, name)
    extra_files_ok = fetch_missing_extra_files(config.get("extra_files", {}), license_destination)

    print(f"Сохраняю лицензионные файлы в {license_destination}...")

    if not extra_files_ok:
        print("ПРЕДУПРЕЖДЕНИЕ: не все дополнительные файлы удалось получить.")

    return {
        "version": config["version"],
        "status": "installed",
        "package_manager": "pip",
        "distribution": config["distribution"],
        "extra_files_downloaded": extra_files_ok,
    }


def install_executable_component(name: str) -> dict:
    config = COMPONENTS[name]
    title = config["title"]
    version = config["version"]

    destination = os.path.join(THIRD_PARTY_APPS_DIR, name)
    license_destination = os.path.join(THIRD_PARTY_LICENSES_DIR, name)

    executables = config["executables"]
    extra_files = config.get("extra_files", {})

    errors = []
    used_source = None
    extra_files_ok = True

    with tempfile.TemporaryDirectory(prefix=f"{name}-", dir=THIRD_PARTY_DIR) as temp_dir:
        app_stage = None
        license_stage = None

        for index, source in enumerate(config["sources"], start=1):
            archive_type = source["archive"]

            downloaded = os.path.join(temp_dir, f"download-{index}.{archive_type}")
            app_stage = os.path.join(temp_dir, f"app-stage-{index}")
            license_stage = os.path.join(temp_dir, f"license-stage-{index}")

            os.makedirs(app_stage)
            os.makedirs(license_stage)

            try:
                print(f"Пробую источник {index}/{len(config['sources'])}...")

                download_verified(source["url"], source["sha256"], downloaded)

                if archive_type == "exe":
                    if len(executables) != 1:
                        raise RuntimeError(f"EXE-источник компонента {name} должен иметь ровно один исполняемый файл.")
                    shutil.copy2(downloaded, os.path.join(app_stage, next(iter(executables))))
                elif archive_type == "zip":
                    extract_component_zip(
                        name=name, archive_path=downloaded, app_stage=app_stage, license_stage=license_stage,
                        executables_files=executables, extra_files=extra_files
                    )
                else:
                    raise RuntimeError(f"Неподдерживаемый формат: {archive_type}")

                # Проверяем временную установку до замены рабочей.
                validate_component(name, app_stage)
            except Exception as exc:
                errors.append(f"{source['url']}: {exc}")
                print(f"Источник не подошёл: {exc}")
                continue

            used_source = source
            break

        if used_source is None:
            raise RuntimeError(f"Не удалось установить {title}.\n" + "\n".join(errors))

        # Скачиваются только дополнительные файлы с URL.
        # Значения "[skip]" здесь ничего не делают.
        extra_files_ok = fetch_missing_extra_files(extra_files, license_stage)

        print(f"Перемещаю программы в {destination}...")
        commit_directory(app_stage, destination)

        print(f"Сохраняю лицензионные файлы в {license_destination}...")
        commit_directory(license_stage, license_destination)

    print(f"{title} {version} успешно установлен.")

    if not extra_files_ok:
        print("ПРЕДУПРЕЖДЕНИЕ: не все дополнительные файлы удалось скачать.")

    result = {
        "version": version,
        "status": "installed",
        "source_url": used_source["url"],
        "extra_files_downloaded": extra_files_ok,
    }

    if used_source["archive"] == "exe":
        result["binary_sha256"] = used_source["sha256"]
    else:
        result["archive_sha256"] = used_source["sha256"]

    if name == "ffmpeg":
        result["variant"] = "Essentials Static"

    return result


def install_component(name: str, force: bool) -> dict:
    config = COMPONENTS[name]
    title = config["title"]
    version = config["version"]
    kind = config["kind"]

    section(title)

    current = not force and find_current_component(name) is not None

    if current:
        print(f"Уже установлен: {title} {version}. Проверяю дополнительные файлы.")

        result = {"version": version, "status": "already-installed"}
        return result

    if kind == "executable":
        result = install_executable_component(name)
    elif kind == "python_package":
        result = install_python_package(name)
    else:
        raise ValueError(f"Неизвестный тип компонента {name!r}: {kind!r}")
    return result


def installation_supported() -> bool:
    return os.name == "nt" and platform.machine().lower() in {"amd64", "x86_64", "x64"}


def install_components(selected: set[str], *, force: bool = False) -> int:
    """Устанавливает выбранные компоненты; не читает CLI и не открывает лог."""
    unknown = selected.difference(COMPONENTS)
    if unknown:
        raise ValueError(f"Неизвестные компоненты: {', '.join(sorted(unknown))}")

    if not selected:
        return 0

    if not installation_supported():
        print("Этот установщик рассчитан на Windows x64.")
        return 2

    for directory in (THIRD_PARTY_DIR, THIRD_PARTY_APPS_DIR, THIRD_PARTY_LICENSES_DIR):
        os.makedirs(directory, exist_ok=True)

    results = {}
    failures = {}

    for name in COMPONENTS:
        if name not in selected:
            continue

        try:
            results[name] = install_component(name, force)
        except Exception as exc:
            failures[name] = str(exc)
            print(f"ОШИБКА установки {name}: {exc}")

    if results:
        write_manifest(results)

    section("Результат установки")
    for name in COMPONENTS:
        if name in results:
            print(f"{name} {results[name]['version']}: {results[name]['status']}")
        elif name in failures:
            print(f"{name}: ошибка")
    return 1 if failures else 0


def save_third_party_components(json_path=None):
    if json_path is None:
        json_path = os.path.join(PROJECT_ROOT, "THIRD_PARTY_NOTICES.json")
    else:
        json_path = json_path.strip()

        if not json_path:
            raise ValueError("Не указан путь к JSON-файлу.")

        json_path = os.path.abspath(json_path)

    if os.path.isdir(json_path):
        raise ValueError(f"Ожидался путь к JSON-файлу, получен путь к папке: {json_path}")

    if os.path.splitext(json_path)[1].lower() != ".json":
        raise ValueError(f"Файл должен иметь расширение .json: {json_path}")

    os.makedirs(os.path.dirname(json_path), exist_ok=True)

    components = {}

    for name, config in COMPONENTS.items():
        entry = dict(config)

        if entry["kind"] == "executable":
            app_dir = os.path.join(THIRD_PARTY_APPS_DIR, name)

            if name == "ffmpeg":
                executable = os.path.join(app_dir, "ffmpeg.exe")
                version_info = run_version(executable, ["-version"])

                for line in version_info.split("\n"):
                    if line.startswith("configuration: "):
                        notes = entry.get("notes", [])

                        if isinstance(notes, list):
                            configuration = line.removeprefix("configuration: ").strip()
                            note = "Параметры сборки FFmpeg (`ffmpeg -version`):\n\n  ```text\n"
                            for option in configuration.split():
                                note += f"  {option}\n"
                            note += "  ```"
                            notes.append(note)
                            entry["notes"] = notes
                            break
                        else:
                            raise RuntimeError(f"В 'notes' должен быть список! Получено {notes}")

            entry.setdefault(
                "app_dir",
                os.path.relpath(app_dir, PROJECT_ROOT).replace(os.sep, "/"),
            )

        entry.setdefault(
            "license_dir",
            os.path.relpath(os.path.join(THIRD_PARTY_LICENSES_DIR, name), PROJECT_ROOT).replace(os.sep, "/"),
        )
        components[name] = entry

    data = {"schema_version": 1, "components": components}

    with open(json_path, "w", encoding="utf-8", newline="\n") as file:
        json.dump(data, file, ensure_ascii=False, indent=4)

    print(f"THIRD_PARTY_NOTICES.json успешно создан: {json_path}")


def make_third_party_notices_file():
    """
    старая генерация third_party_notices :)

    сейчас она добавлена и улучшена в https://github.com/Zapzatron/Build_Maker
    """
    third_party_notices_file_path = os.path.join(PROJECT_ROOT, "THIRD_PARTY_NOTICES.md")

    print(f"Создаю THIRD_PARTY_NOTICES.md с описанием сторонних компонентов.")

    third_party_description = ""
    executable_third_party_description_template = """\
    ## {num}. {name}
    - Компоненты: {components}
    - Версия: `{version}`
    - Лицензия: `{license}`
    - Описание: {description}
    - Расположение исполняемых файлов: `{executable_dir}`
    - Расположение лицензионных файлов: `{licenses_dir}`
    - Источники для установки бинарного файла: {install_urls}
    - SHA-256 для загруженного `{file_to_check_sha256}`: `{sha256}`
    - Исходный код: {source_code_url}
    - Дополнительные файлы: {extra_files}
    """.strip()
    python_package_third_party_description_template = """\
    ## {num}. {name}
    - Версия: `{version}`
    - Лицензия: `{license}`
    - Описание: {description}
    - Расположение лицензионных файлов: `{licenses_dir}`
    - Исходный код: {source_code_url}
    - Дополнительные файлы: {extra_files}
    """.strip()

    for num, (name, config) in enumerate(COMPONENTS.items(), start=1):
        executable_dir = os.path.relpath(os.path.join(THIRD_PARTY_APPS_DIR, name), PROJECT_ROOT)
        licenses_dir = os.path.relpath(os.path.join(THIRD_PARTY_LICENSES_DIR, name), PROJECT_ROOT)

        extra_files = ""
        for extra_file_name, extra_file_url in config["extra_files"].items():
            if extra_file_url == "[url_unknown]":
                if os.path.isfile(os.path.join(THIRD_PARTY_LICENSES_DIR, name, extra_file_name)):
                    extra_files += f"`{extra_file_name}`, "
                continue
            extra_files += f"[{extra_file_name}]({extra_file_url}), "

        if config["kind"] == "executable":
            components = ""
            for component in config["executables"]:
                components += f"`{component}`, "
            install_urls = ""
            file_to_check_sha256 = ""
            sha256 = ""
            for source in config["sources"]:
                install_urls += f"[{urlparse(source['url']).netloc}]({source['url']}), "
                if source['sha256'] != sha256.strip(", "):
                    sha256 += f"{source['sha256']}, "
                    file_to_check_sha256 = os.path.basename(source['url'])

            third_party_description += executable_third_party_description_template.format(
                num=num, name=name, components=components.strip(", "), version=config["version"],
                license=config["license"],
                description=config["description"], executable_dir=executable_dir, licenses_dir=licenses_dir,
                install_urls=install_urls.strip(", "), file_to_check_sha256=file_to_check_sha256,
                sha256=sha256.strip(", "),
                source_code_url=config["source_code_url"], extra_files=extra_files.strip(", "),
            )

            if name == "ffmpeg":
                third_party_description += f"- Полная конфигурация сборки: `{os.path.join(licenses_dir, 'buildconf.txt')}`"
        elif config["kind"] == "python_package":
            third_party_description += python_package_third_party_description_template.format(
                num=num, name=name, version=config["version"], license=config["license"], description=config["description"],
                licenses_dir=licenses_dir, source_code_url=config["source_code_url"], extra_files=extra_files.strip(", "),
            )
        else:
            raise ValueError(f"Неизвестный тип компонента: {config['kind']!r}")

        third_party_description += "\n"


    third_party_notices_text = f"""\
    # Сторонние компоненты / Third-Party Notices
    > **ВНИМАНИЕ:** Этот файл был создан автоматически в `install_third_party.py`.  
    
    ## Способ установки
    Сторонние исполняемые файлы не включены в дистрибутив Video_Downloader.  
    Они загружаются отдельно при запуске программы после подтверждения пользователя. 
    SHA-256 автоматически проверяется до распаковки архива и установки файлов.  
    Исполняемые файлы не модифицируются программой. Лицензионные уведомления сохраняются отдельно.  
    
    {third_party_description}
    """
    third_party_notices_text = clean_tab_in_text(third_party_notices_text).strip()

    # print(third_party_notices_text)

    with open(third_party_notices_file_path, "w", encoding="utf-8", newline="\n") as file:
        file.write(third_party_notices_text)

    if os.path.isfile(third_party_notices_file_path):
        print(f"THIRD_PARTY_NOTICES.md успешно создан.")
    else:
        print(f"ПРЕДУПРЕЖДЕНИЕ: Не удалось создать THIRD_PARTY_NOTICES.md.")


def ensure_dependencies(*, allow_install: bool) -> dict[str, str]:
    """Возвращает пути к проверенным EXE; при согласии ставит недостающие."""
    paths: dict[str, str] = {}
    pending: set[str] = set()

    for name in COMPONENTS:
        found = find_current_component(name)
        if found is None:
            pending.add(name)
        else:
            paths.update(found)

    if not pending:
        return paths

    print("\nНужно установить или обновить компоненты:")
    for name, config in COMPONENTS.items():
        if name in pending:
            print(f"- {config['title']} {config['version']} — {config['description']}")

    if not installation_supported():
        print("[i] Встроенная установка доступна только на Windows x64.")
        return paths

    if not allow_install:
        print("[i] В этом режиме установка не запускается.")
        return paths

    answer = ask("Установить сейчас? [да / нет] (Enter = да): ", "да")

    if answer.casefold() not in {"", "д", "да", "y", "yes"}:
        print("[i] Установка пропущена.")
        return paths

    code = install_components(pending)

    if code != 0:
        print("[!] Не все компоненты удалось установить. Подробности выше.")

    # Уже готовые компоненты повторно не запускаем.
    # При частичном успехе добавляем всё, что удалось установить.
    for name in COMPONENTS:
        if name in pending:
            found = find_current_component(name)
            if found is not None:
                paths.update(found)

    return paths


# ---------------------------------------------------------------------------
# Аргументы и запуск
# ---------------------------------------------------------------------------


def main() -> int:
    tools = ", ".join(COMPONENTS.keys())
    parser = argparse.ArgumentParser(description=f"Установка {tools} в папку приложения.")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--all", action="store_true", help="установить все компоненты")
    action.add_argument("--save_third_party_components", action="store_true", help="сохранить данные о сторонних компонентах в JSON")
    parser.add_argument("--json_path", default=None, help="путь выходного JSON-файла")
    args = parser.parse_args()

    if args.json_path is not None and not args.save_third_party_components:
        parser.error("--json_path используется с --save_third_party_components")

    if args.save_third_party_components:
        save_third_party_components(json_path=args.json_path)
        return 0

    if args.all:
        if not installation_supported():
            print("Этот установщик рассчитан на Windows x64.")
            return 2

        print(f"Папка приложения: {PROJECT_ROOT}")
        print(f"Каталог компонентов: {THIRD_PARTY_APPS_DIR}")
        return install_components(set(COMPONENTS))

    parser.print_help()
    return 0

if __name__ == "__main__":
    raise SystemExit(run_with_crash_guard(main, log_prefix="install_third_party", app_name=f"Установщик сторонних зависимостей для Video_Downloader"))
