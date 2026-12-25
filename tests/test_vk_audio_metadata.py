"""
Video_Downloader
Copyright (C) 2026-Present Klochay Alexander

This file is part of Video_Downloader.
It is licensed under the GNU General Public License v3.0 or later.
See the LICENSE file for details.
"""

import os
import unittest
from unittest.mock import patch
import ssl
from urllib.error import URLError

import video_downloader as vd

os.environ["TEST_MODE"] = "1"


MPD_URL = "https://cdn.example.test/audio.mpd?signature=fixture"
MPD = b"""\
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011">
  <Period>
    <AdaptationSet mimeType="audio/mp4">
      <Label>Ru AUTO</Label>
      <Representation id="10010" bandwidth="64000"/>
      <Representation id="10011" bandwidth="128000"/>
    </AdaptationSet>
    <AdaptationSet mimeType="audio/mp4">
      <Label>Ru Dubbed</Label>
      <Representation id="10020" bandwidth="128000"/>
    </AdaptationSet>
  </Period>
</MPD>
"""


def probe_info():
    formats = []
    for rid, lang, bitrate in (
        ("10010", "ru0", 64),
        ("10011", "ru0", 128),
        ("10020", "ru1", 128),
    ):
        formats.append({
            "format_id": f"dash_streams-{rid}",
            "vcodec": "none",
            "acodec": "mp4a.40.2",
            "ext": "m4a",
            "language": lang,
            "tbr": bitrate,
            "manifest_url": MPD_URL,
        })
    return vd.parse_probe_json({"formats": formats})


class VkAudioMetadataTests(unittest.TestCase):
    """Изолированные тесты метаданных VK-аудио без реальных сетевых запросов.

    Проверяют:
    - чтение названий дорожек из DASH AdaptationSet и выбор лучшего представления;
    - сохранение кодов дорожек при HTTP-ошибке манифеста;
    - отсутствие ошибочного сопоставления названий по чужому ID.

    Все ответы HTTP заменены фикстурами. Эти тесты не подтверждают доступность
    VK, CDN, системных сертификатов Windows или реального видеоскачивания.
    """

    def test_labels_and_best_representation_per_track(self):
        info = probe_info()
        with patch.object(vd, "http_fetch", return_value=(200, MPD, MPD_URL)):
            self.assertTrue(vd._refine_vk_tracks(info))

        self.assertEqual(
            [(t["name"], t["fmt"]) for t in info["audio_tracks_all"]],
            [
                ("Ru AUTO", "dash_streams-10011"),
                ("Ru Dubbed", "dash_streams-10020"),
            ],
        )

    def test_manifest_403_preserves_tracks_and_logs_no_signed_url(self):
        """При 403 не использует даже валидный MPD и не пишет подпись в лог."""
        info = probe_info()
        with patch.object(vd, "http_fetch", return_value=(403, MPD, MPD_URL)), \
             patch.object(vd, "log_line") as log:
            self.assertFalse(vd._refine_vk_tracks(info))
            vd._attach_track_names(info)

        self.assertEqual(
            [(t["code"], t["name"]) for t in info["audio_tracks_all"]],
            [("ru0", None), ("ru1", None)],
        )
        messages = "\n".join(call.args[0] for call in log.call_args_list)
        self.assertIn("http_status=403", messages)
        self.assertNotIn("Invalid XML", messages)
        self.assertNotIn("signature=", messages)

    def test_manifest_tls_failure_preserves_tracks_and_redacts_url(self):
        """При сбое TLS оставляет дорожки доступными по кодам и скрывает URL."""
        info = probe_info()
        reason = ssl.SSLCertVerificationError(1, f"fixture: {MPD_URL}")
        reason.verify_code = 20

        def fail_fetch(*args, **kwargs):
            # Та же форма обёртки, которую обрабатывает _mpd_audio_sets().
            raise vd.HttpError("fixture transport failure") from URLError(reason)

        with patch.object(vd, "http_fetch", side_effect=fail_fetch), \
             patch.object(vd, "log_line") as log:
            self.assertFalse(vd._refine_vk_tracks(info))
            vd._attach_track_names(info)

        self.assertEqual(
            [(t["code"], t["name"]) for t in info["audio_tracks_all"]],
            [("ru0", None), ("ru1", None)],
        )
        messages = "\n".join(call.args[0] for call in log.call_args_list)
        self.assertIn("TLS certificate verification failed", messages)
        self.assertIn("host=cdn.example.test", messages)
        self.assertIn("verify_code=20", messages)
        self.assertNotIn("signature=", messages)

    def test_manifest_invalid_xml_is_reported_separately(self):
        """Отличает повреждённое тело HTTP 200 от HTTP-ошибки и сбоя TLS."""
        with patch.object(vd, "http_fetch", return_value=(200, b"<MPD", MPD_URL)), \
             patch.object(vd, "log_line") as log:
            self.assertEqual(vd._mpd_audio_sets(MPD_URL), [])

        messages = "\n".join(call.args[0] for call in log.call_args_list)
        self.assertIn("Invalid XML", messages)
        self.assertNotIn("signature=", messages)

    def test_manifest_fetch_uses_selected_tls_context(self):
        """Передаёт выбранный TLS-контекст именно в запрос манифеста."""
        context = object()

        with patch.object(vd, "_mpd_tls_context", return_value=context), \
             patch.object(
                 vd, "http_fetch", return_value=(200, MPD, MPD_URL)
             ) as fetch:
            self.assertTrue(vd._mpd_audio_sets(MPD_URL))

        fetch.assert_called_once()
        self.assertIs(fetch.call_args.kwargs["tls_context"], context)

    def test_nonmatching_representation_ids_do_not_assign_names(self):
        info = probe_info()
        unrelated = MPD.replace(b' id="100', b' id="900')
        with patch.object(
            vd, "http_fetch", return_value=(200, unrelated, MPD_URL)
        ):
            self.assertFalse(vd._refine_vk_tracks(info))
            vd._attach_track_names(info)

        self.assertEqual(
            [(t["code"], t["name"]) for t in info["audio_tracks_all"]],
            [("ru0", None), ("ru1", None)],
        )


if __name__ == "__main__":
    unittest.main()