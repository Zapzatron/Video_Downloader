"""
Video_Downloader
Copyright (C) 2026-Present Klochay Alexander

This file is part of Video_Downloader.
It is licensed under the GNU General Public License v3.0 or later.
See the LICENSE file for details.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

import video_downloader


os.environ["TEST_MODE"] = "1"

PROJECT_ROOT = os.path.dirname(os.path.realpath(video_downloader.__file__))

VK_VIDEO_WITH_SUBTITLES_URL = "https://vkvideo.ru/video-228463776_456239019" # test_video_audio_and_subtitles.mp4 - видео с аудио дорожками и субтитрами
VK_VIDEO_WITHOUT_SUBTITLES_URL = "https://vkvideo.ru/video-228463776_456239020" # test_video_audio.mp4 - видео без ручных субтитров, только аудио дорожки
VK_VIDEO_WITH_AUTO_SUBTITLES_URL = "https://vkvideo.ru/video-234262896_456287114" # "Сопрано. Сезон 1. Серия 1" видео с субтитром "Русский (автоматические)"; видео без ручных субтитров

VK_VIDEO_WITH_SUBTITLES_TITLE = "test_video_audio_and_subtitles.mp4"  # test_video_audio_and_subtitles.mp4 - видео с аудио дорожками и субтитрами

# Запускаем реальный main() в отдельном процессе, но не трогаем
# downloaded.txt, logs/ и merged_cookies.txt рабочего приложения.
# Личные cookies не подхватываются автоматически.
RUN_MAIN = """
import os
import sys
import video_downloader
import common

state = sys.argv.pop(1)

# Ищем исходные cookies до перенаправления каталогов.
cookie_files = video_downloader.discover_cookie_files()

video_downloader.ARCHIVE_FILE = os.path.join(state, "downloaded.txt")
common.LOG_DIR = os.path.join(state, "logs")
video_downloader.COOKIES_DIR = os.path.join(state, "cookies")
video_downloader.MERGED_COOKIES = os.path.join(video_downloader.COOKIES_DIR, "merged_cookies.txt")

# main() получит исходные файлы, но объединённые cookies запишет отдельно.
video_downloader.discover_cookie_files = lambda: cookie_files

try:
    code = video_downloader.main()
finally:
    common.log_close()

raise SystemExit(code)
"""


class DownloadCommandTests(unittest.TestCase):
    """Проверяет параметры скачивания без сети и запуска yt-dlp."""

    def build_command(self, **options):
        """Собирает команду с тестовыми путями к программам и файлам."""
        return video_downloader.build_ytdlp_cmd(
            "yt-dlp",
            "https://example.test/video",
            "downloads/%(title)s.%(ext)s",
            "144",
            "tools/ffmpeg",
            **options,
        )

    def test_default_audio_without_subtitles(self):
        """По умолчанию не включаются дополнительные озвучки и субтитры."""
        cmd = self.build_command()

        self.assertNotIn("--audio-multistreams", cmd)
        self.assertNotIn("--write-subs", cmd)
        self.assertNotIn("--write-auto-subs", cmd)
        self.assertNotIn("--embed-subs", cmd)

    def test_multiple_audio_tracks_and_embedded_subtitles(self):
        """Точные ID озвучек передаются вместе, субтитры встраиваются."""
        audio_ids = ["dash_streams-10010", "dash_streams-10022"]
        cmd = self.build_command(
            audio_ids=audio_ids, subs=["all"], subs_mode="embed"
        )

        selector = cmd[cmd.index("-f") + 1]
        self.assertIn("+" + "+".join(audio_ids), selector)
        self.assertIn("--audio-multistreams", cmd)
        self.assertEqual(cmd[cmd.index("--sub-langs") + 1], "all")
        self.assertIn("--write-subs", cmd)
        self.assertIn("--write-auto-subs", cmd)
        self.assertIn("--embed-subs", cmd)
        self.assertIn("no-keep-subs", cmd)

    def test_subtitles_as_separate_files(self):
        """Режим file скачивает субтитры, но не встраивает их."""
        cmd = self.build_command(subs=["all"], subs_mode="file")

        self.assertIn("--write-subs", cmd)
        self.assertIn("--write-auto-subs", cmd)
        self.assertEqual(cmd[cmd.index("--convert-subs") + 1], "srt")
        self.assertNotIn("--embed-subs", cmd)


@unittest.skipUnless(os.environ.get("VD_TEST_LIVE") == "1", "Реальное скачивание отключено; установите VD_TEST_LIVE=1")
# @unittest.skipUnless(os.environ.get("VD_VK_TEST_LIVE") == "1", "Реальное скачивание отключено; установите VD_VK_TEST_LIVE=1")
class VKDownloadTests(unittest.TestCase):
    """Качает первую серию VK и проверяет реальные потоки через ffprobe."""

    SUBTITLE_EXTS = {".srt", ".vtt", ".ass", ".ssa", ".ttml", ".srv3"}

    @classmethod
    def setUpClass(cls):
        """Проверяет зависимости и подготавливает ссылки сетевых тестов."""
        if not video_downloader.find_ytdlp():
            raise RuntimeError("Для сетевых тестов нужен yt-dlp.")

        cls.ffmpeg = video_downloader.find_ffmpeg()
        cls.ffprobe = video_downloader.find_ffprobe(cls.ffmpeg)
        if not cls.ffprobe:
            raise RuntimeError("Для сетевых тестов нужны ffmpeg и ffprobe рядом.")

        cls.cookies = None

    def setUp(self):
        """Создаёт отдельные каталоги состояния и скачивания для каждого теста."""
        # C:\Users\<...>\AppData\Local\Temp\video-downloader-test-<...>
        tmp = tempfile.TemporaryDirectory(prefix="video-downloader-test-")
        self.addCleanup(tmp.cleanup)

        self.root_dir = tmp.name
        self.state_dir = os.path.join(self.root_dir, "state")
        self.download_dir = os.path.join(self.root_dir, "downloads")

    def test_standalone_vk_video_has_real_title(self):
        """Для одиночной ссылки VK показывается название, а не запасной текст."""
        url = VK_VIDEO_WITH_SUBTITLES_URL
        expected_title = VK_VIDEO_WITH_SUBTITLES_TITLE

        cmd = [
            sys.executable, "-c", RUN_MAIN, self.state_dir,
            url, "--list-only",
        ]
        if self.cookies:
            cmd += ["--cookies", self.cookies]

        result = subprocess.run(
            cmd,
            cwd=PROJECT_ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            timeout=180,
        )
        output = result.stdout + "\n" + result.stderr

        self.assertEqual(result.returncode, 0, output)
        self.assertIn(
            f"    1. {expected_title}",
            output,
            f"Не найден ожидаемый заголовок {expected_title!r}.\n{output}",
        )
        self.assertNotIn("VK Видео — смотреть онлайн бесплатно", output)
        self.assertNotIn("видео -228463776_456239019", output)

    def download_video(self, url, *options, expected_filename=None):
        """Скачивает видео и возвращает потоки MP4, файлы субтитров и вывод."""
        dest = self.download_dir

        cmd = [
            sys.executable, "-c", RUN_MAIN, self.state_dir,
            url, "--yes", "--items", "1", "--quality", "144",
            "--dest", dest, *options,
        ]

        if self.cookies is not None:
            cmd += ["--cookies", self.cookies]

        result = subprocess.run(
            cmd,
            cwd=PROJECT_ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            timeout=600,
        )
        diagnostic = (result.stdout + "\n" + result.stderr)[-5000:]
        self.assertEqual(result.returncode, 0, diagnostic)

        # Код выхода сам по себе недостаточен: yt-dlp вызывается с -i.
        self.assertTrue(os.path.isdir(dest), f"Папка не создана: {dest}\n{diagnostic}")

        with os.scandir(dest) as entries:
            videos = sorted(
                entry.path for entry in entries
                if entry.is_file() and entry.name.lower().endswith(".mp4")
            )
        self.assertEqual(
            len(videos), 1,
            f"Ожидался один MP4, найдено: {videos}\n{diagnostic}",
        )

        video = videos[0]

        if expected_filename is not None:
            self.assertEqual(
                os.path.basename(video),
                expected_filename,
                diagnostic,
            )

        probe = subprocess.run(
            [
                self.ffprobe, "-v", "error", "-show_entries",
                "stream=codec_type", "-of", "json", video,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)
        streams = [
            stream["codec_type"]
            for stream in json.loads(probe.stdout)["streams"]
        ]
        self.assertIn("video", streams, f"В файле нет видеопотока: {video}")

        video_stem = os.path.splitext(os.path.basename(video))[0]

        with os.scandir(dest) as entries:
            subtitle_files = sorted(
                entry.path for entry in entries
                if entry.is_file()
                and entry.name.startswith(video_stem + ".")
                and os.path.splitext(entry.name)[1].lower() in self.SUBTITLE_EXTS
            )
        return streams, subtitle_files, diagnostic

    def test_default_audio_without_subtitles(self):
        """Если субтитры отключены, ролик с субтитрами скачивается без них."""
        streams, subtitle_files, diagnostic = self.download_video(
            VK_VIDEO_WITH_SUBTITLES_URL, "--subs", "none",
        )

        self.assertEqual(streams.count("audio"), 1, diagnostic)
        self.assertEqual(streams.count("subtitle"), 0, diagnostic)
        self.assertEqual(subtitle_files, [], diagnostic)

    def test_all_audio_and_embedded_subtitles(self):
        """Обе озвучки и оба языка субтитров встраиваются в MP4."""
        streams, subtitle_files, diagnostic = self.download_video(
            VK_VIDEO_WITH_SUBTITLES_URL,
            "--audio-lang", "all", "--subs", "all", "--subs-mode", "embed",
        )

        self.assertEqual(streams.count("audio"), 2, diagnostic)
        self.assertEqual(streams.count("subtitle"), 2, diagnostic)
        self.assertEqual(subtitle_files, [], diagnostic)

    def test_subtitles_as_separate_files(self):
        """В режиме file английские и русские субтитры лежат рядом с MP4."""
        streams, subtitle_files, diagnostic = self.download_video(
            VK_VIDEO_WITH_SUBTITLES_URL,
            "--subs", "all", "--subs-mode", "file",
        )

        self.assertEqual(streams.count("audio"), 1, diagnostic)
        self.assertEqual(streams.count("subtitle"), 0, diagnostic)
        self.assertEqual(len(subtitle_files), 2, diagnostic)

        # Для имени clip.mp4.ru.srt извлекаем ru, а не mp4.
        languages = {
            os.path.splitext(os.path.basename(path))[0].rsplit(".", 1)[-1]
            for path in subtitle_files
        }
        self.assertEqual(languages, {"en", "ru"}, diagnostic)

        for path in subtitle_files:
            with self.subTest(file=os.path.basename(path)):
                self.assertGreater(os.path.getsize(path), 0, diagnostic)

    def test_automatic_vk_subtitles_saved_as_file(self):
        """Автосубтитры ru сохраняются отдельно, несмотря на ru.Ru AUTO."""
        streams, subtitle_files, diagnostic = self.download_video(
            VK_VIDEO_WITH_AUTO_SUBTITLES_URL,
            "--subs", "ru", "--subs-mode", "file",
        )

        self.assertEqual(streams.count("audio"), 1, diagnostic)
        self.assertEqual(streams.count("subtitle"), 0, diagnostic)
        has_subtitle_file = any(
            os.path.basename(path).lower().endswith((".ru.srt", ".ru.vtt"))
            and os.path.getsize(path) > 0
            for path in subtitle_files
        )
        self.assertTrue(
            has_subtitle_file,
            f"Русские автосубтитры не сохранились рядом с MP4.\n{diagnostic}",
        )

    def test_video_without_available_subtitles(self):
        """Запрос всех субтитров не мешает скачать ролик, у которого их нет."""
        streams, subtitle_files, diagnostic = self.download_video(
            VK_VIDEO_WITHOUT_SUBTITLES_URL,
            "--audio-lang", "all", "--subs", "all", "--subs-mode", "file",
        )

        self.assertEqual(streams.count("audio"), 2, diagnostic)
        self.assertEqual(streams.count("subtitle"), 0, diagnostic)
        self.assertEqual(subtitle_files, [], diagnostic)

    def test_uploaded_filename_extension_is_not_duplicated(self):
        """Расширение из имени загруженного файла не дублируется."""
        self.download_video(
            VK_VIDEO_WITH_SUBTITLES_URL,
            "--subs", "none",
            expected_filename="test_video_audio_and_subtitles.mp4",
        )