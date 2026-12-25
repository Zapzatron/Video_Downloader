"""
Video_Downloader
Copyright (C) 2026-Present Klochay Alexander

This file is part of Video_Downloader.
It is licensed under the GNU General Public License v3.0 or later.
See the LICENSE file for details.
"""

import re
import os
import sys
import time
from uuid import uuid4


def application_root(script_file: str, *, compiled: bool = False) -> str:
    """Возвращает папку запущенного EXE или исходного скрипта."""
    if compiled:
        executable = sys.argv[0]  # Nuitka
    elif getattr(sys, "frozen", False):
        executable = sys.executable  # PyInstaller
    else:
        executable = script_file

    return os.path.dirname(os.path.abspath(executable))


def read_version(version_path):
    with open(version_path, encoding="utf-8-sig") as f:
        version = f.read().strip()

    if not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){3}", version):
        raise ValueError(f"В {version_path} нужны ровно четыре числа через точку, например 1.2.3.0. Получено: {version!r}")
    if any(int(part) > 65535 for part in version.split(".")):
        raise ValueError(f"Каждый компонент версии в {version_path} должен быть от 0 до 65535.")
    return version


IS_NUITKA = "__compiled__" in globals()
IS_COMPILED = IS_NUITKA or getattr(sys, "frozen", False)

PROJECT_ROOT = application_root(__file__, compiled=IS_NUITKA)
RESOURCE_ROOT = os.path.dirname(os.path.abspath(__file__))

THIRD_PARTY_DIR = os.path.join(PROJECT_ROOT, "third-party")
THIRD_PARTY_APPS_DIR = os.path.join(THIRD_PARTY_DIR, "apps")
THIRD_PARTY_LICENSES_DIR = os.path.join(THIRD_PARTY_DIR, "licenses")
THIRD_PARTY_MANIFEST_PATH = os.path.join(THIRD_PARTY_DIR, "installed-components.json")
LOG_DIR = os.path.join(PROJECT_ROOT, "logs")

try:
    APP_VERSION = read_version(os.path.join(RESOURCE_ROOT, "version.txt"))
    VERSION_ERROR = None
except (OSError, ValueError) as exc:
    APP_VERSION = "неизвестна"
    VERSION_ERROR = exc

_LOG_FH = None
_STDOUT_TEE = None
_STDERR_TEE = None


def log_line(text: str = "") -> None:
    """Записывает строку только в лог, без вывода на экран."""
    if _LOG_FH is None:
        return

    try:
        _LOG_FH.write(str(text or "").rstrip("\n") + "\n")
    except (OSError, ValueError):
        pass


class TeeStream:
    """Дублирует готовые строки консольного вывода в лог.

    Незавершённые строки прогресса с \\r в лог не записываются.
    Вехи прогресса вызывающий код может сохранять через log_line().
    """

    def __init__(self, real):
        self._real = real
        self._buf = ""
        self.encoding = getattr(real, "encoding", None) or "utf-8"
        self.errors = getattr(real, "errors", None) or "replace"

    def write(self, text):
        if not isinstance(text, str):
            raise TypeError("TeeStream.write() принимает строку")

        if self._real is not None:
            try:
                self._real.write(text)
            except (OSError, UnicodeError, ValueError):
                pass

        self._buf += text

        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)

            # CRLF — обычный конец строки. Если же строка несколько раз
            # перерисовывалась через \r, сохраняем её последний вариант.
            line = line.rstrip("\r").rsplit("\r", 1)[-1]
            log_line(line)

        if "\r" in self._buf:
            self._buf = self._buf.rsplit("\r", 1)[-1]

        return len(text)

    def end_line(self):
        """Сохраняет незавершённую строку, например приглашение input()."""
        if self._buf:
            log_line(self._buf)
            self._buf = ""

    def flush(self):
        if self._real is not None:
            try:
                self._real.flush()
            except (OSError, ValueError):
                pass

        if _LOG_FH is not None:
            try:
                _LOG_FH.flush()
            except (OSError, ValueError):
                pass

    def isatty(self):
        try:
            return self._real.isatty()
        except (AttributeError, OSError, ValueError):
            return False

    def fileno(self):
        if self._real is None:
            raise OSError("У потока нет файлового дескриптора")
        return self._real.fileno()

    def reconfigure(self, **kwargs):
        if self._real is not None:
            try:
                self._real.reconfigure(**kwargs)
            except (AttributeError, OSError, ValueError):
                pass

        if kwargs.get("encoding"):
            self.encoding = kwargs["encoding"]

        if kwargs.get("errors"):
            self.errors = kwargs["errors"]

    @property
    def closed(self):
        return getattr(self._real, "closed", False)


def _rotate_logs(prefix: str, keep: int = 30) -> None:
    """Удаляет старые логи только указанного приложения."""
    keep = max(1, keep)

    try:
        names = [
            name
            for name in os.listdir(LOG_DIR)
            if name.startswith(prefix + "_")
            and name.endswith(".txt")
            and os.path.isfile(os.path.join(LOG_DIR, name))
        ]
    except OSError:
        return

    def mtime(name):
        try:
            return os.path.getmtime(os.path.join(LOG_DIR, name))
        except OSError:
            return 0.0

    for name in sorted(names, key=mtime)[:-keep]:
        try:
            os.remove(os.path.join(LOG_DIR, name))
        except OSError:
            pass


def log_init(prefix: str, app_name: str, keep: int = 30) -> str | None:
    """Создаёт лог и включает дублирование stdout/stderr.

    Возвращает путь к файлу или None, если создать его не удалось.
    Повторный вызов предварительно закрывает предыдущую сессию.
    """
    global _LOG_FH, _STDOUT_TEE, _STDERR_TEE

    log_close()

    log_time_format = "%d-%m-%Y_%H-%M-%S"

    filename = f"{prefix}_{time.strftime(log_time_format)}_{uuid4().hex[:8]}.txt"
    path = os.path.join(LOG_DIR, filename)

    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        file = open(
            path,
            "x",
            encoding="utf-8",
            errors="replace",
            buffering=1,
        )
    except OSError:
        return None

    _LOG_FH = file

    _STDOUT_TEE = TeeStream(sys.stdout)
    _STDERR_TEE = TeeStream(sys.stderr)

    sys.stdout = _STDOUT_TEE
    sys.stderr = _STDERR_TEE

    _rotate_logs(prefix, keep)

    log_line(f"{app_name} — лог сессии {time.strftime(log_time_format)}")
    log_line(f"python {sys.version.split()[0]} / {sys.platform}")

    return path


def log_close() -> None:
    """Завершает лог и восстанавливает исходные stdout/stderr."""
    global _LOG_FH, _STDOUT_TEE, _STDERR_TEE

    for tee in (_STDOUT_TEE, _STDERR_TEE):
        if tee is not None:
            tee.end_line()
            tee.flush()

    if _STDOUT_TEE is not None and sys.stdout is _STDOUT_TEE:
        sys.stdout = _STDOUT_TEE._real

    if _STDERR_TEE is not None and sys.stderr is _STDERR_TEE:
        sys.stderr = _STDERR_TEE._real

    _STDOUT_TEE = None
    _STDERR_TEE = None

    if _LOG_FH is not None:
        try:
            _LOG_FH.close()
        except OSError:
            pass
        finally:
            _LOG_FH = None


def clean_tab_in_text(text: str) -> str:
    return re.sub(r'(^[ \t]+|[ \t]+(?=:))', '', text, flags=re.M)


def ask(prompt, default=None):
    try:
        val = input(prompt).strip()
    except EOFError:
        val = ""
    tee = sys.stdout
    if isinstance(tee, TeeStream):
        tee.end_line()      # ответ — с новой строки лога
    log_line(f"{prompt}{val or default or ''}")
    return val or (default if default is not None else "")


def ask_bool(prompt, *, default):
    answer = ask(prompt, "").strip().lower().rstrip(".")

    if not answer:
        return default
    if answer in ("да", "д", "yes", "y"):
        return True
    if answer in ("нет", "н", "no", "n"):
        return False


def wait_enter(prompt: str = "Нажмите Enter, чтобы закрыть окно...") -> None:
    """Ожидает Enter; при отсутствии ввода спокойно завершается."""
    try:
        input(prompt)
    except (EOFError, KeyboardInterrupt, OSError):
        pass


def run_with_crash_guard(main, *, log_prefix: str, app_name: str, short_description: str = "") -> int:
    """Открывает один лог на весь запуск и возвращает код завершения."""
    import traceback

    if os.name == "nt":
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass

    log_path = None
    interactive_exe = IS_COMPILED and len(sys.argv) == 1 and bool(sys.stdin and sys.stdin.isatty())

    try:
        app_name = f"{app_name} {APP_VERSION}"
        log_path = log_init(prefix=log_prefix, app_name=app_name)

        if short_description:
            short_description = " — " + short_description

        app_title = f"{app_name}{short_description}"
        print(f"{'=' * len(app_title)}\n{app_title}\n{'=' * len(app_title)}")

        application_root(__file__, compiled=IS_COMPILED)

        if log_path:
            print(f"Лог сессии: {log_path}")
        else:
            print(f"[!] Не удалось создать лог в {LOG_DIR}.")

        if VERSION_ERROR is not None:
            print(f"[!] Не удалось прочитать версию приложения: {VERSION_ERROR}")

        code = main() or 0

    except SystemExit as exc:
        # Например, argparse завершает --help с кодом 0,
        # а ошибку в аргументах — с кодом 2.
        if exc.code is None:
            code = 0
        elif isinstance(exc.code, int):
            code = exc.code
        else:
            print(exc.code, file=sys.stderr)
            code = 1
    except KeyboardInterrupt:
        print("\nПрервано пользователем.")
        code = 130
    except Exception:
        print("\n[x] Непредвиденная ошибка.", file=sys.stderr)
        traceback.print_exc()
        if log_path:
            print(f"Отчёт записан в лог: {log_path}")
        code = 1
    finally:
        log_close()

    if interactive_exe:
        wait_enter()

    return code