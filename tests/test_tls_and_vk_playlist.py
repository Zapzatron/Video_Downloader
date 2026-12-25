"""
Video_Downloader
Copyright (C) 2026-Present Klochay Alexander

This file is part of Video_Downloader.
It is licensed under the GNU General Public License v3.0 or later.
See the LICENSE file for details.
"""

import os
import json
import ssl
import unittest
from unittest.mock import patch

import video_downloader as vd

os.environ["TEST_MODE"] = "1"


class StrictTlsTests(unittest.TestCase):
    """Регрессионные тесты TLS и списка сезонов; сеть не используется."""

    def test_default_tls_context_verifies_certificate_and_hostname(self):
        """Стандартный контекст не отключает цепочку сертификатов и имя хоста."""

        ctx = vd._ssl_context()

        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)


class VksPlaylistTests(unittest.TestCase):
    def test_filter_by_season_keeps_matching_entries_in_original_order(self):
        """Оставляет серии нужного сезона и не переставляет записи."""

        videos = [
            (-100, 101, "Сериал. Сезон 1. Серия 1"),
            (-100, 201, "Сериал. Сезон 2. Серия 1"),
            (-100, 102, "Сериал. Сезон 1. Серия 2"),
        ]

        result = vd.filter_by_season(videos, 1)

        self.assertEqual(
            result,
            [
                (-100, 101, "Сериал. Сезон 1. Серия 1"),
                (-100, 102, "Сериал. Сезон 1. Серия 2"),
            ],
        )

    def test_api_missing_title_preserves_ids_and_logs_summary(self):
        """Сохраняет видео без title и пишет сводку без токена и названий."""
        rows = [
            {"owner_id": -100, "id": 101, "title": "Название из фикстуры"},
            {"owner_id": -100, "id": 102},
        ]
        body = json.dumps({"response": {"items": rows}}).encode("utf-8")

        with patch.object(vd, "_hop_request", return_value=(200, {}, body)), \
                patch.object(vd, "log_line") as log:
            videos = vd.vk_api_video_get("-100", "5", "fixture-token")

        self.assertEqual(videos, [
            ("-100", "101", "Название из фикстуры"),
            ("-100", "102", None),
        ])
        messages = "\n".join(call.args[0] for call in log.call_args_list)
        self.assertIn("usable_titles=1", messages)
        self.assertNotIn("fixture-token", messages)
        self.assertNotIn("Название из фикстуры", messages)


if __name__ == "__main__":
    unittest.main()