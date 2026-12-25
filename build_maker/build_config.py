# build_config.example.py переименовать в build_config.py.
# Файл должен находиться в папке build_maker/.
#
# Все пути, задаваемые ниже, указываются относительно корня проекта,
# а не относительно папки build_maker.
#
# Например:
#   "src/main.py"       -> MyProject/src/main.py
#   "images"            -> MyProject/images
#   "installers/app.iss" -> MyProject/installers/app.iss
#   "build_maker/project.iss" -> MyProject/build_maker/project.iss
import os


# Корень проекта — директория MyProject/.
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Python окружения, в котором установлены зависимости приложения.
# Можно указать путь относительно корня проекта или абсолютный путь.
# Если строку убрать, сборщик ищет .venv\Scripts\python.exe.
PYTHON_EXECUTABLE = r".venv\Scripts\python.exe"

# === Обязательные настройки ===

# Название продукта в свойствах EXE и в установщике.
PRODUCT_NAME = "Video_Downloader"

# Главный файл проекта: .py или .pyw.
# Можно указать подпапку, например "src/main.py".
MAIN_PYTHON_FILE = "video_downloader.py"


# === Метаданные EXE ===

# Имя выходного файла, без пути. Если убрать строку — "<PRODUCT_NAME>.exe".
OUTPUT_FILENAME = "video_downloader.exe"

# Если убрать строку — пустая строка.
COPYRIGHT = "© 2026-Present Klochay Alexander"

# Описание в свойствах EXE. Если убрать строку — PRODUCT_NAME.
FILE_DESCRIPTION = "Консольная утилита для скачивания видео и плейлистов"


# === Nuitka ===

# "onefile"    — один EXE;
# "standalone" — папка с EXE и зависимостями (режим по умолчанию).
# Установщик можно собрать в обоих режимах.
MODE = "onefile"

# Плагины Nuitka. https://github.com/Nuitka/Nuitka/blob/develop/Standard-Plugins-Documentation.rst
PLUGINS_TO_ENABLE = [
]

# Папки с ресурсами. Указывать относительные пути.
DIRS_TO_INCLUDE = [
    # "third-party/licenses",
]

# Отдельные файлы с ресурсами. Указывать относительные пути. version.txt добавляется автоматически.
FILES_TO_INCLUDE = [
    # "settings.json",
    # "docs/help.pdf",
]

# Если нужно добавить .exe или .dll в дистрибутив nuitka, то нужно добавлять их в FILES_TO_INCLUDE, даже если они уже есть в папке из DIRS_TO_INCLUDE
# Антивирус проверяет .exe и .dll файлы и не даёт добавлять их в сборку. FILES_TO_INCLUDE говорит nuitka делать несколько попыток для этих файлов.
# for root, dirs, files in os.walk(os.path.join(PROJECT_ROOT, "third-party", "apps"), followlinks=False):
#     for file in files:
#         if file.endswith(".exe") or file.endswith(".dll"):
#             full_path = os.path.join(root, file)
#             relative_path = os.path.relpath(full_path, PROJECT_ROOT)
#             FILES_TO_INCLUDE.append(relative_path.replace(os.sep, "/"))
# print(FILES_TO_INCLUDE)

# Имена Python-пакетов для явного включения, например при динамическом импорте.
# Здесь указываются имена пакетов, а не пути к ним.
PACKAGES_TO_INCLUDE = [
    # "my_package",
]

# Дополнительные аргументы Nuitka. Каждый элемент — один аргумент.
# Если особых аргументов не нужно, оставить "Windows": [].
PLATFORM_ARGS = {
    "Windows": [
        # "--windows-icon-from-ico=images/free-icon-copy-document-15221832_www.flaticon.com.ico",
        "--windows-console-mode=force",  # force disable
    ],
    # "Darwin": [
    #     # MacOS
    #     # "--macos-app-icon=",
    #     "--macos-app-console-mode=disable", # force disable
    # ],
    # "Linux": [
    #     # "--linux-app-icon=",
    #     "--linux-app-console-mod=disable", # force disable
    # ]
}


# === Параметры, встраиваемые в приложение ===
# Если словарь не пуст, сборщик на время компиляции создаёт auto_build_config.py.
# Чтобы использовать значения, приложение должно импортировать их из этого модуля.
#
# Например, можно указать значение DEFAULT_LANGUAGE только для собранного приложения. При запуске вне сборки будут использоваться значения из ImportError
# try:
#     from auto_build_config import DEFAULT_LANGUAGE
# except ImportError:
#     DEFAULT_LANGUAGE = "en"
# Если параметры не нужны, оставь {}.
AUTO_BUILD_CONFIG = {
    # "IS_RELEASE_BUILD": True,
    # "DEFAULT_LANGUAGE": "ru",
    # "SUPPORTED_EXTENSIONS": [".txt", ".csv"],
}


# === Inno Setup ===

# None — использовать универсальный .iss из папки общего сборщика.
# Для своего установщика укажи путь к .iss относительно корня проекта:
# ISS_FILE = "installers/build_dist_installer.iss"
# ISS_FILE = "build_maker/project.iss"
ISS_FILE = None