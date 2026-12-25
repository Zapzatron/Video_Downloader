"""
Video_Downloader
Copyright (C) 2026-Present Klochay Alexander

This file is part of Video_Downloader.
It is licensed under the GNU General Public License v3.0 or later.
See the LICENSE file for details.
"""

import argparse
import glob
import io
import json
import os
import re
import shlex
import shutil
import ssl
import subprocess
import sys
import time
from urllib import parse as urlparse
from urllib import request as urlrequest
from urllib.error import HTTPError, URLError

from common import (
    APP_VERSION,
    THIRD_PARTY_APPS_DIR,
    IS_COMPILED,
    PROJECT_ROOT,
    log_line,
    ask,
    run_with_crash_guard,
)
from install_third_party import ensure_dependencies

from update_check import find_update
import threading
import queue


UPDATE_REPO = "Zapzatron/Video_Downloader"
UPDATE_URL = f"https://github.com/{UPDATE_REPO}/releases/latest"
UPDATE_SETTINGS_PATH = os.path.join(PROJECT_ROOT, "update_settings.json")


def load_update_check_enabled() -> bool:
    """По умолчанию проверять обновления при запуске."""
    try:
        with open(UPDATE_SETTINGS_PATH, "r", encoding="utf-8") as file:
            settings = json.load(file)
    except (OSError, ValueError):
        return True

    if not isinstance(settings, dict):
        return True

    return settings.get("check_on_startup", True) is not False


def save_update_check_enabled(enabled: bool) -> None:
    """Сохраняет выбор пользователя заменой файла."""
    parent = os.path.dirname(UPDATE_SETTINGS_PATH)
    if parent:
        os.makedirs(parent, exist_ok=True)

    temporary = UPDATE_SETTINGS_PATH + ".tmp"

    try:
        with open(temporary, "w", encoding="utf-8", newline="\n") as file:
            json.dump({"check_on_startup": bool(enabled)}, file, ensure_ascii=False, indent=2)
            file.write("\n")

        os.replace(temporary, UPDATE_SETTINGS_PATH)
    except OSError:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise


def check_app_update():
    """Возвращает (новый тег или None, ошибка или None)."""
    try:
        tag = find_update(UPDATE_REPO, APP_VERSION)

        return tag, None
    except (OSError, ValueError) as exc:
        return None, str(exc)


def start_app_update_check():
    result = queue.Queue(maxsize=1)

    def worker():
        try:
            result.put(check_app_update())
        except Exception as exc:
            result.put((None, str(exc)))

    threading.Thread(target=worker, daemon=True).start()
    return result


def show_app_update_result(result):
    """Печатает уведомление, если результат уже готов."""
    if result is None:
        return

    try:
        tag, error = result.get_nowait()
    except queue.Empty:
        return

    if tag:
        print(f"\n[i] Доступна новая версия Video_Downloader {tag}: {UPDATE_URL}")
    elif error:
        # Ошибка сети не должна прерывать скачивание.
        log_line(f"[update] Не удалось проверить обновления: {error}")


# User-Agent можно переопределить: положите файл user_agent.txt рядом со
# скриптом и вставьте туда одну строку — ваш User-Agent (посмотреть можно
# на 101ip.ru/user-agent). ВК сверяет User-Agent сессии с запросом и может не принять
# cookies, «выданные» другому браузеру.
_USER_AGENT_NOTE = None


def _load_user_agent():
    global _USER_AGENT_NOTE
    try:
        with open(USER_AGENT_FILE, "r", encoding="utf-8-sig", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if s and not s.startswith("#"):
                    _USER_AGENT_NOTE = s
                    return s
    except OSError:
        pass
    return None


DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 6.1; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/144.0.7559.256 Supermium/144 "
    "Safari/537.36"
)
UA = DEFAULT_UA
USER_AGENT_FILE = os.path.join(PROJECT_ROOT, "user_agent.txt")

PAGE_HOSTS = ["vkvideo.ru", "vk.com"]           # где пробовать разбор страницы

# --- VK Видео API (новый путь, каким берёт список сам сайт vkvideo.ru) ---
#
# Старый AJAX al_video.php?act=load_videos_silent ВК отключил: он отвечает
# «[]» всем, даже залогиненным, и из нового фронтенда этот вызов исчез.
# Вместо него сайт ходит в api.vk.ru с токеном сессии:
#   1) POST https://vkvideo.ru/al_video.php?act=web_token  (с cookies)
#      -> [{"access_token": ..., "user_id": ...}]  (или {"token": ...});
#   2) GET https://api.vk.ru/method/video.get?owner_id=..&album_id=..
#      &v=5.289&access_token=...
# Без cookies доступен анонимный токен oauth.vk.ru/get_anonym_token
# (видит только публичные плейлисты). Секрет ниже — публичный секрет
# веб-приложения ВК, зашитый в JavaScript их же сайта.
VK_API_VERSION = "5.289"
VK_HOSTS = ("https://vkvideo.ru", "https://vk.ru")  # где пробовать web_token
VK_WEB_APPS = (52428166, 6287487, 52461373)  # vkvideo / web / mvk
API_BASE = "https://api.vk.ru"
OAUTH_BASE = "https://oauth.vk.ru"
VK_ANON_CLIENT_ID = 6287487
VK_ANON_CLIENT_SECRET = "QbYic1K3lEV5kTGiqlq2"
VK_ANON_SCOPES = ("audio_anonymous,video_anonymous,"
                  "photos_anonymous,profile_anonymous")

# Дополнительные доверенные корни для HTTPS-запросов.
# Наблюдавшиеся цепочки в диагностике (они могут меняться в зависимости
# от CDN, региона, VPN и времени):
#   vkvideo.ru, api.vk.ru, oauth.vk.ru -> HARICA TLS RSA Root CA 2021
#   vk.ru                              -> TrustAsia TLS RSA Root CA
#   vk.com                             -> SSL.com TLS RSA Root CA 2022
#   api.vk.com                         -> RapidSSL TLS RSA CA G1; корень — DigiCert G2
# TrustAsia в PEM ниже не добавлен: в проверке пользователя Python уже
# доверял этой цепочке через системное хранилище Windows.
# Ниже оставлены только дополнительные CA, которые нужны для известных
# цепочек. Хостнейм и срок действия сертификата проверяются стандартным
# SSL-контекстом; неизвестные/самоподписанные сертификаты не принимаются.
_EXTRA_ROOTS_PEM = """\
-----BEGIN CERTIFICATE-----
MIIFpDCCA4ygAwIBAgIQOcqTHO9D88aOk8f0ZIk4fjANBgkqhkiG9w0BAQsFADBs
MQswCQYDVQQGEwJHUjE3MDUGA1UECgwuSGVsbGVuaWMgQWNhZGVtaWMgYW5kIFJl
c2VhcmNoIEluc3RpdHV0aW9ucyBDQTEkMCIGA1UEAwwbSEFSSUNBIFRMUyBSU0Eg
Um9vdCBDQSAyMDIxMB4XDTIxMDIxOTEwNTUzOFoXDTQ1MDIxMzEwNTUzN1owbDEL
MAkGA1UEBhMCR1IxNzA1BgNVBAoMLkhlbGxlbmljIEFjYWRlbWljIGFuZCBSZXNl
YXJjaCBJbnN0aXR1dGlvbnMgQ0ExJDAiBgNVBAMMG0hBUklDQSBUTFMgUlNBIFJv
b3QgQ0EgMjAyMTCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBAIvC569l
mwVnlskNJLnQDmT8zuIkGCyEf3dRywQRNrhe7Wlxp57kJQmXZ8FHws+RFjZiPTgE
4VGC/6zStGndLuwRo0Xua2s7TL+MjaQenRG56Tj5eg4MmOIjHdFOY9TnuEFE+2uv
a9of08WRiFukiZLRgeaMOVig1mlDqa2YUlhu2wr7a89o+uOkXjpFc5gH6l8Cct4M
pbOfrqkdtx2z/IpZ525yZa31MJQjB/OCFks1mJxTuy/K5FrZx40d/JiZ+yykgmvw
Kh+OC19xXFyuQnspiYHLA6OZyoieC0AJQTPb5lh6/a6ZcMBaD9YThnEvdmn8kN3b
LW7R8pv1GmuebxWMevBLKKAiOIAkbDakO/IwkfN4E8/BPzWr8R0RI7VDIp4BkrcY
AuUR0YLbFQDMYTfBKnya4dC6s1BG7oKsnTH4+yPiAwBIcKMJJnkVU2DzOFytOOqB
AGMUuTNe3QvboEUHGjMJ+E20pwKmafTCWQWIZYVWrkvL4N48fS0ayOn7H6NhStYq
E613TBoYm5EPWNgGVMWX+Ko/IIqmhaZ39qb8HOLubpQzKoNQhArlT4b4UEV4AIHr
W2jjJo3Me1xR9BQsQL4aYB16cmEdH2MtiKrOokWQCPxrvrNQKlr9qEgYRtaQQJKQ
CoReaDH46+0N0x3GfZkYVVYnZS6NRcUk7M7jAgMBAAGjQjBAMA8GA1UdEwEB/wQF
MAMBAf8wHQYDVR0OBBYEFApII6ZgpJIKM+qTW8VX6iVNvRLuMA4GA1UdDwEB/wQE
AwIBhjANBgkqhkiG9w0BAQsFAAOCAgEAPpBIqm5iFSVmewzVjIuJndftTgfvnNAU
X15QvWiWkKQUEapobQk1OUAJ2vQJLDSle1mESSmXdMgHHkdt8s4cUCbjnj1AUz/3
f5Z2EMVGpdAgS1D0NTsY9FVqQRtHBmg8uwkIYtlfVUKqrFOFrJVWNlar5AWMxaja
H6NpvVMPxP/cyuN+8kyIhkdGGvMA9YCRotxDQpSbIPDRzbLrLFPCU3hKTwSUQZqP
JzLB5UkZv/HywouoCjkxKLR9YjYsTewfM7Z+d21+UPCfDtcRj88YxeMn/ibvBZ3P
zzfF0HvaO7AWhAw6k9a+F9sPPg4ZeAnHqQJyIkv3N3a6dcSFA1pj1bF1BcK5vZSt
jBWZp5N99sXzqnTPBIWUmAD04vnKJGW/4GKvyMX6ssmeVkjaef2WdhW+o45WxLM0
/L5H9MG0qPzVMIho7suuyWPEdr6sOBjhXlzPrjoiUevRi7PzKzMHVIf6tLITe7pT
BGIBnfHAT+7hOtSLIBD6Alfm78ELt5BGnBkpjNxvoEppaZS3JGWg/6w/zgH7IS79
aPib8qXPMThcFarmlwDB31qlpzmq6YR/PFGoOtmUW4y/Twhx5duoXNTSpv4Ao8YW
xw/ogM4cKGR0GQjTQuPOAF1/sdwTsOEFy9EgqoZ0njnnkf3/W9b3raYvAwtt41dU
63ZTGI0RmLo=
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIIFiTCCA3GgAwIBAgIQb77arXO9CEDii02+1PdbkTANBgkqhkiG9w0BAQsFADBO
MQswCQYDVQQGEwJVUzEYMBYGA1UECgwPU1NMIENvcnBvcmF0aW9uMSUwIwYDVQQD
DBxTU0wuY29tIFRMUyBSU0EgUm9vdCBDQSAyMDIyMB4XDTIyMDgyNTE2MzQyMloX
DTQ2MDgxOTE2MzQyMVowTjELMAkGA1UEBhMCVVMxGDAWBgNVBAoMD1NTTCBDb3Jw
b3JhdGlvbjElMCMGA1UEAwwcU1NMLmNvbSBUTFMgUlNBIFJvb3QgQ0EgMjAyMjCC
AiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBANCkCXJPQIgSYT41I57u9nTP
L3tYPc48DRAokC+X94xI2KDYJbFMsBFMF3NQ0CJKY7uB0ylu1bUJPiYYf7ISf5OY
t6/wNr/y7hienDtSxUcZXXTzZGbVXcdotL8bHAajvI9AI7YexoS9UcQbOcGV0ins
S657Lb85/bRi3pZ7QcacoOAGcvvwB5cJOYF0r/c0WRFXCsJbwST0MXMwgsadugL3
PnxEX4MN8/HdIGkWCVDi1FW24IBydm5MR7d1VVm0U3TZlMZBrViKMWYPHqIbKUBO
L9975hYsLfy/7PO0+r4Y9ptJ1O4Fbtk085zx7AGL0SDGD6C1vBdOSHtRwvzpXGk3
R2azaPgVKPC506QVzFpPulJwoxJF3ca6TvvC0PeoUidtbnm1jPx7jMEWTO6Af77w
dr5BUxIzrlo4QqvXDz5BjXYHMtWrifZOZ9mxQnUjbvPNQrL8VfVThxc7wDNY8VLS
+YCk8OjwO4s4zKTGkH8PnP2L0aPP2oOnaclQNtVcBdIKQXTbYxE3waWglksejBYS
d66UNHsef8JmAOSqg+qKkK3ONkRN0VHpvB/zagX9wHQfJRlAUW7qglFA35u5CCoG
AtUjHBPW6dvbxrB6y3snm/vg1UYk7RBLY0ulBY+6uB0rpvqR4pJSvezrZ5dtmi2f
gTIFZzL7SAg/2SW4BCUvAgMBAAGjYzBhMA8GA1UdEwEB/wQFMAMBAf8wHwYDVR0j
BBgwFoAU+y437uOEeicuzRk1sTN8/9REQrkwHQYDVR0OBBYEFPsuN+7jhHonLs0Z
NbEzfP/UREK5MA4GA1UdDwEB/wQEAwIBhjANBgkqhkiG9w0BAQsFAAOCAgEAjYlt
hEUY8U+zoO9opMAdrDC8Z2awms22qyIZZtM7QbUQnRC6cm4pJCAcAZli05bg4vsM
QtfhWsSWTVTNj8pDU/0quOr4ZcoBwq1gaAafORpR2eCNJvkLTqVTJXojpBzOCBvf
R4iyrT7gJ4eLSYwfqUdYe5byiB0YrrPRpgqU+tvT5TgKa3kSM/tKWTcWQA673vWJ
DPFs0/dRa1419dvAJuoSc06pkZCmF8NsLzjUo3KUQyxi4U5cMj29TH0ZR6LDSeeW
P4+a0zvkEdiLA9z2tmBVGKaBUfPhqBVq6+AL8BQx1rmMRTqoENjwuSfr98t67wVy
lrXEj5ZzxOhWc5y8aVFjvO9nHEMaX3cZHxj4HCUp+UmZKbaSPaKDN7EgkaibMOlq
bLQjk2UEqxHzDh1TJElTHaE/nUiSEeJ9DU/1172iWD54nR4fK/4huxoTtrEoZP2w
AgDHbICivRZQIA9ygV/MlP+7mea6kMvq+cYMwq7FGc4zoWtcu358NFcXrfA/rs3q
r5nsLFR+jM4uElZI7xc7P0peYNLcdDa8pUNjyw9bowJWCZ4kLOGGgYz+qxcs+sji
Mho6/4UIyYOf8kpIEFR3N+2ivEC+5BB09+Rbu7nzifmPQdjH5FCQNYA+HLhNkNPU
98OwoX6EyneSMSy4kLGCenROmxMmtNVQZlR4rmA=
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIIF6zCCA9OgAwIBAgIIVrYpzTS8ePYwDQYJKoZIhvcNAQELBQAwgYIxCzAJBgNV
BAYTAlVTMQ4wDAYDVQQIDAVUZXhhczEQMA4GA1UEBwwHSG91c3RvbjEYMBYGA1UE
CgwPU1NMIENvcnBvcmF0aW9uMTcwNQYDVQQDDC5TU0wuY29tIEVWIFJvb3QgQ2Vy
dGlmaWNhdGlvbiBBdXRob3JpdHkgUlNBIFIyMB4XDTE3MDUzMTE4MTQzN1oXDTQy
MDUzMDE4MTQzN1owgYIxCzAJBgNVBAYTAlVTMQ4wDAYDVQQIDAVUZXhhczEQMA4G
A1UEBwwHSG91c3RvbjEYMBYGA1UECgwPU1NMIENvcnBvcmF0aW9uMTcwNQYDVQQD
DC5TU0wuY29tIEVWIFJvb3QgQ2VydGlmaWNhdGlvbiBBdXRob3JpdHkgUlNBIFIy
MIICIjANBgkqhkiG9w0BAQEFAAOCAg8AMIICCgKCAgEAjzZlQOHWTcDXtOlG2mvq
M0fNTPl9fb69LT3w23jhhqXZuglXaO1XPqDQCEGD5yhBJB/jchXQARr7XnAjssuf
OePPxU7Gkm0mxnu7s9onnQqG6YE3Bf7wcXHswxzpY6IXFJ3vG2fThVUCAtZJycxa
4bH3bzKfydQ7iEGonL3Lq9ttewkfokxykNorCPzPPFTOZw+oz12WGQvE43LrrdF9
HSfvkusQv1vrO6/PgN3B0pYEW3p+pKk8OHakYo6gOV7qd89dAFmPZiw+B6KjBSYR
aZfqhbcPlgtLyEDhULouisv3D5oi53+aNxPN8k0TayHRwMwi8qFG9kRpnMphNQcA
b9ZhCBHqurj26bNg5U257J8UZslXWNvNh2n4ioYSA0e/ZhN2rHd9NCSFg83XqpyQ
Gp8hLH94t2S42Oim9HizVcuE0jLEeK6jj2HdzghTreyI/BXkmg3mnxp3zkyPuBQV
PWKchjgGAGYS5Fl2WlPAApiiECtoRHuOec4zSnaqW4EWG7WK2NAAe15itAnWhmMO
pgWVSbooi4iTsjQc2KRVbrcc0N6ZVTsj9CLg+SlmJuwgUHfbSguPvuUCYHBBXtSu
UDkiFCbLsjtzdFVHB3mBOagwE0TlBIqulhMlQg+5U8Sb/M3kHN48+qvWBkofZ6aY
MBzdLNvcGJVXZsb/XItW9XcCAwEAAaNjMGEwDwYDVR0TAQH/BAUwAwEB/zAfBgNV
HSMEGDAWgBT5YLvU49U09rj1BoAlp3PbRmmonjAdBgNVHQ4EFgQU+WC71OPVNPa4
9QaAJadz20ZpqJ4wDgYDVR0PAQH/BAQDAgGGMA0GCSqGSIb3DQEBCwUAA4ICAQBW
s47LCp1Jjr+kxJG7ZhcFUZh1++VQLHqe8RT6q9OKPv+RKY9ji9i0qVQBDb6Thi/5
Sm3HXvVX+cpVHBK+Rw82xd9qt9t1wkclf7nxY/hoLVUE0fKNsKTPvDxeH3jnpaAg
cLAExbf3cqfeIg29MyVGjGSSJuM+LmOW2puMPfgYCdcDzH2GguDKBAdRUNf/ktUM
79qGn5nX67evaOI5JpS6aLe/g9Pqemc9YmeuJeVy6OLk7K4S9ksrPJ/psEDzOFSz
/bdoyNrGj1E8svuR3Bznm53htw1yj+KkxKl4+esUrMZDBcJlOSgYAsOCsp0FvmXt
ll9ldDz7CTUue5wT/RsPXcdtgTpWD8w74a8CLyKsRspGPKAcTNZEtF4uXBVmCeEm
Kf7GUmG6sXP/wwyc5WxqlD8UykAWlYTzWamsX0xhk23RO8yilQwipmdnRC652dKK
QbNmC1r7fSOl8hqw/96bg5Qu0T/fkreRrwU7ZcegbLHNYhLDkBvjJc40vG93drEQ
w/cFGsDWr3RiSBd3kmmQYRzelYB0VI8YHMPzA9C/pEN1hlMYegouCRw2n5H9gooi
S9EOUCXdywMMF8mDAAhONU2Ki+3wApRmLER/y5UnlhetCTCstnEXbosX9hwJ1C07
mKVx01QT2WDz9UtmT/rx7iASjbSsV7FFY6GsdqnC+w==
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIIDjjCCAnagAwIBAgIQAzrx5qcRqaC7KGSxHQn65TANBgkqhkiG9w0BAQsFADBh
MQswCQYDVQQGEwJVUzEVMBMGA1UEChMMRGlnaUNlcnQgSW5jMRkwFwYDVQQLExB3
d3cuZGlnaWNlcnQuY29tMSAwHgYDVQQDExdEaWdpQ2VydCBHbG9iYWwgUm9vdCBH
MjAeFw0xMzA4MDExMjAwMDBaFw0zODAxMTUxMjAwMDBaMGExCzAJBgNVBAYTAlVT
MRUwEwYDVQQKEwxEaWdpQ2VydCBJbmMxGTAXBgNVBAsTEHd3dy5kaWdpY2VydC5j
b20xIDAeBgNVBAMTF0RpZ2lDZXJ0IEdsb2JhbCBSb290IEcyMIIBIjANBgkqhkiG
9w0BAQEFAAOCAQ8AMIIBCgKCAQEAuzfNNNx7a8myaJCtSnX/RrohCgiN9RlUyfuI
2/Ou8jqJkTx65qsGGmvPrC3oXgkkRLpimn7Wo6h+4FR1IAWsULecYxpsMNzaHxmx
1x7e/dfgy5SDN67sH0NO3Xss0r0upS/kqbitOtSZpLYl6ZtrAGCSYP9PIUkY92eQ
q2EGnI/yuum06ZIya7XzV+hdG82MHauVBJVJ8zUtluNJbd134/tJS7SsVQepj5Wz
tCO7TG1F8PapspUwtP1MVYwnSlcUfIKdzXOS0xZKBgyMUNGPHgm+F6HmIcr9g+UQ
vIOlCsRnKPZzFBQ9RnbDhxSJITRNrw9FDKZJobq7nMWxM4MphQIDAQABo0IwQDAP
BgNVHRMBAf8EBTADAQH/MA4GA1UdDwEB/wQEAwIBhjAdBgNVHQ4EFgQUTiJUIBiV
5uNu5g/6+rkS7QYXjzkwDQYJKoZIhvcNAQELBQADggEBAGBnKJRvDkhj6zHd6mcY
1Yl9PMWLSn/pvtsrF9+wX3N3KjITOYFnQoQj8kVnNeyIv/iPsGEMNKSuIEyExtv4
NeF22d+mQrvHRAiGfzZ0JFrabA0UWTW98kndth/Jsw1HKj2ZL7tcu7XUIOGZX1NG
Fdtom/DzMNU+MeKNhJ7jitralj41E6Vf8PlwUHBHQRFXGU7Aj64GxJUTFy8bJZ91
8rGOmaFvE7FBcf6IKshPECBV1/MUReXgRPTqh5Uykw7+U0b6LJ3/iyK5S9kJRaTe
pLiaWN0bfVKfjllDiIGknibVb63dDcY3fe0Dkhvld1927jyNxF1WW6LZZm6zNTfl
MrY=
-----END CERTIFICATE-----
"""

# имена cookies, которыми ВК выдаёт сессию доменам (vk.ru / vkvideo.ru /
# vk.com — у каждого своя; мастер-кука живёт на login.vk.ru)
AUTH_COOKIE_NAMES = ("remixsid", "remixnsid", "remixdsid", "httoken",
                     "p", "sui")

# ---------------------------------------------------------------- КУКИ -------
#
# Формат Netscape cookies.txt (7 полей через таб):
#   домен  вкл_поддомены  путь  secure  срок  имя  значение
# Строгий парсер Python (внутри yt-dlp) требует инвариант:
#   флаг "вкл_поддомены" == домен начинается с точки
#   (.vk.com + TRUE — ок;  vk.com + FALSE — ок;  vk.com + TRUE — ОШИБКА)
# Поэтому при слиянии мы согласуем флаг и точку, а срок ставим далёкий
# (сессионные куки с expires=0 иначе отбрасываются как просроченные).


class CookieRow:
    __slots__ = ("domain", "domain_wide", "path", "name", "value", "secure")

    def __init__(self, domain, domain_wide, path, name, value, secure):
        self.domain = domain          # как в исходном файле
        self.domain_wide = domain_wide  # флаг "вкл_поддомены" (TRUE)
        self.path = path
        self.name = name
        self.value = value
        self.secure = secure


def parse_netscape_file(path):
    """Разбирает cookies.txt (Netscape). Возвращает список CookieRow."""
    rows = []
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#Max-Size"):
                continue
            if line.startswith("#HttpOnly_"):
                line = line[len("#HttpOnly_"):]
            elif line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 7:
                if "\t" not in line:
                    # редкий экспорт с пробелами вместо табов
                    parts = line.split()
                if len(parts) < 7:
                    continue
            if len(parts) > 7:
                # значение случайно содержит табы — склеиваем хвост
                parts = parts[:6] + ["".join(parts[6:])]
            domain, flag, cpath, secure, _expiry, name, value = parts[:7]
            domain, name = domain.strip(), name.strip()
            if not domain or not name:
                continue
            flag = "TRUE" if flag.strip().upper() == "TRUE" else "FALSE"
            secure = "TRUE" if secure.strip().upper() == "TRUE" else "FALSE"
            rows.append(CookieRow(domain, flag == "TRUE", cpath or "/",
                                  name, value, secure == "TRUE"))
    return rows


VK_FAMILY_DOMAINS = ("vk.com", "vk.ru", "vkvideo.ru", "m.vk.com")


def _vk_family_domain(domain):
    d = (domain or "").lower().lstrip(".")
    return bool(d) and any(d == s or d.endswith("." + s)
                           for s in VK_FAMILY_DOMAINS)


def _cookie_matches_host(c, host):
    host = (host or "").lower()
    d = c.domain.lower().lstrip(".")
    if not d or not host:
        return False
    if c.domain_wide:
        return host == d or host.endswith("." + d)
    return host == d


class CookieJar:
    def __init__(self):
        # ключ (домен, путь, имя) -> CookieRow; первый добавленный побеждает
        self.cookies = {}

    def add_file(self, path):
        for c in parse_netscape_file(path):
            key = (c.domain.lower(), c.path, c.name)
            if key not in self.cookies:
                self.cookies[key] = c
        return self

    def __len__(self):
        return len(self.cookies)

    def merge_into(self, out_path):
        """Пишет объединённый файл в каноническом виде (для --cookies yt-dlp).

        Гарантирует инвариант точка<->флаг, далёкий срок жизни, LF-концы
        строк и завершающий перевод строки — файл всегда читается
        строгим парсером Python/yt-dlp. Родительскую папку (cookies/)
        создаёт при необходимости.
        """
        out_dir = os.path.dirname(out_path)
        if out_dir and not os.path.isdir(out_dir):
            os.makedirs(out_dir, exist_ok=True)
        with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Netscape HTTP Cookie File\n")
            for c in self.cookies.values():
                domain = c.domain
                if c.domain_wide and not domain.startswith("."):
                    domain = "." + domain
                elif not c.domain_wide and domain.startswith("."):
                    domain = domain.lstrip(".")
                fh.write("\t".join([
                    domain,
                    "TRUE" if c.domain_wide else "FALSE",
                    c.path,
                    "TRUE" if c.secure else "FALSE",
                    "2147483647",
                    c.name,
                    c.value,
                ]) + "\n")
        return out_path

    def header_for_host(self, host):
        """Cookie-заголовок для конкретного хоста (учёт домена куки)."""
        pairs = []
        host = (host or "").lower()
        for c in self.cookies.values():
            d = c.domain.lower().lstrip(".")
            if not d:
                continue
            if c.domain_wide:
                match = (host == d) or host.endswith("." + d)
            else:
                match = (host == d)
            if match and c.value:
                pairs.append(f"{c.name}={c.value}")
        return "; ".join(pairs)

    def is_empty_for(self, hosts):
        return not any(self.header_for_host(h) for h in hosts)

    def header_for_vk(self, host=None):
        """Все cookies VK-семейства одним заголовком.

        Cookies, чей домен совпадает с запрашиваемым хостом, идут первыми;
        остальные VK-домены (vk.com / vk.ru / vkvideo.ru) — следом: сервер
        узнаёт свою сессию, а чужие имена просто игнорирует. Так запрос к
        vk.com получает и сессию, выгруженную из vk.ru.
        """
        host = (host or "").lower()
        rows = [c for c in self.cookies.values()
                if c.value and _vk_family_domain(c.domain)]
        primary = [f"{c.name}={c.value}" for c in rows if _cookie_matches_host(c, host)]
        taken = {p.split("=", 1)[0] for p in primary}
        extra = []
        for c in rows:
            if c.name in taken or _cookie_matches_host(c, host):
                continue
            taken.add(c.name)
            extra.append(f"{c.name}={c.value}")
        return "; ".join(primary + extra)

    def absorb_set_cookie(self, host, set_cookie):
        """Поглощает Set-Cookie из ответа сервера (для автологина ВК).

        Понимает атрибуты Domain/Path/Secure/Max-Age/Expires: новая кука
        обновляет старую, Max-Age<=0 или пустое значение — удаляет.
        """
        parts = set_cookie.split(";")
        name, _sep, value = parts[0].partition("=")
        name = name.strip()
        if not name:
            return
        value = value.strip()
        domain = (host or "").lower().lstrip(".")
        domain_wide = False
        path = "/"
        max_age = None
        for attr in parts[1:]:
            k, _s, v = attr.strip().partition("=")
            k = k.lower()
            if k == "domain" and v.strip():
                d = v.strip().lower().lstrip(".")
                if d:
                    domain = d
                    domain_wide = True
            elif k == "path" and v.strip():
                path = v.strip()
            elif k == "max-age":
                try:
                    max_age = int(v.strip())
                except ValueError:
                    pass
            elif k == "expires" and "1970" in v:
                max_age = 0
        key = ("." + domain if domain_wide else domain, path or "/", name)
        if not value or (max_age is not None and max_age <= 0):
            self.cookies.pop(key, None)
            return
        self.cookies[key] = CookieRow(key[0], domain_wide, key[1],
                                      name, value, True)


def discover_cookie_files():
    """Ищет *_cookies*.txt в папке cookies/ и рядом со скриптом.

    Основное место — папка cookies/ рядом со скриптом (туда же пишется
    merged_cookies.txt); для совместимости просматриваются и сама папка
    скрипта, и текущая папка. Файлы с "vkvideo" в имени грузятся первыми
    (их содержимое приоритетнее).
    """
    found = []
    for base in (COOKIES_DIR, PROJECT_ROOT):
        for p in glob.glob(os.path.join(base, "*cookie*.txt")):
            if os.path.basename(p) == "merged_cookies.txt":
                continue
            if os.path.isfile(p) and p not in found:
                found.append(p)
    def prio(p):
        n = os.path.basename(p).lower()
        return (0 if "vkvideo" in n else 1, n)
    return sorted(found, key=prio)

# ---------------------------------------------------------------- HTTP -------

class HttpError(Exception):
    pass


# SSL: проверка TLS всегда обязательна. Если цепочку сертификатов нельзя
# проверить, запрос завершается с понятной ошибкой; автоматического перехода
# на CERT_NONE нет.


def _url_error_message(url, exc):
    """Понятное сообщение о сетевой ошибке, отдельно для ошибок проверки TLS."""
    reason = getattr(exc, "reason", exc)
    host = urlparse.urlsplit(url).hostname or url
    detail = str(reason or exc)
    upper = detail.upper()
    cert_error = (
        isinstance(reason, ssl.SSLCertVerificationError)
        or "CERTIFICATE_VERIFY_FAILED" in upper
        or "CERTIFICATE" in upper
    )
    if cert_error:
        return (
            f"Не удалось проверить TLS-сертификат сервера {host}. "
            "Соединение остановлено: проверка сертификатов не отключалась. "
            "Проверьте дату и время Windows, обновления корневых сертификатов, "
            "а также настройки VPN, прокси и HTTPS-проверки антивируса. "
            f"Подробности: {detail}"
        )
    if isinstance(reason, ssl.SSLError) or "SSL" in upper or "TLS" in upper:
        return f"Ошибка TLS при обращении к {host}: {detail}"
    return f"Сетевая ошибка при обращении к {url}: {detail}"


class _NoRedirect(urlrequest.HTTPRedirectHandler):
    """Отключает автоматическое следование редиректам (нужно автологину)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _ssl_context():
    """SSL-контекст: системные корни Windows + дополнительные корни из PEM.

    Проверка цепочки сертификатов и имени хоста всегда включена. Если сервер
    предъявляет неизвестный или некорректный сертификат, запрос завершается
    ошибкой — соединение с отключённой проверкой не выполняется.
    """
    ctx = ssl.create_default_context()
    if _EXTRA_ROOTS_PEM:
        try:
            ctx.load_verify_locations(cadata=_EXTRA_ROOTS_PEM)
        except (ssl.SSLError, ValueError) as exc:
            raise RuntimeError(
                "Не удалось загрузить встроенные дополнительные CA-сертификаты: "
                f"{exc}"
            ) from exc
    return ctx


def _build_opener(proxy, noredirect=False, tls_context=None):
    handlers = []
    if noredirect:
        handlers.append(_NoRedirect())
    handlers.append(
        urlrequest.HTTPSHandler(context=_ssl_context() if tls_context is None else tls_context)
    )

    if proxy:
        handlers.append(urlrequest.ProxyHandler(
            {"http": proxy, "https": proxy}))
    return urlrequest.build_opener(*handlers)


def http_fetch(url, data=None, headers=None, cookie_header=None,
               timeout=30, proxy=None, max_bytes=25 * 1024 * 1024, tls_context=None):
    """GET/POST через urllib со строгой проверкой TLS.

    Возвращает (статус, байты, финальный_url). При ошибке проверки
    сертификата запрос прекращается; повтор без проверки не выполняется.
    """
    hdrs = {
        "User-Agent": UA,
        "Accept": "text/html,application/json,*/*",
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.7",
        "Accept-Encoding": "identity",
    }
    if headers:
        hdrs.update(headers)
    if cookie_header:
        hdrs["Cookie"] = cookie_header

    req = urlrequest.Request(url, data=data, headers=hdrs)
    try:
        with _build_opener(proxy, tls_context=tls_context).open(req, timeout=timeout) as resp:
            return resp.getcode(), resp.read(max_bytes), resp.geturl()
    except HTTPError as e:
        body = b""
        try:
            body = e.read(max_bytes)
        except Exception:
            pass
        return e.code, body, getattr(e, "url", url)
    except (URLError, ssl.SSLError) as e:
        raise HttpError(_url_error_message(url, e)) from e


def _hop_request(url, method="GET", params=None, cookie_header=None,
                 proxy=None, referer=None, max_bytes=8 * 1024 * 1024):
    """Один HTTP-шаг БЕЗ следования редиректам. -> (код, заголовки, тело).

    Нужен web-токену ВК: цепочку login.vk.ru проходим сами, поглощая
    Set-Cookie на каждом шаге (как это делает браузер).
    """
    hdrs = {
        "User-Agent": UA,
        "Accept": "text/html,application/json,*/*",
        "Accept-Language": "ru-RU,ru;q=0.9",
    }
    if referer:
        hdrs["Referer"] = referer
    data = None
    if method == "POST" and params is not None:
        data = urlparse.urlencode(params).encode("utf-8")
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        hdrs["X-Requested-With"] = "XMLHttpRequest"
        hdrs["Origin"] = f"https://{urlparse.urlsplit(url).hostname or ''}"
    if cookie_header:
        hdrs["Cookie"] = cookie_header
    req = urlrequest.Request(url, data=data, headers=hdrs)
    try:
        with _build_opener(proxy, noredirect=True).open(req, timeout=30) as resp:
            return resp.getcode(), resp.headers, resp.read(max_bytes)
    except HTTPError as e:
        try:
            body = e.read(max_bytes)
        except Exception:
            body = b""
        return e.code, e.headers, body
    except (URLError, ssl.SSLError) as e:
        raise HttpError(_url_error_message(url, e)) from e


# ----------------------------------------------------- ВК ВИДЕО API (веб) -----
#
# web_token: токен api.vk.ru, который фронтенд VK Видео получает POST-ом
# на al_video.php с cookies сессии. Если сессия протухла, ВК отвечает
# редиректами login.vk.ru (autologin) — проходим цепочку, поглощая
# Set-Cookie, и повторяем запрос: так «выпадает» свежая сессия домену.

def _extract_web_token(obj):
    """Достаёт access_token из ответа web_token (массив или объект)."""
    if isinstance(obj, dict):
        if obj.get("error") or obj.get("error_code"):
            return None
        if isinstance(obj.get("payload"), (list, dict)):
            return _extract_web_token(obj["payload"])
        tok = obj.get("access_token") or obj.get("token")
        return tok if isinstance(tok, str) and tok else None
    if isinstance(obj, list):
        best = None
        for it in obj:
            if not isinstance(it, dict):
                continue
            tok = it.get("access_token") or it.get("token")
            if isinstance(tok, str) and tok:
                if it.get("user_id"):      # авторизованный токен — приоритет
                    return tok
                best = best or tok
        return best
    return None


def _web_token_host(jar, host, app_id, proxy=None):
    """web_token на одном хосте: POST + проход по редиректам автологина."""
    url = f"{host}/al_video.php?act=web_token"
    method, params = "POST", {"version": "1", "app_id": str(app_id)}
    seen = set()
    for _step in range(12):
        if url in seen:
            return None                  # петля — сессию не приняли
        seen.add(url)
        h = (urlparse.urlsplit(url).hostname or "").lower()
        try:
            code, headers, body = _hop_request(
                url, method, params, cookie_header=jar.header_for_vk(h),
                proxy=proxy, referer=host + "/")
        except HttpError:
            return None
        for sc in headers.get_all("Set-Cookie") or []:
            try:
                jar.absorb_set_cookie(h, sc)
            except Exception:
                pass
        loc = headers.get("Location")
        if code in (301, 302, 303, 307, 308) and loc:
            # браузер переигрывает редирект от POST как GET
            url, method, params = urlparse.urljoin(url, loc), "GET", None
            continue
        if code == 200:
            try:
                obj = json.loads(body.decode("utf-8", "replace"))
            except Exception:
                return None
            return _extract_web_token(obj)
        return None
    return None


def fetch_vk_web_token(jar, proxy=None):
    """Токен api.vk.ru из сессии cookies — как у сайта VK Видео.

    Пробует vkvideo.ru и vk.ru (у ВК своя сессия на каждый домен) и
    несколько app_id из фронтенда. Возвращает строку-токен или None.
    """
    if not len(jar):
        return None
    print("  [*] VK Видео API: запрашиваю web-токен (сессия из cookies) ...")
    for host in VK_HOSTS:
        label = urlparse.urlsplit(host).hostname or host
        for app_id in VK_WEB_APPS:
            tok = _web_token_host(jar, host, app_id, proxy=proxy)
            if tok:
                print(f"      [ok] web-токен получен ({label}, app_id={app_id})")
                # свежие куки цепочки — в merged_cookies.txt (для yt-dlp)
                try:
                    jar.merge_into(MERGED_COOKIES)
                except (OSError, NameError):
                    pass
                return tok
    print("      web-токен не выдан (сессию ВК не принял)")
    return None


def fetch_vk_anonym_token(proxy=None):
    """Анонимный токен api.vk.ru — видит только публичные плейлисты."""
    print("  [*] VK Видео API: анонимный токен (публичные плейлисты) ...")
    try:
        code, _headers, body = _hop_request(
            f"{OAUTH_BASE}/get_anonym_token", "POST", {
                "client_id": VK_ANON_CLIENT_ID,
                "client_secret": VK_ANON_CLIENT_SECRET,
                "scopes": VK_ANON_SCOPES,
                "v": "1",
                "app_id": VK_ANON_CLIENT_ID,
                "isApiOauthAnonymEnabled": "0",
            }, proxy=proxy, referer="https://vkvideo.ru/")
    except HttpError as e:
        print(f"      ошибка: {e}")
        return None
    if code != 200:
        print(f"      HTTP {code} — анонимный токен не получен")
        return None
    try:
        obj = json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return None
    tok = obj.get("token") if isinstance(obj, dict) else None
    if tok:
        print("      [ok] анонимный токен получен")
    return tok


def vk_api_video_get(oid, album_id, token, proxy=None):
    """Список видео альбома через api.vk.ru/method/video.get (как сайт).

    Возвращает [(owner, vid, title), ...] либо бросает HttpError с текстом
    ошибки ВК. Пагинация по offset, максимум 200 за страницу.
    """
    videos = []
    offset = 0
    count = 200
    for _page in range(60):
        q = urlparse.urlencode({
            "owner_id": oid,
            "album_id": album_id,
            "count": count,
            "offset": offset,
            "extended": "0",
            "v": VK_API_VERSION,
            "access_token": token,
        })
        code, _headers, body = _hop_request(
            f"{API_BASE}/method/video.get?{q}", "GET", None,
            proxy=proxy, referer="https://vkvideo.ru/")

        if code != 200:
            log_line(f"[vk-api] offset={offset} http_status={code}")
            raise HttpError(f"api.vk.ru ответил HTTP {code}")

        try:
            resp = json.loads(body)
        except (ValueError, UnicodeError):
            log_line(f"[vk-api] offset={offset} invalid_json")
            raise HttpError("api.vk.ru: некорректный JSON") from None

        if isinstance(resp, dict) and resp.get("error"):
            err = resp["error"]
            error_code = err.get("error_code") if isinstance(err, dict) else None
            safe_code = error_code if type(error_code) is int else "unknown"
            log_line(f"[vk-api] offset={offset} error_code={safe_code}")
            raise HttpError(f"api.vk.ru: ошибка API {safe_code}")

        response = resp.get("response") if isinstance(resp, dict) else None
        items = response.get("items") if isinstance(response, dict) else None
        if not isinstance(items, list):
            log_line(f"[vk-api] offset={offset} invalid_response_items")
            raise HttpError("api.vk.ru: отсутствует массив response.items")

        # VIDEO_DOWNLOADER_VK_API_DEBUG
        first = items[0] if items and isinstance(items[0], dict) else {}
        known_keys = (
            "owner_id", "id", "title", "description", "duration",
            "date", "image", "type", "views",
        )
        keys = ",".join(key for key in known_keys if key in first) or "-"
        title_type = type(first["title"]).__name__ if "title" in first else "missing"
        usable = sum(
            isinstance(item.get("title"), str) and bool(item["title"].strip())
            for item in items
            if isinstance(item, dict)
        )
        if usable != len(items):
            log_line(
                f"  [vk-api] offset={offset} items={len(items)} "
                f"first.keys={keys} first.title={title_type} usable_titles={usable}"
            )
        # VIDEO_DOWNLOADER_VK_API_DEBUG

        for it in items:
            if not isinstance(it, dict):
                continue
            owner, vid = it.get("owner_id"), it.get("id")
            try:
                owner, vid = int(owner), int(vid)
            except (TypeError, ValueError):
                continue
            title = it.get("title")
            videos.append((str(owner), str(vid),
                           str(title).strip() if title else None))
        if len(items) < count:
            break
        offset += len(items)
        time.sleep(0.3)
    return videos

# ------------------------------------------------------------- АВТОЛОГИН ВК ----
#
# Как устроена авторизация ВК (2025–2026): мастер-кука живёт на login.vk.ru
# (около года), а каждому домену — vk.ru, vkvideo.ru, vk.com — выдаётся СВОЯ
# сессионная кука (remixsid и т.п.) через цепочку редиректов. Поэтому
# экспорт cookies с одного домена не действует на другом. Ниже — повторение
# того, что делает браузер: идём по редиректам login.vk.ru с нашими
# cookies, поглощаем Set-Cookie и получаем свежую сессию для vkvideo.ru.

def _fetch_hop(url, cookie_header=None, proxy=None):
    """Один HTTP-шаг без следования редиректам. -> (код, заголовки, url)."""
    hdrs = {
        "User-Agent": UA,
        "Accept": "text/html,application/json,*/*",
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.7",
    }
    if cookie_header:
        hdrs["Cookie"] = cookie_header
    req = urlrequest.Request(url, headers=hdrs)
    try:
        with _build_opener(proxy, noredirect=True).open(req, timeout=30) as resp:
            return resp.getcode(), resp.headers, resp.geturl()
    except HTTPError as e:
        return e.code, e.headers, getattr(e, "url", url)
    except (URLError, ssl.SSLError) as e:
        raise HttpError(_url_error_message(url, e)) from e


def _auth_cookies_for(jar, host):
    """Словарь {ключ: значение} сессионных кук ВК, действующих на host."""
    return {k: c.value for k, c in jar.cookies.items()
            if c.value and c.name in ("remixsid", "remixnsid", "remixdsid")
            and _cookie_matches_host(c, host)}


def vk_autologin(jar, proxy=None, start_url="https://vkvideo.ru/"):
    """Входит в vkvideo.ru через автологин ВК, как это делает браузер.

    Возвращает True, если ВК выдал свежую сессионную куку для vkvideo.ru
    (remixsid/remixnsid/remixdsid) — тогда список стоит запросить заново.
    """
    if not len(jar):
        return False
    # _ignoreAutoLogin не даёт ВК запустить автологин — убираем
    for key in [k for k in jar.cookies if k[2] == "_ignoreAutoLogin"]:
        jar.cookies.pop(key, None)
    print("  [*] Автологин ВК: запрашиваю свежую сессию для vkvideo.ru ...")
    before = _auth_cookies_for(jar, "vkvideo.ru")
    url = start_url
    seen = set()
    for _hop in range(10):
        if url in seen:
            break
        seen.add(url)
        host = (urlparse.urlsplit(url).hostname or "").lower()
        try:
            code, headers, _final = _fetch_hop(
                url, cookie_header=jar.header_for_vk(host), proxy=proxy)
        except HttpError as e:
            print(f"      не вышло: {e}")
            return False
        for sc in headers.get_all("Set-Cookie") or []:
            try:
                jar.absorb_set_cookie(host, sc)
            except Exception:
                pass
        loc = headers.get("Location")
        if code in (301, 302, 303, 307, 308) and loc:
            url = urlparse.urljoin(url, loc)
            continue
        break
    after = _auth_cookies_for(jar, "vkvideo.ru")
    if after and after != before:
        print("      [ok] ВК выдал свежую сессию для vkvideo.ru")
        try:
            jar.merge_into(MERGED_COOKIES)  # свежие куки достанутся и yt-dlp
        except (OSError, NameError):
            pass
        return True
    print("      автологин не выдал сессию: нет валидной мастер-куки ВК")
    print("      (или ВК не принял User-Agent — см. user_agent.txt)")
    return False


def report_vk_auth_cookies(jar):
    """Диагностика: какие авторизационные cookies есть и для каких доменов."""
    found = {}
    for c in jar.cookies.values():
        if c.value and c.name.lower() in AUTH_COOKIE_NAMES:
            found.setdefault(c.name, set()).add(c.domain.lower())
    if not found:
        print("[i] В cookies не найдено ни одной авторизационной куки ВК")
        print("    (remixsid и т.п.) — похоже, экспорт сделан из браузера,")
        print("    где вы НЕ залогинены в ВК. Экспортируйте cookies, будучи")
        print("    вошедшими в аккаунт (страница vkvideo.ru или vk.ru).")
        return
    print("[i] Авторизационные cookies в файлах:")
    for name in sorted(found):
        domains = ", ".join(sorted(found[name]))
        print(f"      {name!s:<10s} {domains}")

# ---------------------------------------------------- РАЗБОР ССЫЛОК / HTML ----

RE_PLAYLIST = re.compile(r"playlist/(-?\d+)_(\d+)")
RE_VIDEO = re.compile(r"(?:video|clip)(-?\d+_\d+)")
RE_HREF_VIDEO = re.compile(r"(?:vkvideo\.ru|vk\.com|vk\.ru)/video(-?\d+_\d+)")


def site_of(url):
    """'vk' | 'youtube' | 'rutube' | 'site' — по домену ссылки."""
    try:
        host = (urlparse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return "site"
    if not host:
        return "site"
    if (host.endswith("vkvideo.ru") or host.endswith("vk.com")
            or host.endswith("vk.ru") or host.endswith("m.vk.com")):
        return "vk"
    if (host.endswith("youtube.com") or host.endswith("youtu.be")
            or host.endswith("youtube-nocookie.com")):
        return "youtube"
    if host.endswith("rutube.ru"):
        return "rutube"
    return "site"


def detect_vk_url(url):
    m = RE_PLAYLIST.search(url)
    if m:
        return ("playlist", m.group(1), m.group(2))
    m = RE_VIDEO.search(urlparse.unquote(url))
    if m:
        owner, vid = m.group(1).split("_", 1)
        return ("video", owner, vid)
    return (None,)


RE_SEASON_URL = re.compile(r"[?/&]season[=_](\d+)")


def parse_vk_season(url):
    """Номер сезона из ссылки: .../playlist/-1_2/season_3 -> 3."""
    m = RE_SEASON_URL.search(url or "")
    if not m:
        return None
    try:
        n = int(m.group(1))
    except ValueError:
        return None
    return n if 1 <= n <= 60 else None


def filter_by_season(videos, season):
    """Эпизоды одного сезона из общего альбома — по названиям.

    VK хранит все сезоны сериала одним альбомом, а /season_N в ссылке —
    это фильтр витрины. Названия в одном альбоме обычно однообразны,
    поэтому пробуем форматы по очереди и берём первый, который что-то
    дал: «N сезон…» → «Сезон N» (без «N серия») → «S0N…».
    """
    if not season:
        return videos
    p_direct = re.compile(f"(?<!\\d){season:d}\\s*[−–—-]?\\s*сезон", re.IGNORECASE)
    p_after = re.compile(f"сезон\\s*[−–—-]?\\s*{season:d}(?!\\d)", re.IGNORECASE)
    p_en = re.compile(f"\\bS0*{season:d}(?!\\d)", re.IGNORECASE)
    re_episode = re.compile(r"(?<!\d)\d+\s*(?:серия|сезон)|S\d+E\d+", re.IGNORECASE)
    keep = [v for v in videos if v[2] and p_direct.search(v[2])]
    if not keep:
        # «Сезон N» без номера серии рядом (иначе «2 сезон 1 серия»
        # ложно совпал бы с сезоном 1)
        keep = [v for v in videos if v[2] and p_after.search(v[2])
                and not re_episode.search(v[2])]
    if not keep:
        keep = [v for v in videos if v[2] and p_en.search(v[2])]
    return keep if keep else videos


def sanitize_name(name):
    name = re.sub(r'[\\/:*?"<>|\r\n\t%]+', " ", name or "").strip().rstrip(". ")
    return re.sub(r"\s{2,}", " ", name)[:120]


def episode_prefix_from_title(title):
    """Номер серии из названия: «... 1 сезон 3 серия «...»» -> '03'.

    Нужно, чтобы одиночные видео ложились в ту же папку и с той же
    нумерацией, что и при скачивании плейлиста (и не дублировались).
    """
    if not title:
        return None
    m = re.search(r"(\d+)\s*серия", title, re.IGNORECASE)
    if not m:
        return None
    try:
        n = int(m.group(1))
    except ValueError:
        return None
    if not (1 <= n <= 999):
        return None
    return f"{n:02d}" if n < 100 else f"{n:03d}"


def short_label(title, limit=44):
    """Компактная подпись для прогресса: «1×03 «Название серии»»."""
    t = (title or "").strip()
    if not t:
        return "видео"
    m = re.search(r"(\d+)\s*сезон\s+(\d+)\s*серия", t, re.IGNORECASE)
    if m:
        base = f"{m.group(1)}×{int(m.group(2)):02d}"
        nm = re.search(r"«([^»]+)", t)
        if nm and nm.group(1).strip():
            room = limit - len(base) - 3
            if room > 4:
                return f"{base} «{nm.group(1).strip()[:room]}»"
        return base
    return t[:limit]


def _balanced_json_objects(text, needles, limit=4_000_000):
    """Ищет сбалансированные JSON-объекты, начинающиеся с позиций needle."""
    results = []
    n = len(text)
    scan = text[:limit]
    for needle in needles:
        if len(results) > 8000:
            break
        start = 0
        while True:
            idx = scan.find(needle, start)
            if idx == -1 or idx >= n:
                break
            depth = 0
            in_str = False
            esc = False
            end = -1
            for i in range(idx, min(idx + 200_000, len(scan))):
                ch = scan[i]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                else:
                    if ch == '"':
                        in_str = True
                    elif ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                        if depth == 0:
                            end = i + 1
                            break
            if end == -1:
                start = idx + len(needle)
                continue
            chunk = scan[idx:end]
            start = end
            try:
                obj = json.loads(chunk)
            except Exception:
                continue
            if isinstance(obj, dict):
                results.append(obj)
    return results


def scan_html_for_videos(html):
    """Извлекает (owner, vid, title) из HTML-страницы: ссылки + встроенный JSON."""
    videos = []
    seen = set()

    def add(owner, vid, title=None):
        key = (str(owner), str(vid))
        if key in seen:
            return
        seen.add(key)
        videos.append((str(owner), str(vid), title))

    # 1) объекты вида {"owner_id": -123, "id": 456..., "title": "..."}
    for obj in _balanced_json_objects(html, ['{"owner_id"', '{"id":']):
        oid = obj.get("owner_id") or obj.get("OwnerId") or obj.get("oid")
        vid = obj.get("id") or obj.get("itemId") or obj.get("video_id")
        if oid is None or vid is None:
            continue
        try:
            oid, vid = int(oid), int(vid)
        except (TypeError, ValueError):
            continue
        if vid < 456239000:  # эвристика: id видео VK начинаются с 4562...
            continue
        title = obj.get("title") or obj.get("md_title")
        if isinstance(title, str):
            title = re.sub(r"<[^>]+>", "", title).strip()
        else:
            title = None
        add(oid, vid, title)

    # 2) обычные ссылки на видео
    for m in RE_HREF_VIDEO.finditer(html):
        owner, vid = m.group(1).split("_", 1)
        add(owner, vid)

    # 3) список-формат [[owner, vid, ...], ...]
    if not videos:
        for m in re.finditer(r"\[(-?\d{2,}),(4562\d{6,8})[,\\\]]", html):
            add(m.group(1), m.group(2))

    return videos


def extract_page_title(html):
    for pattern in (r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"',
                    r"<title[^>]*>([^<]+)</title>"):
        m = re.search(pattern, html)
        if m:
            return re.sub(r"<[^>]+>", "", m.group(1)).strip()
    return None

# ------------------------------------------------------- СТРАТЕГИИ СПИСКА ----

def try_webapi_strategy(oid, album_id, jar, proxy=None):
    """Список видео через VK Видео API — путь самого сайта vkvideo.ru.

    Сначала web-токен из сессии cookies (видит приватное), затем анонимный
    (только публичное). Возвращает (videos, method); method=None, если не
    получилось.
    """
    videos = []
    tok = fetch_vk_web_token(jar, proxy=proxy)
    if tok:
        try:
            videos = vk_api_video_get(oid, album_id, tok, proxy=proxy)
        except HttpError as e:
            print(f"      video.get: {e}")
        if videos:
            return videos, "VK Видео API (web-токен)"
    if not videos:
        tok = fetch_vk_anonym_token(proxy=proxy)
        if tok:
            try:
                videos = vk_api_video_get(oid, album_id, tok, proxy=proxy)
            except HttpError as e:
                print(f"      video.get: {e}")
            if videos:
                return videos, "VK Видео API (анонимно)"
    return [], None


def try_page_strategy(oid, album_id, jar, proxy=None):
    """Разбор HTML страницы плейлиста (первая порция + og:title)."""
    path = f"https://vkvideo.ru/playlist/{oid}_{album_id}"
    for url in (path, f"https://vk.com/video/playlist/{oid}_{album_id}"):
        try:
            host = urlparse.urlsplit(url).hostname
            print(f"  [*] Пробую разобрать страницу {host} ...")
            status, body, final = http_fetch(
                url, cookie_header=jar.header_for_vk(host), proxy=proxy)
            if status != 200:
                print(f"      HTTP {status} — не критично")
                continue
            html = body.decode("utf-8", "replace")
            title = extract_page_title(html)
            videos = scan_html_for_videos(html)
            if videos:
                return videos, f"страница {host}", title
            print("      видео в HTML не найдены")
        except HttpError as e:
            print(f"      ошибка: {e}")
    return [], None, None


def try_api_strategy(oid, album_id, token, proxy=None):
    """VK API video.get с пользовательским access_token (самый надёжный путь)."""
    if not token:
        return []
    print("  [*] Пробую VK API video.get (по токену) ...")
    videos = []
    offset = 0
    count = 200
    for _page in range(100):
        url = (
            f"https://api.vk.com/method/video.get?owner_id={oid}&album_id={album_id}"
            f"&offset={offset:d}&count={count:d}&extended=0&v=5.131&access_token={urlparse.quote(token)}"
        )
        status, body, _ = http_fetch(url, proxy=proxy)
        try:
            resp = json.loads(body.decode("utf-8", "replace"))
        except Exception as e:
            print(f"      ошибка разбора ответа API: {e}")
            return []
        if "error" in resp:
            print(f"      API: ошибка {resp['error'].get('error_code')}: {resp['error'].get('error_msg')}")
            return []
        data = resp.get("response") or {}
        items = data.get("items") or []
        for it in items:
            owner, vid = it.get("owner_id"), it.get("id")
            title = it.get("title")
            try:
                videos.append((str(int(owner)), str(int(vid)),
                               str(title).strip() if title else None))
            except (TypeError, ValueError):
                continue
        if len(items) < count:
            break
        offset += len(items)
        time.sleep(0.3)
    return videos


def manual_paste_strategy():
    """Резерв: пользователь вставляет ссылки на видео из открытого плейлиста."""
    print()
    print("Ручной режим: откройте плейлист в браузере (вы вошли в ВК),")
    print("скопируйте ссылки на видео (ПКМ по эпизоду -> Копировать ссылку)")
    print("и вставьте сюда построчно. Пустая строка = конец ввода.")
    print()
    videos = []
    seen = set()
    while True:
        try:
            line = input().strip()
        except EOFError:
            break
        if not line:
            break
        for m in RE_VIDEO.finditer(urlparse.unquote(line)):
            owner, vid = m.group(1).split("_", 1)
            if (owner, vid) not in seen:
                seen.add((owner, vid))
                videos.append((owner, vid, None))
    return videos

# ------------------------------------------------------------ RUTUBE ---------

def rutube_enumerate(url, ytdlp):
    """Список видео Rutube через yt-dlp -J --flat-playlist.

    Возвращает (items, title): items = [(url, title), ...], title — название
    плейлиста (или одиночного видео). Работает и с /plst/, и с каналами,
    и с одиночными /video/.
    """
    print("  [*] Получаю список через yt-dlp (несколько секунд) ...")
    cmd = [ytdlp, "-J", "--flat-playlist", "--no-warnings", url]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=300)
    except subprocess.TimeoutExpired:
        raise RuntimeError("yt-dlp не ответил за 5 минут")
    except OSError as e:
        raise RuntimeError(f"не удалось запустить yt-dlp: {e}")
    if r.returncode != 0:
        err = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError(err[-1] if err else f"код выхода {r.returncode}")
    try:
        data = json.loads(r.stdout.decode("utf-8", "replace"))
    except Exception as e:
        raise RuntimeError(f"не удалось разобрать ответ yt-dlp: {e}")
    if not isinstance(data, dict):
        raise RuntimeError("неожиданный ответ yt-dlp")

    title = data.get("title")
    entries = data.get("entries")
    if entries is None:
        # одиночное видео
        u = data.get("webpage_url") or url
        return [(u, title)], title

    items = []
    for i, e in enumerate(entries, 1):
        if not isinstance(e, dict):
            continue
        u = e.get("url") or e.get("webpage_url") or ""
        if not u and e.get("id"):
            u = f"https://rutube.ru/video/{e['id']}/"
        if not u:
            continue
        items.append((u, e.get("title") or (f"видео {i:d}")))
    return items, title

# ------------------------------------------------------------ YT-DLP ---------

def find_ytdlp():
    names = ("yt-dlp.exe", "yt-dlp") if os.name == "nt" else ("yt-dlp", "yt-dlp.exe")

    directories = (
        os.path.join(THIRD_PARTY_APPS_DIR, "yt-dlp"),
        THIRD_PARTY_APPS_DIR,
        PROJECT_ROOT,
        os.getcwd(),
    )

    for directory in directories:
        for name in names:
            candidate = os.path.join(directory, name)

            if os.path.isfile(candidate):
                return os.path.abspath(candidate)

    for name in names:
        candidate = shutil.which(name)

        if candidate:
            return os.path.abspath(candidate)

    return None


FFMPEG_DIRNAME = "ffmpeg"   # папка рядом со скриптом со всем ffmpeg-набором


def find_ffmpeg():
    """Ищет ffmpeg (сначала third-party/apps/, затем папка "ffmpeg").

    Понимает любую распаковку архива:
      ffmpeg/ffmpeg.exe                      (файлы россыпью)
      ffmpeg/bin/ffmpeg.exe
      ffmpeg/<подпапка>/ffmpeg.exe           (напр. ffmpeg-7.1-essentials_build)
      ffmpeg/<подпапка>/bin/ffmpeg.exe
    Возвращает полный путь к ffmpeg или None. ffprobe ищется рядом (та же
    папка) — yt-dlp получает --ffmpeg-location на эту папку, поэтому
    находит там же и ffprobe, и все dll (Windows грузит их из папки exe).
    """
    names = ("ffmpeg.exe", "ffmpeg") if os.name == "nt" \
        else ("ffmpeg", "ffmpeg.exe")
    cands = []
    for root in (THIRD_PARTY_APPS_DIR, os.path.join(PROJECT_ROOT, FFMPEG_DIRNAME)):
        if not os.path.isdir(root):
            continue
        # на Windows — сначала .exe; без расширения оставлен как запасной
        cands += [os.path.join(root, n) for n in names]
        cands += [os.path.join(root, "bin", n) for n in names]
        for sub in sorted(glob.glob(os.path.join(root, "*"))):
            if os.path.isdir(sub):
                cands += [os.path.join(sub, n) for n in names]
                cands += [os.path.join(sub, "bin", n) for n in names]
    for p in cands:
        if os.path.isfile(p):
            return p
    return None


def find_ffprobe(ffmpeg_path):
    """ffprobe рядом с найденным ffmpeg (в той же папке) или None."""
    if not ffmpeg_path:
        return None
    names = ("ffprobe.exe", "ffprobe") if os.name == "nt" else ("ffprobe", "ffprobe.exe")
    d = os.path.dirname(ffmpeg_path)
    for n in names:
        p = os.path.join(d, n)
        if os.path.isfile(p):
            return p
    return None


def find_ffmpeg_next_to_script():
    """ffmpeg.exe, лежащий рядом со скриптом (старая укладка) — для подсказки."""
    names = ("ffmpeg.exe", "ffmpeg") if os.name == "nt" else ("ffmpeg", "ffmpeg.exe")
    for name in names:
        p = os.path.join(PROJECT_ROOT, name)
        if os.path.isfile(p):
            return p
    return None


def find_aria2c():
    names = ("aria2c.exe", "aria2c") if os.name == "nt" else ("aria2c", "aria2c.exe")

    directories = (
        os.path.join(THIRD_PARTY_APPS_DIR, "aria2"),
        THIRD_PARTY_APPS_DIR,
        PROJECT_ROOT,
        os.getcwd(),
    )

    for directory in directories:
        for name in names:
            candidate = os.path.join(directory, name)

            if os.path.isfile(candidate):
                return os.path.abspath(candidate)

    for name in names:
        candidate = shutil.which(name)

        if candidate:
            return os.path.abspath(candidate)

    return None


QUALITY_MAP = {
    "best": None, "2160": 2160, "1440": 1440, "1080": 1080,
    "720": 720, "480": 480, "360": 360, "240": 240, "144": 144,
    "audio": None,
}


def _quality_height(quality):
    """Высота из ответа пользователя: '1080' -> 1080; best/audio -> None.

    Высоту берём прямо из строки, а не из QUALITY_MAP: меню показывает
    реальные качества конкретного видео (у ВК бывают 240 и 144), и любой
    показанный вариант должен работать, а не молча превращаться в best.
    """
    if quality in (None, "", "best", "audio"):
        return None
    try:
        h = int(str(quality).strip())
    except (TypeError, ValueError):
        return None
    return h if 1 <= h <= 4320 else None


def _sane_format_id(fid):
    """id формата, который можно подставить в -f (без спецсимволов -f)."""
    fid = (fid or "").strip()
    return fid if re.fullmatch(r"[A-Za-z0-9_.\-]+", fid) else None


def build_format(quality, ffmpeg_found, audio_langs=None, audio_ids=None):
    """Строка -f для yt-dlp: предпочитаем mp4-контейнер, иначе что есть.

    YouTube без фильтров отдаёт AV1/VP9 + Opus — склейка выходит .webm,
    который не открывается половиной плееров и телевизоров. Фильтры
    [ext=mp4]/[ext=m4a] оставляют mp4-семейство (на YouTube это любая
    высота), а сам КОДЕК — H.264 вместо AV1 — выбирает сортировка -S
    в build_ytdlp_cmd: без неё yt-dlp предпочитает AV1, и Windows 10
    при открытии файла просит «расширение для видео AV1».
    Без ffmpeg берём цельный файл (прогрессивный mp4).

    audio_langs — выбранные озвучки (языки аудио-дорожек):
      * один язык: перед основными вариантами добавляются варианты с
        фильтром [language=…] — если дорожки нет, сработает запасной
        вариант без фильтра (возьмётся основная дорожка);
      * несколько языков: все дорожки склеиваются в один файл —
        переключение озвучки прямо в плеере (нужен ffmpeg и флаг
        --audio-multistreams, его добавляет build_ytdlp_cmd).
    audio_ids — то же самое, но точными id форматов (dash_streams-10010):
    у VK коды языков (ru0…ru8) есть не у каждого эпизода, а id формат
    получает всегда — по нему дорожка выбирается безошибочно.
    """
    if quality == "audio":
        return None  # обрабатывается отдельно через -x
    h = _quality_height(quality)
    # основная цепочка вариантов (как было)
    if h is None:
        if ffmpeg_found:
            base = "bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b"
        else:
            base = "b[ext=mp4]/b"
    else:
        if ffmpeg_found:
            base = (
                f"bv*[height<={h:d}][ext=mp4]+ba[ext=m4a]/"
                f"b[height<={h:d}][ext=mp4]/bv*[height<={h:d}]+"
                f"ba/b[height<={h:d}]/b"
            )
        else:
            base = f"b[height<={h:d}][ext=mp4]/b[height<={h:d}]/b"
    ids = [i for i in (_sane_format_id(x) for x in (audio_ids or [])) if i]
    if ids and ffmpeg_found:
        # точный выбор: видео + перечисленные дорожки (в их порядке)
        if h is None:
            vid_m, vid_any = "bv*[ext=mp4]", "bv*"
        else:
            vid_m = f"bv*[height<={h:d}][ext=mp4]"
            vid_any = f"bv*[height<={h:d}]"
        joined = "+".join(ids)
        return f"{vid_m}+{joined}/{vid_any}+{joined}/{base}"
    langs = [l for l in (audio_langs or []) if l]
    if not langs or not ffmpeg_found:
        # без ffmpeg качается цельный файл — дорожку в нём не заменить;
        # то же самое, если язык не выбран
        return base
    if h is None:
        vid_m, vid_any = "bv*[ext=mp4]", "bv*"
    else:
        vid_m = f"bv*[height<={h:d}][ext=mp4]"
        vid_any = f"bv*[height<={h:d}]"
    if len(langs) == 1:
        L = langs[0]
        pref = (f"{vid_m}+ba[ext=m4a][language={L}]/{vid_any}+ba[language={L}]/")
    else:
        tracks = "+".join(f"ba[ext=m4a][language={l}]" for l in langs)
        pref = f"{vid_m}+{tracks}/"
    return pref + base


# Шаблоны строки прогресса yt-dlp: рядом с процентами всегда видно,
# ЧТО именно скачивается (название видео), а при плейлисте — и номер серии.
# %(progress._default_template)s — стандартная строка yt-dlp (проценты,
# скорость, ETA, счётчик фрагментов), к ней только добавляется заголовок.
PROGRESS_TMPL_ITEM = "download:[download] %(info.title).50s | %(progress._default_template)s"
PROGRESS_TMPL_PLAYLIST = "download:[download] [%(info.playlist_index)s/%(info.n_entries)s] %(info.title).50s | %(progress._default_template)s"

# --- Прогресс: свои компактные строки вместо потока yt-dlp ---------------
# yt-dlp печатает обновление по каждому фрагменту HLS (Rutube — это сотни
# фрагментов), а его строка длиннее ширины консоли: \r уже не может
# перерисовать начало, и окно заполняется обрезками («спам»). Поэтому вывод
# yt-dlp читаем сами и рисуем ОДНУ короткую строку с номером эпизода и баром.

RE_DL_LINE = re.compile(
    r"\[download\]\s+(?:.*?\s*\|\s*)?(?P<pct>\d+(?:\.\d+)?)%\s+of\s+~?\s*"
    r"(?P<size>[\d.]+\w+)"
    r"(?:\s+at\s+(?P<speed>[\d.]+\s*\w*/s)\s+ETA\s+(?P<eta>[\d:]+))?")
RE_DL_FRAG = re.compile(r"\(frag\s+(?P<cur>\d+)/(?P<total>\d+)\)")
RE_DL_FINAL = re.compile(
    r"\[download\]\s+(?:.*?\s*\|\s*)?100% of\s+~?\s*(?P<size>[\d.]+\w+)\s+"
    r"in\s+(?P<dur>[\d:]+)\s+at\s+(?P<speed>[\d.]+\s*\w*/s)")
RE_DL_LABEL = re.compile(r"\[download\]\s+(?P<label>[^|]+?)\s*\|\s*\d")

# Прогресс aria2c (внешнего загрузчика yt-dlp): строки вида
#   [#c56330 916MiB/918MiB(99%) CN:6 DL:9.3MiB ETA:2s]
# печатаются раз в секунду и без разбора заливают консоль. Парсим их в
# нашу компактную строку прогресса, а нераспознанные — глушим.
RE_ARIA2_LINE = re.compile(
    r"\[#[0-9A-Za-z]+ +"
    r"(?P<done>[\d.]+[KMGT]?i?B)/(?P<total>[\d.]+[KMGT]?i?B)"
    r"(?:\((?P<pct>\d+)%\))?"
    r"(?: +CN:(?P<cn>\d+))?"
    r"(?: +DL:(?P<speed>[\d.]+ *[KMGT]?i?B(?:/s)?))?"
    r"(?: +ETA:(?P<eta>[\dhms]+))?"
    r"\]")

# Шум aria2c при скачивании с YouTube: CDN Гугла отклоняет часть
# параллельных TLS-соединений («SSL/TLS handshake failure»), aria2c сам
# пересоздаёт их, и файл скачивается полностью — но каждая попытка
# печатается с полным URL на несколько строк. Глушим и считаем.
RE_ARIA2_ERR1 = re.compile(r"^\d{2}/\d{2} \d{2}:\d{2}:\d{2} \[ERROR\] CUID#\d+ - ")
RE_ARIA2_ERR2 = re.compile(r"^Exception: \[AbstractCommand\.cc:")
RE_ARIA2_ERR3 = re.compile(r"^\s*-> \[SocketCore\.cc:")

# Постобработка yt-dlp печатает итоговый файл в кавычках — запоминаем
# путь, чтобы после скачивания прописать имена звуковых дорожек.
RE_POSTPROC_FILE = re.compile(
    r'(?:Merging formats into|Embedding subtitles in|Adding metadata to) '
    r'"(?P<path>.+)"')
# Какие именно форматы качает yt-dlp: «[info] …: Downloading 1 format(s):
# dash_sep-1+dash_streams-10022» — по id понимаем, какие дорожки попали
# в файл (и в каком порядке), чтобы подписать их правильными именами.
RE_DL_FORMATS = re.compile(r"Downloading \d+ format\(s\): (?P<ids>[^\s]+)")

# Подсказка про JavaScript-runtime (Deno) — показывается один раз за запуск
_JS_HINT_SHOWN = False


def _terminal_width():
    try:
        return shutil.get_terminal_size((100, 20)).columns
    except Exception:
        return 100


class ProgressLine:
    """Однострочный прогресс: «[3/15] 1×01 «Название» █░░░ 48.9% …»."""

    def __init__(self, label):
        self.label = label
        self.is_tty = bool(getattr(sys.stdout, "isatty",
                                   lambda: False)())
        self._last_t = 0.0
        self._last_pct = -100.0
        self._milestone = -1
        self._drawn = 0

    def _clear(self):
        if self._drawn:
            sys.stdout.write("\r" + " " * self._drawn + "\r")
            sys.stdout.flush()
            self._drawn = 0

    def passthrough(self, text):
        """Печатает обычную строку поверх прогресса (с очисткой)."""
        self._clear()
        print(text)

    def update(self, pct, extra=""):
        if pct >= 100.0:
            return
        milestone = int(pct) // 10
        hit = milestone > self._milestone
        if hit:
            self._milestone = milestone
        if self.is_tty:
            if hit:
                # веха — и в лог сессии (перерисовки %% там не нужны)
                log_line(f"  {self.label} — {int(pct):d}% {extra}")
            now = time.time()
            if (pct - self._last_pct < 1.0) and (now - self._last_t < 0.5):
                return
            self._last_t, self._last_pct = now, pct
            cols = _terminal_width()
            filled = int(pct / 100.0 * 16 + 0.5)
            bar = "█" * filled + "░" * (16 - filled)
            text = f"  {self.label} {bar} {pct:5.1f}%{('  ' + extra) if extra else ''}"
            text = text[:cols - 1]
            pad = max(self._drawn - len(text), 0)
            sys.stdout.write("\r" + text + " " * pad)
            sys.stdout.flush()
            self._drawn = len(text)
        elif hit:
            # вывод перенаправлен в файл — только вехи по 10%
            # (print попадёт и в лог через дублирование вывода)
            print(f"  {self.label} — {int(pct):d}% {extra}")

    def done(self, text):
        self._clear()
        if text:
            print(text)


def _aria2_extra(m):
    """Доп. информация из строки aria2c: «916MiB/918MiB · 9.3MiB/s · ETA 2s»."""
    parts = []
    done, total = m.group("done"), m.group("total")
    if done and total and total != "0B":  # 0B/0B — размер ещё неизвестен
        parts.append(f"{done}/{total}")
    speed = (m.group("speed") or "").replace(" ", "")
    if speed and speed != "0B":
        parts.append(speed + ("" if speed.endswith("/s") else "/s"))
        if m.group("eta"):
            parts.append("ETA " + m.group("eta"))
    return " · ".join(parts)


def _progress_extra(m, mfrag):
    parts = []
    if m and m.group("size"):
        parts.append(m.group("size"))
    if mfrag:
        parts.append(f"frag {mfrag.group('cur')}/{mfrag.group('total')}")
    if m and m.group("speed"):
        parts.append(m.group("speed").replace(" ", ""))
        if m.group("eta"):
            parts.append("ETA " + m.group("eta"))
    return " · ".join(parts)


# Кодировки для «ремонта» строк yt-dlp.exe: сборка PyInstaller пишет
# кириллицу в пайп ANSI-кодировкой системы (cp1251 на русской Windows),
# а чтение как UTF-8 с errors="replace" превращало путь в [Merger] в цепочку
# «?????». Какую именно кодировку использует система, спрашиваем у Windows
# (GetACP); на случай сбоя добавлены типичные кириллические.
def _windows_ansi_codec():
    """Имя ANSI-кодировки системы (Windows) или None.

    Именно этой кодировкой Python внутри yt-dlp.exe пишет в пайп, поэтому
    её и пробуем первой: на русской Windows это cp1251, на турецкой —
    cp1254 и т.д. (названия видео на локальном языке останутся читаемыми).
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        name = f"cp{ctypes.windll.kernel32.GetACP():d}"
        "".encode(name)          # кодек точно есть в Python?
        return name
    except Exception:
        pass
    try:
        import locale
        name = locale.getpreferredencoding(False)
        if name and name.lower() not in ("utf-8", "utf8", "ascii"):
            "".encode(name)
            return name
    except Exception:
        pass
    return None


_YTDLP_FALLBACK_ENCODINGS = []
for _enc in (_windows_ansi_codec(), "cp1251", "cp866"):
    if _enc and _enc not in _YTDLP_FALLBACK_ENCODINGS:
        _YTDLP_FALLBACK_ENCODINGS.append(_enc)
_YTDLP_FALLBACK_ENCODINGS = tuple(_YTDLP_FALLBACK_ENCODINGS)


def _fix_console_encoding(line):
    """Чинит строку, прочитанную из вывода yt-dlp с surrogateescape.

    Строка без суррогатов — корректный UTF-8, возвращается как есть.
    Иначе восстанавливаем исходные байты и пробуем кодировки в порядке
    _YTDLP_FALLBACK_ENCODINGS (ANSI системы, затем cp1251/cp866);
    совсем непонятные байты заменяются на символ «?».
    """
    try:
        line.encode("utf-8")
        return line
    except UnicodeEncodeError:
        pass
    raw = line.encode("utf-8", "surrogateescape")
    for enc in _YTDLP_FALLBACK_ENCODINGS:
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def run_ytdlp_streaming(cmd, label, label_from_line=False, events=None):
    """Запускает yt-dlp и читает его вывод сама.

    Рисует компактную строку прогресса (всегда уже ширины консоли),
    печатает важное (ошибки, постобработку) и глушит шум [download].
    Возвращает (код_выхода, уже_был_скачан); 'fail' — не удалось запустить.
    events — необязательный словарь «что произошло»:
      events["flags"]  — пополняется 'unsafe_ext', если yt-dlp откажется
                         скачивать из-за «небезопасного расширения» (баг VK:
                         названием дорожки субтитров) — по этому флагу
                         вызывающий код повторяет скачивание без субтитров;
      events["file"]   — путь итогового файла из строк постобработки
                         («Merging formats into …» и т.п.);
      events["fmts"]   — id форматов, которые реально скачались.
    """
    global _JS_HINT_SHOWN
    env = os.environ.copy()
    env["PATH"] = PROJECT_ROOT + os.pathsep + env.get("PATH", "")
    # На всякий случай просим Python внутри yt-dlp писать UTF-8 (срабатывает
    # для pip-установки yt-dlp); exe-сборка это игнорирует — она пишет в
    # пайп ANSI-кодировкой системы (cp1251 на русской Windows), поэтому
    # ниже декодируем каждую строку сами (см. _fix_console_encoding).
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
    except OSError as e:
        print(f"[!] Не удалось запустить yt-dlp: {e}")
        return ("fail", False)
    # Читаем вывод через обёртку с errors="surrogateescape": корректный
    # UTF-8 проходит как есть, а «чужие» байты (cp1251) остаются узнаваемыми
    # и исправляются постфактум в _fix_console_encoding. newline=None —
    # универсальные переводы строк: прогресс aria2c рисуется через \r.
    stream = io.TextIOWrapper(proc.stdout, encoding="utf-8",
                              errors="surrogateescape", newline=None)
    pl = ProgressLine(label)
    already = False
    log_line(f"$ {' '.join(cmd)}")
    aria2_noise = 0   # соединения, отклонённые сервером и повторенные
    finals = 0    # сколько «100% of ...» уже видели (видео+звук = 2)
    try:
        for raw in stream:
            line = _fix_console_encoding(raw).rstrip("\r\n")
            if not line.strip():
                continue
            # служебные строки yt-dlp БЕЗ префикса [download]: удаление
            # исходников после склейки и временный cookies-файл, который
            # yt-dlp пишет для внешнего загрузчика (aria2c) — глушим
            if ("Deleting original" in line
                    or "Writing temporary cookies file" in line):
                log_line(line)      # на экране шум, а в логе — полезно
                continue
            if (RE_ARIA2_ERR1.match(line)
                    or RE_ARIA2_ERR2.match(line)
                    or RE_ARIA2_ERR3.match(line)
                    or (aria2_noise and line.strip() == "(0)")):
                aria2_noise += 1
                log_line(line)
                continue
            if "[download]" in line:
                mf = RE_DL_FINAL.search(line)
                if mf:
                    finals += 1
                    if finals == 1:
                        pl.done(
                            f"  [ok] {label} — {mf.group('size')} за "
                            f"{mf.group('dur')} ({mf.group('speed').replace(' ', '')})"
                        )
                    else:
                        # видео и звук качаются отдельными файлами:
                        # второй финал печатаем короткой строкой
                        print(
                            f"      + {mf.group('size')} за {mf.group('dur')} "
                            f"({mf.group('speed').replace(' ', '')})"
                        )
                    continue
                if "%" in line:
                    m = RE_DL_LINE.search(line)
                    if m:
                        if label_from_line:
                            ml = RE_DL_LABEL.search(line)
                            if ml and ml.group("label").strip():
                                pl.label = ml.group("label").strip()[:60]
                        pl.update(float(m.group("pct")),
                                  _progress_extra(m, RE_DL_FRAG.search(line)))
                        continue
                if ("has already been downloaded" in line
                        or "has already been recorded in the archive" in line):
                    already = True
                    if (events is not None
                            and "has already been downloaded" in line):
                        # в этой строке yt-dlp печатает путь готового файла:
                        # запоминаем — имена дорожек можно дописать и в него
                        mf = line.split("[download]", 1)[-1].split(
                            " has already been downloaded", 1)[0].strip()
                        if mf:
                            events["file"] = mf
                    pl.done(f"  [i] {label} — уже скачивали, пропускаю.")
                    continue
                if "Destination:" in line:
                    log_line(line)
                    continue
                pl.passthrough("  " + line.strip())
                continue
            # прогресс aria2c: [#c56330 916MiB/918MiB(99%) CN:6 DL:9.3MiB]
            m2 = RE_ARIA2_LINE.search(line)
            if m2:
                if m2.group("pct"):
                    pl.update(float(m2.group("pct")), _aria2_extra(m2))
                continue
            if line.startswith("[#") and "]" in line:
                continue  # похоже на прогресс aria2c — не спамим консоль
            if "No supported JavaScript runtime" in line:
                # Длинный WARNING про Deno замещаем двумя короткими
                # строками и только один раз за запуск
                if not _JS_HINT_SHOWN:
                    _JS_HINT_SHOWN = True
                    pl.passthrough("  [i] yt-dlp: не найден JavaScript-runtime (Deno) — часть форматов YouTube может отсутствовать.")
                    pl.passthrough("      Лечится установкой Deno: https://github.com/yt-dlp/yt-dlp/wiki/EJS")
                continue
            if (events is not None and "unsafe_ext" not in events["flags"] and ("is unusual" in line or "for safety reasons" in line)):
                # yt-dlp отказался из-за «расширения» вроде 'ru.Ru AUTO'
                # (название дорожки субтитров VK) — видео не скачалось.
                # Строку yt-dlp может перенести, поэтому ловим любой кусок.
                events["flags"].append("unsafe_ext")
            if events is not None:
                mf = RE_POSTPROC_FILE.search(line)
                if mf:
                    # последний файл постобработки и есть итоговый
                    events["file"] = mf.group("path")
                mf = RE_DL_FORMATS.search(line)
                if mf:
                    events["fmts"] = mf.group("ids").split("+")
            pl.passthrough(line.rstrip())
        rc = proc.wait()
    except KeyboardInterrupt:
        pl.done("")
        try:
            proc.terminate()
        except Exception:
            pass
        print("\n[!] Прервано пользователем (докачка поддерживается — "
              "просто запустите снова)")
        raise
    pl.done("")
    if aria2_noise:
        print(
            f"  [i] aria2c: {aria2_noise:d} соединений отклонено сервером (SSL) и "
            "повторено автоматически — на скачанный файл не влияет."
        )
    return (rc, already)


def parse_probe_json(data):
    """Вытаскивает из JSON yt-dlp (-J) качества, дорожки и субтитры.

    Возвращает словарь или None, если ответ непонятен:
      heights          — доступные высоты по убыванию (или None)
      title            — название видео (или None)
      audio_tracks     — аудио-дорожки С кодом языка [{code, name,
                         fmt}] (для меню и старого выбора по языкам)
      audio_tracks_all — все дорожки, включая без кода языка: у VK
                         озвучки бывают и без ru0…ru8 — их выбирают
                         точным id формата (fmt)
      audio_langs      — коды языков дорожек (для совместимости)
      audio_unlabeled  — сколько аудио-дорожек БЕЗ указания языка
      audio_dash_count — сколько аудио-форматов лежит в dash_streams
                         (манифест озвучек VK: сколько дорожек реально
                         видит yt-dlp — до уточнения названиями)
      audio_mpd_urls   — ссылки на DASH-манифесты, где живут дорожки
      sub_langs        — языки ручных субтитров
      auto_sub_langs   — языки автосубтитров (без ручных дублей)
      sub_entries      — {язык: [{url, ext}, ...]} ручных субтитров
      auto_sub_entries — то же для автосубтитров
    """
    if not isinstance(data, dict):
        return None
    heights = set()
    tracks = {}
    unlabeled = {}
    audio_unlabeled = 0
    dash_audio = 0
    dash_audio_formats = []
    mpd_urls = []
    for f in data.get("formats") or []:
        if not isinstance(f, dict):
            continue
        has_video = f.get("vcodec") not in (None, "none")
        has_audio = f.get("acodec") not in (None, "none")
        if has_video:
            h = f.get("height")
            if isinstance(h, int) and h > 0:
                heights.add(h)
            continue
        if not has_audio:
            continue
        fid = f.get("format_id") or ""
        if fid.startswith("dash_streams"):
            dash_audio += 1      # аудио-форматы манифеста озвучек VK
            # полный список dash_streams: по нему дорожки потом делятся
            # по наборам манифеста — код языка у озвучек VK бывает не
            # уникальным (все русские озвучки — «ru»), по языку их
            # сгруппировать нельзя
            dash_audio_formats.append({
                "fid": fid,
                "lang": (f.get("language") or "").strip() or None,
                "note": (f.get("format_note") or "").strip(),
                "ext": (f.get("ext") or "").strip(),
                "tbr": f.get("tbr"), "abr": f.get("abr"),
                "mpd": f.get("manifest_url"),
            })
        lang = (f.get("language") or "").strip()
        if not lang:
            # дорожка без кода языка: озвучки VK лежат в отдельном
            # манифесте dash_streams (dash_sep/dash_webm — это лестница
            # битрейтов ОСНОВНОГО звука, их дорожками не считаем).
            # Название возьмём из манифеста, выбор — точным id
            if fid.startswith("dash_streams"):
                mu = f.get("manifest_url")
                if fid not in unlabeled:
                    unlabeled[fid] = {"code": None, "name": None,
                                      "fmt": fid, "mpd": mu}
                if mu and mu not in mpd_urls:
                    mpd_urls.append(mu)
            else:
                audio_unlabeled += 1
            continue
        t = tracks.get(lang)
        if t is None:
            t = tracks[lang] = {"code": lang, "name": None, "fmt": None,
                                "_rank": -1.0}
        note = (f.get("format_note") or "").strip()
        if not t["name"] and note and not _is_generic_note(note):
            t["name"] = note
        # «лучшая» дорожка языка: m4a предпочтительнее, дальше — битрейт
        rank = (1000 if (f.get("ext") or "").lower() == "m4a" else 0) \
            + float(f.get("tbr") or f.get("abr") or 0)
        if rank > t["_rank"]:
            t["fmt"] = f.get("format_id")
            t["_rank"] = rank
        mu = f.get("manifest_url")
        if (mu and mu not in mpd_urls
                and (f.get("format_id") or "").startswith("dash")):
            mpd_urls.append(mu)

    def _nat_key(s):
        # по-человечески: ru0, ru1, … ru9, ru10 (а не ru0, ru1, ru10, ru2)
        return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", s)]

    track_list = [tracks[k] for k in sorted(tracks, key=_nat_key)]
    unlab_list = [unlabeled[k] for k in sorted(unlabeled, key=_nat_key)]
    for t in track_list:
        t.pop("_rank", None)
    title = data.get("title")

    manual_langs = sorted(l for l in (data.get("subtitles") or {})
                          if l != "live_chat")
    auto_langs = sorted(l for l in (data.get("automatic_captions") or {})
                         if l != "live_chat" and l not in manual_langs)

    def _entries(subs):
        out = {}
        if isinstance(subs, dict):
            for lang, lst in subs.items():
                if lang == "live_chat" or not isinstance(lst, list):
                    continue
                es = [{"url": e.get("url"),
                       "ext": (e.get("ext") or "").strip()}
                      for e in lst
                      if isinstance(e, dict) and e.get("url")]
                if es:
                    out[lang] = es
        return out

    return {
        "heights": sorted(heights, reverse=True) or None,
        "title": title.strip() if isinstance(title, str) and title.strip()
                else None,
        "audio_tracks": track_list,
        "audio_tracks_all": track_list + unlab_list,
        "audio_langs": [t["code"] for t in track_list],
        "audio_unlabeled": audio_unlabeled,
        "audio_dash_count": dash_audio,
        "dash_audio_formats": dash_audio_formats,
        "audio_mpd_urls": mpd_urls[:3],
        "sub_langs": manual_langs,
        "auto_sub_langs": auto_langs,
        "sub_entries": _entries(data.get("subtitles")),
        "auto_sub_entries": _entries(data.get("automatic_captions")),
    }


def _is_generic_note(note):
    """Бессмысленные пояснения формата (их yt-dlp сочиняет сам)?"""
    s = (note or "").strip().lower()
    if not s:
        return True
    if re.fullmatch(r"(?:audio|video)(?:, *(?:low|high|medium|hd))?", s):
        return True          # HLS: «Audio, low», «Audio»
    if re.fullmatch(r"dash (?:audio|video)(?:, .*)?", s):
        return True          # DASH: «DASH audio»
    if re.fullmatch(r"\d+[a-z]?", s):
        return True          # «128», «128k»
    return False


def _xml_local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""



def _mpd_tls_context():
    """Для MPD на Windows используем системную проверку цепочки."""
    if sys.platform != "win32":
        return None
    import truststore
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def _mpd_audio_sets(mpd_url, proxy=None, timeout=15):
    """Аудио-AdaptationSet-ы DASH-манифеста: [{label, reps: [{id, bw}]}].

    Один AdaptationSet — одна дорожка (озвучка); Representation-ы внутри
    набора — варианты ЕЁ качества (лестница битрейтов). У VK бывает
    манифест-лестница: один звук в 5 битрейтах без кодов языков —
    наивный «каждый формат = дорожка» склеил бы 5 копий одного звука.
    Возвращает [] и при отсутствии аудио, и при ошибке загрузки —
    вызывающий код сам решает, что делать (см. _refine_unlabeled_tracks).
    """
    try:
        # Не пишем URL целиком: в нём могут быть подпись и токены.
        host = urlparse.urlsplit(mpd_url).hostname or "?"
    except ValueError:
        host = "?"

    try:
        status, body, _ = http_fetch(
            mpd_url,
            proxy=proxy,
            timeout=timeout,
            max_bytes=4 * 1024 * 1024,
            headers={"Accept": "*/*"},
            tls_context=_mpd_tls_context(),
        )
    except Exception as exc:
        cause = exc.__cause__ or exc
        reason = getattr(cause, "reason", cause)

        if isinstance(reason, ssl.SSLCertVerificationError):
            code = getattr(reason, "verify_code", None)
            log_line(f"[mpd] TLS certificate verification failed host={host} verify_code={code}")
        elif isinstance(reason, ssl.SSLError):
            log_line(f"[mpd] TLS error host={host} type={type(reason).__name__}")
        else:
            log_line(f"[mpd] request failed host={host} type={type(reason).__name__}")
        return []

    if status != 200:
        log_line(f"[mpd] host={host} http_status={status}")
        return []

    if not body:
        log_line(f"[mpd] host={host} http_status=200 empty_body=True")
        return []

    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(body.decode("utf-8", "replace"))
    except ET.ParseError:
        log_line(f"[mpd] Invalid XML host={host} bytes={len(body)}")
        return []

    def _label_of(el):
        for ch in el:
            ln = _xml_local(ch.tag)
            if ln in ("Label", "Title") and ch.text and ch.text.strip():
                return ch.text.strip()
        return None

    def _is_audio(el):
        mime = (el.attrib.get("mimeType") or "").lower()
        return mime.startswith("audio") or el.attrib.get("contentType") == "audio"

    sets = []
    for aset in root.iter():
        if _xml_local(aset.tag) != "AdaptationSet":
            continue
        set_label = _label_of(aset)
        set_audio = _is_audio(aset)
        reps = []
        for rep in aset:
            if _xml_local(rep.tag) != "Representation":
                continue
            rid = rep.attrib.get("id")
            if not rid or not (set_audio or _is_audio(rep)):
                continue
            try:
                bw = int(rep.attrib.get("bandwidth") or 0)
            except ValueError:
                bw = 0
            reps.append({"id": rid, "bw": bw,
                         "label": _label_of(rep) or set_label})
        if reps:
            sets.append({"label": set_label, "reps": reps})

    named = sum(
        bool(s["label"] or any(r["label"] for r in s["reps"]))
        for s in sets
    )
    if not sets or named < len(sets):
        log_line(f"[mpd] host={host} http_status=200 audio_sets={len(sets)} named_sets={named}")

    return sets


def _mpd_audio_labels(mpd_url, proxy=None, timeout=15):
    """Названия аудио-дорожек из DASH-манифеста: {id представления: имя}."""
    labels = {}
    for s in _mpd_audio_sets(mpd_url, proxy=proxy, timeout=timeout):
        for rep in s["reps"]:
            lab = rep.get("label") or s.get("label")
            if lab:
                labels[rep["id"]] = lab
    return labels


def _refine_vk_tracks(info, proxy=None):
    """VK: делит озвучки по наборам DASH-манифеста, а не по коду языка.

    У части видео VK все русские озвучки помечены одним кодом «ru»:
    группировка по языку схлопывала их в одну дорожку, и из 9 озвучек
    в меню и в файл попадали 3. Читаем манифест и делим форматы
    dash_streams по AdaptationSet-ам: один набор — одна озвучка
    (название из <Label>, для скачивания — лучший формат набора,
    порядок — как в манифесте, то есть как в плеере VK).
    Возвращает True, если дорожки перестроены; False — манифест не
    получен, пусть работает прежняя схема (по кодам языков).
    """
    if not info:
        return False
    dash = info.get("dash_audio_formats") or []
    if not dash:
        return False
    mpds = []
    for f in dash:
        mu = f.get("mpd")
        if mu and mu not in mpds:
            mpds.append(mu)
    sets = []
    for mu in mpds:
        try:
            sets.extend(_mpd_audio_sets(mu, proxy=proxy))
        except Exception:
            pass
    if not sets:
        return False
    by_rid = {}
    for f in dash:
        rid = (f.get("fid") or "").rsplit("-", 1)[-1]
        by_rid.setdefault(rid, []).append(f)

    def _best(group):
        best, rank = None, -1.0
        for f in group:
            r = (1000 if (f.get("ext") or "").lower() == "m4a" else 0) \
                + float(f.get("tbr") or f.get("abr") or 0)
            if r > rank:
                best, rank = f, r
        return best

    covered = set()
    from_mpd = []
    for s in sets:
        group = []
        for rep in s["reps"]:
            covered.add(rep["id"])
            group.extend(by_rid.get(rep["id"]) or [])
        if not group:
            continue     # набора нет среди форматов yt-dlp
        best = _best(group)
        lab = s.get("label") or next(
            (r.get("label") for r in s["reps"] if r.get("label")), None)
        note = best.get("note") or ""
        langs = {f.get("lang") for f in group if f.get("lang")}
        from_mpd.append({
            "code": langs.pop() if len(langs) == 1 else None,
            "name": lab or (note if not _is_generic_note(note) else None),
            "fmt": best["fid"],
        })
    if not from_mpd:
        # манифест прочитан, но его наборы не совпали с форматами
        # yt-dlp — перестраивать нельзя, старая схема надёжнее
        return False
    # форматы, не покрытые манифестом (прямой запрос иногда видит
    # урезанный манифест) — не теряем: дорожкой без названия
    def _rid_key(rid):
        try:
            return (0, int(rid), rid)
        except ValueError:
            return (1, 0, rid)
    for rid in sorted(by_rid, key=_rid_key):
        if rid in covered:
            continue
        best = _best(by_rid[rid])
        note = best.get("note") or ""
        from_mpd.append({
            "code": best.get("lang"),
            "name": note if not _is_generic_note(note) else None,
            "fmt": best["fid"],
        })
    others = [t for t in (info.get("audio_tracks_all") or [])
              if not (t.get("fmt") or "").startswith("dash_streams")]
    info["audio_tracks_all"] = others + from_mpd
    # те же дорожки — в «языковых» полях (их читают меню и CLI-путь
    # --audio-lang); имена и fmt у всех потребителей согласованы
    labeled_new = [t for t in info["audio_tracks_all"] if t.get("code")]
    if labeled_new:
        info["audio_tracks"] = labeled_new
        info["audio_langs"] = [t["code"] for t in labeled_new]
    return True


def _refine_unlabeled_tracks(info, proxy=None):
    """Дорожки без кода языка уточняет структура манифеста.

    Для каждого манифеста: один AdaptationSet — одна дорожка (берём её
    лучший вариант), варианты качества той же дорожки — НЕ дорожки.
    Заодно дорожки получают названия из <Label> и порядок как в манифесте.
    Манифест не получен — оставляем как есть (каждый формат = дорожка).
    Дорожки, чьих наборов в манифесте не оказалось, тоже не теряем: наш
    прямой запрос иногда получает урезанный манифест (yt-dlp с cookies
    видел больше) — они остаются без названий, но доступны для выбора.
    """
    if not info:
        return
    tracks = info.get("audio_tracks_all") or []
    unl = [t for t in tracks if t.get("code") is None]
    if not unl:
        return
    by_mpd = {}
    for t in unl:
        mu = t.get("mpd")
        if mu:
            by_mpd.setdefault(mu, []).append(t)
    if not by_mpd:
        return
    new_unl = []
    for mu, group in by_mpd.items():
        try:
            sets = _mpd_audio_sets(mu, proxy=proxy)
        except Exception:
            sets = []
        if not sets:
            new_unl.extend(group)     # не поняли манифест — как есть
            continue
        reps_here = {}
        for t in group:
            reps_here[(t["fmt"] or "").rsplit("-", 1)[-1]] = t
        set_rep_ids = {rep["id"] for s in sets for rep in s["reps"]}
        refined = []
        refined_ids = set()
        for s in sets:
            hit = None
            for rep in sorted(s["reps"], key=lambda r: -(r["bw"] or 0)):
                if rep["id"] in reps_here:
                    hit = reps_here[rep["id"]]
                    break
            if hit is None or id(hit) in refined_ids:
                continue
            lab = s.get("label")
            if not lab:
                lab = next((r.get("label") for r in s["reps"] if r.get("label")), None)
            if lab and not hit.get("name"):
                hit["name"] = lab
            refined_ids.add(id(hit))
            refined.append(hit)
        # дорожки, чьих наборов наш запрос манифеста НЕ увидел, не теряем:
        # случается, что yt-dlp (со своими cookies и заголовками) получает
        # полный манифест, а наш прямой запрос — урезанный. Такая дорожка
        # останется без названия, но попадёт и в меню, и в файл
        for t in group:
            rid = (t["fmt"] or "").rsplit("-", 1)[-1]
            if id(t) not in refined_ids and rid not in set_rep_ids:
                refined.append(t)
        if refined:
            new_unl.extend(refined)
        else:
            new_unl.extend(group)     # странно, но лучше не потерять дорожки
    labeled = [t for t in tracks if t.get("code") is not None]
    info["audio_tracks_all"] = labeled + new_unl


def _attach_track_names(info, proxy=None):
    """Дописывает дорожкам настоящие названия из DASH-манифеста (если есть)."""
    if not info:
        return
    tracks = info.get("audio_tracks_all") or info.get("audio_tracks") or []
    if not tracks:
        return
    todo = [t for t in tracks if not t["name"] and t.get("code")]
    if not todo:
        return
    for mu in info.get("audio_mpd_urls") or []:
        try:
            labels = _mpd_audio_labels(mu, proxy=proxy)
        except Exception:
            labels = {}
        if not labels:
            continue
        for t in todo:
            if t["name"]:
                continue
            # id представления прячется в format_id: dash_streams-10022
            rid = (t["fmt"] or "").rsplit("-", 1)[-1]
            if rid in labels:
                t["name"] = labels[rid]
        if all(t["name"] for t in tracks):
            return


def _norm_track_name(name):
    """Название дорожки для сравнения: регистр, пунктуация и лишние
    пробелы не важны («Eng.Original» = «Eng. Original»)."""
    s = re.sub(r"[^\w\s]", " ", (name or "").lower())
    return re.sub(r"\s+", " ", s).strip()


def _dedup_track_codes(tracks):
    """Коды языков выбранных дорожек без повторов.

    7 русских озвучек VK — это 7 дорожек с одним кодом «ru»: фильтр
    language=ru в yt-dlp выбрал бы одну из них. Дорожки выбираются
    точными id (fmt), а коды годятся только одиночной дорожке.
    """
    out = []
    for t in tracks or []:
        c = t.get("code")
        if c and c not in out:
            out.append(c)
    return out


def _match_selected_tracks(sel_tracks, ep_tracks, sel_all=False):
    """Выбор пользователя (делался по одному эпизоду) -> дорожки другого.

    У VK дорожки не обязаны совпадать от серии к серии: где-то коды
    ru0…ru8, где-то все русские озвучки с одним кодом «ru», где-то
    кодов нет вовсе. Сопоставляем по названию (названия озвучек
    одинаковы во всех сериях сезона), запасной вариант — по коду;
    уже занятые дорожки не выбираем дважды.
    Возвращает (найденные дорожки эпизода, выбранные, но не найденные).
    """
    if sel_all:
        return list(ep_tracks or []), []
    picked, missed = [], []
    for s in sel_tracks or []:
        sn = _norm_track_name(s.get("name"))
        sc = (s.get("code") or "").strip().lower()
        hit = None
        if sn:
            for t in ep_tracks or []:
                if t in picked:
                    continue
                if sn == _norm_track_name(t.get("name")):
                    hit = t
                    break
        if hit is None and sc:
            for t in ep_tracks or []:
                if t in picked:
                    continue
                if (t.get("code") or "").strip().lower() == sc:
                    hit = t
                    break
        if hit is None:
            missed.append(s)
        else:
            picked.append(hit)
    return picked, missed


def _make_track_adapt(ytdlp, cookies_file, proxy, audio_sel, probed,
                      probe_url):
    """Функция «элемент -> дорожки этого эпизода» (для VK-плейлистов).

    У VK состав и коды дорожек меняются от серии к серии: где-то ru0…ru8,
    где-то дорожки вообще без кода — общий выбор по первой серии тогда
    молча проваливается в «одну основную». Поэтому перед скачиванием
    каждой серии пробуем её дорожки и пересобираем выбор (по коду и
    названию; названия озвучек во всех сериях сезона одинаковы).
    Возвращает замыкание для run_download(track_adapt=…).
    """

    def track_adapt(it):
        """{ids, langs, sel, tracks, info} или None (качать как раньше)."""
        if it.get("site") != "vk":
            return None
        expected = len(audio_sel["tracks"] or [])
        info = None
        if it["url"] == probe_url and probed:
            info = probed          # уже пробовали, когда показывали меню
        else:
            print("      [*] Озвучки серии: уточняю состав"
                  " (несколько секунд) ...")
            info = probe_media_info(ytdlp, it["url"],
                                    cookies_file=cookies_file, proxy=proxy)
        # проба не удалась или дорожек меньше, чем выбрал пользователь:
        # ответы VK бывают «плавающими» (манифест кэшируется по-разному) —
        # переспрашиваем один раз и берём более полный результат
        seen = len((info or {}).get("audio_tracks_all") or [])
        if info is None or (expected >= 2 and seen < expected):
            more = probe_media_info(ytdlp, it["url"],
                                    cookies_file=cookies_file, proxy=proxy)
            if more and (info is None
                         or len(more.get("audio_tracks_all") or []) > seen):
                log_line(
                    f"[probe] {it['url']}: повторная проба увидела дорожек больше "
                    f"({len(more['audio_tracks_all']):d} > {seen:d}) — беру её"
                )
                info = more
        if not info:
            print("      [!] Озвучки этой серии уточнить не удалось —"
                  " скачается основная дорожка.")
            return None
        ep_tracks = info.get("audio_tracks_all") or []
        picked, missed = _match_selected_tracks(
            audio_sel["tracks"], ep_tracks, audio_sel["all"])
        ids = [t["fmt"] for t in picked if t.get("fmt")]
        if len(picked) >= 2 and len(ids) != len(picked):
            ids = []               # не у всех дорожек есть формат
        if missed and not audio_sel["all"]:
            names = [t.get("name") or t.get("code") or "?" for t in missed]
            print(f"      [!] У этой серии нет озвучек: {', '.join(names)} — скачаются остальные.")
        if expected >= 2 and len(ep_tracks) < expected:
            # VK отдал не все дорожки (в плеере их может быть больше) —
            # честно предупреждаем, а в лог пишем содержимое манифестов:
            # по нему видно, что именно ограничил сервер
            print(
                f"      [!] У этой серии нашлось {len(ep_tracks):d} из {expected:d} "
                "выбранных озвучек — скачаются найденные."
            )
            print("      Если в плеере VK дорожек больше — пришлите"
                  " последний файл из папки logs рядом со скриптом.")
            for mu in info.get("audio_mpd_urls") or []:
                try:
                    sets = _mpd_audio_sets(mu, proxy=proxy)
                except Exception:
                    sets = []
                log_line(f"[probe]   манифест: {mu}")
                log_line(f"[probe]     аудио-наборов: {len(sets):d}")
                for s in sets:
                    lab = (s.get("label")
                           or next((r.get("label") for r in s["reps"]
                                    if r.get("label")), None) or "?")
                    log_line(f"[probe]     - {lab} (представления: {', '.join(r['id'] for r in s['reps'])})")
        langs = _dedup_track_codes(picked)
        return {"ids": ids or None, "langs": langs, "sel": picked,
                "tracks": ep_tracks, "info": info}

    return track_adapt


def _log_probe_result(url, data, info):
    """Протокол пробника в лог: что вообще видно у эпизода.

    Это главный инструмент разбора капризов VK: сколько дорожек увидел
    yt-dlp, с какими id и какими названиями. На экран не печатается.
    """
    if info is None:
        log_line(f"[probe] {url}: состав узнать не удалось")
        return
    log_line(f"[probe] {url}")
    log_line(f"[probe]   название: {info.get('title') or '?'}")
    if info.get("heights"):
        log_line(f"[probe]   качества: {', '.join(str(h) for h in info['heights'])}")
    tracks = info.get("audio_tracks_all") or []
    log_line(f"[probe]   дорожек: {len(tracks):d} (dash_streams-форматов аудио: {info.get('audio_dash_count')})")
    for t in tracks:
        log_line(f"[probe]     дорожка: code={t.get('code')} name={t.get('name')} fmt={t.get('fmt')}")
    if info.get("audio_unlabeled"):
        log_line(f"[probe]   аудио-форматов вне dash_streams (без кода): {info['audio_unlabeled']:d}")
    if data and isinstance(data.get("formats"), list):
        for f in data["formats"]:
            if not isinstance(f, dict) or f.get("acodec") in (None, "none"):
                continue
            if (f.get("format_id") or "").startswith("dash_streams"):
                continue          # уже перечислены выше
            log_line(
                f"[probe]     аудио: id={f.get('format_id')} "
                f"lang={f.get('language')} ext={f.get('ext')} "
                f"note={(f.get('format_note') or '')[:30]}"
            )
    if info.get("sub_langs") or info.get("auto_sub_langs"):
        log_line(
            f"[probe]   субтитры: {', '.join(info.get('sub_langs') or [])}"
            f"{' (авто: ' + ', '.join(info['auto_sub_langs']) + ')' if info.get('auto_sub_langs') else ''}"
        )


def probe_media_info(ytdlp, url, cookies_file=None, proxy=None, timeout=180,
                     want_tracks=True):
    """Один запрос yt-dlp -J: качества, название, озвучки и субтитры.

    Возвращает словарь (см. parse_probe_json) или None, если узнать не
    удалось: тогда меню качества покажет стандартный набор, а подписью
    останется ссылка. Название нужно одиночным видео «прочих сайтов»:
    вместо URL в прогрессе будет понятный заголовок.
    want_tracks=False — не ходить в DASH-манифест за названиями дорожек
    (достаточно для субтитров: экономит пару секунд на каждом эпизоде).
    """
    cmd = [ytdlp, "-J", "--no-playlist", "--no-warnings"]
    if cookies_file:
        cmd += ["--cookies", cookies_file]
    if proxy:
        cmd += ["--proxy", proxy]
    cmd.append(url)
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError) as e:
        log_line(f"[probe] {url}: yt-dlp -J не запустился ({e})")
        return None
    if r.returncode != 0:
        log_line(f"[probe] {url}: yt-dlp -J завершился с кодом {r.returncode}")
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        if err:
            log_line(f"[probe]   хвост ошибки: {err[-400:].replace(chr(10), ' | ')}")
        return None
    try:
        data = json.loads(r.stdout.decode("utf-8", "replace"))
    except Exception as e:
        log_line(f"[probe] {url}: ответ yt-dlp не разобран ({e})")
        return None
    info = parse_probe_json(data)
    if info is None:
        log_line(f"[probe] {url}: в ответе yt-dlp нет знакомых полей")
        return None
    if want_tracks:
        try:
            refined = _refine_vk_tracks(info, proxy=proxy)
        except Exception:
            refined = False
        if not refined:
            try:
                _refine_unlabeled_tracks(info, proxy=proxy)
            except Exception:
                pass
        try:
            _attach_track_names(info, proxy=proxy)
        except Exception:
            pass
    _log_probe_result(url, data, info)
    return info


# --- Субтитры: обход бага yt-dlp с «расширениями» VK -------------------------
# У ВК название дорожки субтитров («Ru AUTO») попадает в yt-dlp как расширение
# файла; yt-dlp отказывается скачивать: "The extracted extension ('ru.Ru AUTO')
# is unusual…". Обходим двумя способами:
#   1) --sub-format vtt/srt — просим брать дорожку с нормальным расширением
#      (у VK она всегда есть рядом: субтитры лежат и в DASH-манифесте);
#   2) если нормальных расширений нет — качаем субтитры сами, файлом рядом
#      с видео (имя совпадает с именем видео до буквы — плееры подхватывают).

def _sane_sub_ext(ext):
    """Похоже на настоящее расширение? ('vtt' — да, 'Ru AUTO' — нет)."""
    return bool(re.fullmatch(r"[a-z0-9]{1,5}", (ext or "").strip().lower()))


def _resolve_sub_plan(probed, subs):
    """Как качать выбранные субтитры. -> {langs, hint, self, entries}.

    hint — значение для --sub-format (подходящие расширения через '/'),
    self=True — скачивать самостоятельно (случай «только кривые дорожки»).
    entries — ссылки с пробника (для одиночного видео, чтобы не спрашивать
    второй раз).
    """
    plan = {"langs": list(subs or []), "hint": None, "self": False,
            "entries": None}
    if not probed or not subs:
        return plan
    manual = probed.get("sub_entries") or {}
    auto = probed.get("auto_sub_entries") or {}
    sane_exts = []
    entries = {}
    all_ok = True
    for lang in plan["langs"]:
        es = manual.get(lang) or auto.get(lang) or []
        entries[lang] = es
        good = [e for e in es if _sane_sub_ext(e["ext"])]
        for e in good:
            if e["ext"].lower() not in sane_exts:
                sane_exts.append(e["ext"].lower())
        if not good and es:
            all_ok = False      # только кривые дорожки — yt-dlp упадёт
    if sane_exts and all_ok:
        for extra in ("vtt", "srt"):
            if extra not in sane_exts:
                sane_exts.append(extra)
        plan["hint"] = "/".join(sane_exts)
    elif not all_ok:
        plan["self"] = True
        plan["entries"] = entries
    return plan


def _ytdlp_sanitize_title(s):
    """Порт sanitize_filename() из yt-dlp (новые правила, Windows-режим).

    Нужно, чтобы файл субтитров назывался ровно как видео, скачанное
    yt-dlp с --windows-filenames: запрещённые символы yt-dlp заменяет
    полноширинными аналогами (':' -> '：'), и имя надо воспроизвести
    до последнего символа — иначе плеер не подхватит сабы автоматически.
    """
    if not s:
        return ""
    bad = '"*:<>?|/\\'

    def replace_insane(char):
        if char == "\n":
            return "\0 "
        if char in bad:
            return {"/": "\u29f8", "\\": "\u29f9"}.get(
                char, chr(ord(char) + 0xfee0))
        if char == "?" or ord(char) < 32 or ord(char) == 127:
            return ""
        return char

    s = re.sub(r"[0-9]+(?::[0-9]+)+",
               lambda m: m.group(0).replace(":", "_"), s)
    result = "".join(map(replace_insane, s))
    result = re.sub(r"(\0.)(?:(?=\1)..)+", r"\1", result)
    strip_re = r"(?:\0.|[ _-])*"
    result = re.sub(f"^\\0.{strip_re}|{strip_re}\\0.$", "", result)
    # новые правила yt-dlp (is_id не задан): блок «if not is_id» НЕ выполняется
    return result.replace("\0", "") or "_"


def _windows_fname_component(name):
    """Последний штрих yt-dlp для Windows: точка/пробел в конце -> '#'."""
    return re.sub(r"[/<>:\"|\\?*]|[\s.]$", "#", name)


def _pick_sub_entry(entries):
    """Лучшая дорожка субтитров: с нормальным расширением, иначе первая."""
    good = [e for e in entries if _sane_sub_ext(e["ext"])]
    return (good or entries)[0]


def _save_subs_sidecar(item, base_dir, probed_item, langs, ffmpeg, proxy=None,
                       base_path=None):
    """Скачивает субтитры файлом рядом с видео. -> [(путь, язык)].

    Крайний случай VK: у выбранных языков нет ни одной дорожки с нормальным
    расширением, и yt-dlp падает. Ссылки берём из пробника (-J), файл
    называем как видео (конвертируем в srt при ffmpeg — его открывают все
    плееры и он подхватывается автоматически). base_path — готовый файл
    видео: субтитры называются точно по нему (иначе — по названию из
    пробника). Уже существующие файлы не перекачиваются, но попадают
    в результат.
    """
    saved = []
    title = (probed_item or {}).get("title")
    if base_path:
        base = os.path.splitext(base_path)[0]
    elif title:
        base = _windows_fname_component(_ytdlp_sanitize_title(title))
        if item.get("prefix"):
            base = f"{item['prefix']} - {base}"
    else:
        print("      [!] Субтитры: не удалось узнать название видео — "
              "пропускаю.")
        return saved
    manual = (probed_item or {}).get("sub_entries") or {}
    auto = (probed_item or {}).get("auto_sub_entries") or {}
    for lang in langs:
        es = manual.get(lang) or auto.get(lang) or []
        if not es:
            print(f"      [!] Субтитров {lang} у этого видео нет.")
            continue
        e = _pick_sub_entry(es)
        ext = e["ext"].lower() if _sane_sub_ext(e["ext"]) else "vtt"
        srt_path = os.path.join(base_dir, f"{base}.{lang}.srt")
        raw_path = os.path.join(base_dir, f"{base}.{lang}.{ext}")
        if os.path.exists(srt_path):
            saved.append((srt_path, lang))
            continue
        if os.path.exists(raw_path):
            saved.append((raw_path, lang))
            continue
        try:
            status, body, _ = http_fetch(
                e["url"], proxy=proxy, timeout=60,
                max_bytes=16 * 1024 * 1024, headers={"Accept": "*/*"})
        except Exception as err:
            print(f"      [!] Субтитры {lang}: не скачались ({err}).")
            continue
        if status != 200 or not body:
            print(f"      [!] Субтитры {lang}: сервер ответил {status}.")
            continue
        with open(raw_path, "wb") as fh:
            fh.write(body)
        if ffmpeg:
            try:
                r = subprocess.run(
                    [ffmpeg, "-y", "-loglevel", "error", "-i", raw_path,
                     srt_path], capture_output=True, timeout=120)
                if (r.returncode == 0 and os.path.exists(srt_path)
                        and os.path.getsize(srt_path) > 0):
                    os.remove(raw_path)
                    saved.append((srt_path, lang))
                    continue
            except Exception:
                pass
        saved.append((raw_path, lang))
    return saved


def _has_subtitle_stream(ffprobe, path):
    """Есть ли в файле дорожка субтитров (None — если не удалось узнать)."""
    if not ffprobe or not path or not os.path.isfile(path):
        return None
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "s",
             "-show_entries", "stream=index", "-of", "json", path],
            capture_output=True, timeout=120)
        if r.returncode == 0:
            return bool(json.loads(
                r.stdout.decode("utf-8", "replace") or "{}").get("streams"))
    except Exception:
        pass
    return None


def embed_subs_into_mp4(ffmpeg, mp4_path, subs):
    """Встраивает субтитры (.srt/.vtt) в готовый mp4 — как делает yt-dlp.

    subs — [(путь к файлу субтитров, язык)]. Видео и звук копируются без
    перекодирования (имена дорожек сохраняются), субтитры становятся
    дорожкой mov_text (стандарт mp4 — показывают VLC, «Кино и ТВ», MPC-BE,
    iPhone, Plex) с меткой языка; прежние субтитры заменяются — дублей
    не возникает. При любой ошибке файл остаётся нетронутым.
    """
    if (not ffmpeg or not mp4_path or not subs
            or not os.path.isfile(mp4_path)):
        return False
    args = [ffmpeg, "-y", "-loglevel", "error", "-i", mp4_path]
    for path, _lang in subs:
        if not os.path.isfile(path):
            return False
        args += ["-i", path]
    # те же ключи, что у yt-dlp: копируем всё, кроме прежних субтитров
    # (не дублируем), новые субтитры кодируем в mov_text
    args += ["-map", "0", "-dn", "-ignore_unknown",
             "-c", "copy", "-c:s", "mov_text", "-map", "-0:s"]
    for i, (_path, lang) in enumerate(subs):
        args += ["-map", f"{i + 1:d}:0"]
        args += [f"-metadata:s:s:{i:d}",
                 f"language={_track_lang3(lang) or lang or 'und'}"]
    base, ext = os.path.splitext(mp4_path)
    tmp = f"{base}.subs{ext or '.mp4'}"
    try:
        r = subprocess.run(args + [tmp], capture_output=True, timeout=1800)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False
    if (r.returncode != 0 or not os.path.isfile(tmp)
            or os.path.getsize(tmp) == 0):
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False
    try:
        os.replace(tmp, mp4_path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False
    return True


def _cleanup_sidecar_subs(mp4_path, langs=None):
    """Удаляет файлы субтитров рядом с видео (после встраивания в mp4)."""
    if not mp4_path:
        return
    base = os.path.splitext(mp4_path)[0]
    paths = []
    if langs and "all" not in langs:
        for lang in langs:
            paths += [f"{base}.{lang}.srt", f"{base}.{lang}.vtt"]
    else:
        for pat in (base + ".*.srt", base + ".*.vtt"):
            paths += glob.glob(pat)
    for p in paths:
        if os.path.isfile(p):
            try:
                os.remove(p)
            except OSError:
                pass


def _sidecar_subs_exist(mp4_path):
    """Лежит ли файл субтитров рядом с видео (кроме .part)."""
    if not mp4_path:
        return False
    base = os.path.splitext(mp4_path)[0]
    for pat in (base + ".*.srt", base + ".*.vtt"):
        if [p for p in glob.glob(pat) if not p.endswith(".part")]:
            return True
    return False


def _expected_video_path(base_dir, item, title):
    """Путь к уже скачанному файлу эпизода с ЭТИМ названием (или None).

    Имя воспроизводим так же, как его назвал yt-dlp (санитизация имён
    Windows): «02 - Название.mp4». Название берём из плейлиста (label =
    title у VK/Rutube) или из пробника — совпадение имени гарантирует,
    что файл именно этой серии, а не другого плейлиста с тем же номером.
    """
    base = _windows_fname_component(_ytdlp_sanitize_title(title or ""))
    if not base or base == "_":
        return None
    if item.get("prefix"):
        name = f"{item['prefix']} - {base}.mp4"
    else:
        name = base + ".mp4"
    p = os.path.join(base_dir, name)
    return p if os.path.isfile(p) else None


def _url_in_archive(url, archived):
    """Скачивали ли этот адрес раньше (по архиву downloaded.txt)?

    Строки архива — «<экстрактор> <id>»; достаточно вхождения id в ссылку
    (id VK «-123_456», uuid Rutube и id YouTube входят в свои URL).
    """
    if not url or not archived:
        return False
    for line in archived:
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[1] and parts[1] in url:
            return True
    return False


def _embed_self_subs(saved, events, subs_mode, ffmpeg):
    """Режим «субтитры качаю сам»: встроить скачанные .srt в mp4."""
    if (not saved or subs_mode not in ("embed", "both")
            or not ffmpeg or not (events or {}).get("file")):
        return
    mp4 = events["file"]
    if not os.path.isfile(mp4):
        return
    if embed_subs_into_mp4(ffmpeg, mp4, saved):
        print("      + субтитры встроены в mp4")
        if subs_mode == "embed":
            for path, _lang in saved:
                try:
                    os.remove(path)
                except OSError:
                    pass
    else:
        print("      [!] Встроить субтитры в mp4 не удалось — они лежат")
        print("          файлом .srt рядом с видео.")


# --- Имена дорожек внутри файла ----------------------------------------------
# yt-dlp склеивает несколько озвучек в один файл, но имён в контейнер не
# пишет: VLC и «Кино и ТВ» показывают «Дорожка 1», «Дорожка 2»… Прописываем
# их сами одним прогоном ffmpeg (-c copy, потоки не перекодируются):
#   language    — язык дорожки (mdhd в mp4);
#   title       — название (matroska/webm);
#   handler_name — название (mp4: его читают VLC, «Кино и ТВ», MPC-BE).

# языки дорожек VK — коды с номерами (ru0…ru8); базовый язык -> 3 буквы
_MP4_LANG3 = {
    "ru": "rus", "uk": "ukr", "en": "eng", "fr": "fra", "de": "ger",
    "es": "spa", "it": "ita", "pt": "por", "pl": "pol", "tr": "tur",
    "cs": "ces", "sk": "slk", "nl": "nld", "sv": "swe", "no": "nor",
    "da": "dan", "fi": "fin", "el": "ell", "hu": "hun", "ro": "ron",
    "bg": "bul", "sr": "srp", "hr": "hrv", "sl": "slv", "kk": "kaz",
    "be": "bel", "hy": "hye", "ka": "kat", "az": "aze", "uz": "uzb",
    "zh": "zho", "ja": "jpn", "ko": "kor", "hi": "hin", "ar": "ara",
    "he": "heb", "fa": "fas", "id": "ind", "vi": "vie", "th": "tha",
}


def _track_lang3(code):
    """Код дорожки ('ru', 'ru3', 'uk') -> 3 буквы для контейнера ('rus').

    Возвращает None, если код на язык не похож (в файл запишется 'und').
    """
    m = re.match(r"^([a-z]{2})(?:\d+)?$", (code or "").strip().lower())
    if not m:
        return None
    return _MP4_LANG3.get(m.group(1), m.group(1))


def tag_audio_tracks(ffmpeg, path, titles):
    """Прописывает имена/языки звуковых дорожек в готовом файле.

    titles — [(код_дорожки, название или None)] в ПОРЯДКЕ дорожек в файле.
    Копирует потоки во временный файл (-c copy — без перекодирования,
    секунды даже на большом фильме) и заменяет исходный; при любой ошибке
    файл остаётся нетронутым. Возвращает True при успехе.
    """
    if (not ffmpeg or not titles or not path
            or not os.path.isfile(path)
            or path.lower().endswith(".mp3")):
        return False
    args = [ffmpeg, "-y", "-loglevel", "error", "-i", path,
            "-map", "0", "-c", "copy"]
    have = False
    for i, (code, title) in enumerate(titles):
        lang = _track_lang3(code)
        if lang:
            args += [f"-metadata:s:a:{i:d}", f"language={lang}"]
            have = True
        if title:
            # пишем и title, и handler_name: mkv/webm читают title,
            # mp4 (VLC, «Кино и ТВ», MPC-BE) — handler_name
            args += [f"-metadata:s:a:{i:d}", f"title={title}",
                     f"-metadata:s:a:{i:d}", f"handler_name={title}"]
            have = True
    if not have:
        return False
    base, ext = os.path.splitext(path)
    tmp = f"{base}.tagged{ext or '.mp4'}"
    try:
        r = subprocess.run(args + [tmp], capture_output=True, timeout=1800)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False
    if (r.returncode != 0 or not os.path.isfile(tmp)
            or os.path.getsize(tmp) == 0):
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False
    try:
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False
    return True


def _audio_stream_count(ffprobe, path):
    """Сколько звуковых дорожек в файле (или None, если узнать не удалось)."""
    if not ffprobe or not os.path.isfile(path):
        return None
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=index", "-of", "json", path],
            capture_output=True, timeout=120)
        if r.returncode == 0:
            return len(json.loads(
                r.stdout.decode("utf-8", "replace") or "{}").get("streams")
                or [])
    except Exception:
        pass
    return None


def _picked_tracks(dl_fmts, sel_tracks, ep_tracks):
    """Дорожки, попавшие в файл, в их ПОРЯДКЕ внутри файла.

    dl_fmts — id форматов из строки yt-dlp «Downloading 1 format(s): …»;
    sel_tracks — выбранные дорожки эпизода; ep_tracks — все дорожки
    эпизода по пробнику (id формата -> дорожка с кодом и названием).
    Если порядок по id определить не удалось (пробника не было),
    берём порядок выбора. Возвращает (список, точность: порядок
    известен достоверно).
    """
    by_fmt = {}
    for t in (ep_tracks or []):
        if t.get("fmt"):
            by_fmt[t["fmt"]] = t
    picked = [by_fmt[f] for f in (dl_fmts or []) if f in by_fmt]
    if picked:
        return picked, True
    return [dict(t) for t in (sel_tracks or [])], False


def _tag_downloaded_audio(ffmpeg, ffprobe, events, sel_tracks, ep_tracks):
    """После успешного скачивания: подписать дорожки в файле.

    sel_tracks — выбранные дорожки ЭТОГО эпизода; ep_tracks — все его
    дорожки из пробника (None, если пробника не было). Порядок имён =
    порядок дорожек в файле: сначала по id скачанных форматов (точно),
    запасной вариант — порядок выбора.
    """
    if not (sel_tracks or ep_tracks):
        return
    path = (events or {}).get("file")
    if not path or not os.path.isfile(path):
        return
    count = _audio_stream_count(ffprobe, path)
    picked, exact = _picked_tracks((events or {}).get("fmts"),
                                   sel_tracks, ep_tracks)
    if (count is not None and len(sel_tracks or []) >= 2
            and count < len(sel_tracks)):
        # yt-dlp взял запасной вариант: выбранных дорожек у видео не
        # оказалось (или их меньше) — честно об этом говорим
        print(f"      [!] Звуковых дорожек в файле: {count:d} из {len(sel_tracks):d} выбранных.")
    if count is not None and count < len(picked):
        if count <= 1 and not exact:
            # в файле основная дорожка — какое из выбранных имён ей
            # подходит, неизвестно: лучше без имён, чем с неправильными
            return
        picked = picked[:count]
    if not picked:
        return
    titles = [(t.get("code"), t.get("name")) for t in picked]
    if not tag_audio_tracks(ffmpeg, path, titles):
        # файл цел, просто без имён — не пугаем сообщением об ошибке
        return
    named = [t for _, t in titles if t]
    if named:
        tail = ""
        if len(named) > 3:
            tail = f" и ещё {len(named) - 3:d}"
        print(f"      + названия дорожек в файле: {', '.join(named[:3])}{tail}")
    else:
        print("      + языки дорожек в файле прописаны")


def build_ytdlp_cmd(ytdlp, url, out_template, quality, ffmpeg_found,
                    cookies_file=None, archive=None, extra_args=None, proxy=None,
                    progress_template=PROGRESS_TMPL_ITEM, aria2c=None,
                    audio_langs=None, audio_ids=None, subs=None, sub_format=None,
                    subs_mode="embed"):
    """Собирает команду yt-dlp.

    audio_langs — список языков озвучек (см. build_format);
    audio_ids — точные id форматов дорожек (см. build_format): так
    выбираются дорожки эпизода без кодов языков (VK отдаёт ru0…ru8
    не всегда — id формата есть всегда);
    subs — список языков субтитров (или ["all"]);
    sub_format — предпочтительные расширения субтитров для --sub-format
    ('vtt/srt'): у VK «расширением» бывает название дорожки ('Ru AUTO'),
    и yt-dlp отказывается скачивать — так мы просим брать нормальную;
    subs_mode — как хранить субтитры: 'embed' — внутри mp4 (mov_text;
    внешние файлы после проверки удаляются), 'file' — только файлом
    .srt рядом с видео, 'both' — и то и другое. Без ffmpeg всегда
    'file' (vtt/srt рядом с видео).
    """
    cmd = [ytdlp]
    if cookies_file:
        cmd += ["--cookies", cookies_file]
    langs = [l for l in (audio_langs or []) if l]
    ids = [i for i in (_sane_format_id(x) for x in (audio_ids or [])) if i]
    if quality == "audio":
        cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "0"]
        if ids:
            # озвучка выбирается и при извлечении mp3
            cmd += ["-f", f"{ids[0]}/ba"]
        elif langs:
            # озвучка выбирается и при извлечении mp3
            l0 = langs[0]
            cmd += ["-f", f"ba[ext=m4a][language={l0}]/ba[language={l0}]/ba"]
    else:
        cmd += ["-f", build_format(quality, ffmpeg_found, None if ids else langs, ids)]
        # Совместимость: при равном разрешении и частоте кадров
        # предпочитаем H.264-видео и AAC-звук — такой mp4 открывается в
        # Windows 10/11 без расширений (кодеков AV1/VP9 там нет «из
        # коробки»). Разрешение и fps главнее кодека: 1440p/2160p с
        # YouTube остаются VP9/AV1 — H.264 там просто не существует.
        # Для извлечения звука в mp3 сортировку не включаем: источник
        # opus качественнее, а контейнер всё равно перекодируется.
        cmd += ["-S", "res,fps,vcodec:h264,acodec:aac"]
        if ffmpeg_found:
            # Итог склейки — всегда mp4 (и когда взяли VP9/AV1-видео или
            # не-m4a звук): файлы получаются одинаковыми и предсказуемыми.
            cmd += ["--merge-output-format", "mp4"]
            if len(ids) >= 2 or len(langs) >= 2:
                # несколько озвучек в одном файле: переключение в плеере
                cmd += ["--audio-multistreams"]
    if subs:
        # Ручные субтитры приоритетнее автосубтитров того же языка — yt-dlp
        # сам предпочитает ручные, поэтому оба флага безопасны вместе.
        # --write-subs нужен и для встраивания: без него yt-dlp не скачает
        # субтитры вовсе (а внешние файлы в режиме «внутри mp4» убираем
        # сами после проверки — см. _after_embed_cleanup).
        cmd += ["--write-subs", "--write-auto-subs",
                "--sub-langs", ",".join(subs)]
        if sub_format:
            # обход бага VK: «расширением» субтитров бывает название
            # дорожки ('Ru AUTO') — предпочитаем дорожки с нормальным
            cmd += ["--sub-format", sub_format]
        if ffmpeg_found:
            # .srt — самый совместимый формат внешних файлов
            cmd += ["--convert-subs", "srt"]
            if subs_mode in ("embed", "both"):
                # встраиваем в mp4 (mov_text — включает субтитры в плеере)
                cmd += ["--embed-subs"]
                if subs_mode == "embed":
                    # yt-dlp сам удалит внешние файлы субтитров после
                    # встраивания (без этого он оставляет их рядом)
                    cmd += ["--compat-opt", "no-keep-subs"]
    cmd += ["-i", "--no-overwrites", "--windows-filenames"]
    # HLS-видео (Rutube) состоит из сотен фрагментов: качаем их
    # параллельно — заметно быстрее, чем по одному.
    cmd += ["-N", "6"]
    # aria2c (если найден) тянет файлы несколькими соединениями — обходит
    # ограничение ВК на скорость одного соединения.
    if aria2c:
        cmd += [
            "--downloader", aria2c, "--downloader-args",
            "aria2c:-x 8 -s 8 -k 1M --file-allocation=none --console-log-level=warn"
        ]
    if progress_template:
        cmd += ["--progress-template", progress_template]
    if ffmpeg_found:
        fdir = os.path.dirname(ffmpeg_found)
        if fdir:
            cmd += ["--ffmpeg-location", fdir]
    if archive:
        cmd += ["--download-archive", archive]
    if proxy:
        cmd += ["--proxy", proxy]

    # VK иногда передаёт исходное имя загруженного файла как title,
    # например "test_video.mp4". Убираем расширение из title, чтобы
    # стандартный %(title)s.%(ext)s не дал имя "test_video.mp4.mp4".
    if site_of(url) == "vk":
        cmd += ["--replace-in-metadata", "title", r"(?i)\.(?:mp4|mkv|webm|mov|avi|m4v|wmv|flv|mpg|mpeg)$", ""]

    cmd += ["-o", out_template, url]
    if extra_args:
        cmd += extra_args
    return cmd


def parse_items(spec, total):
    """'all', '1-5,8' -> список индексов (0-based)."""
    if spec is None or spec.strip().lower() in ("all", "все", ""):
        return list(range(total))
    picked = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(\d+)\s*-\s*(\d+)$", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            lo, hi = min(a, b), max(a, b)
            picked.update(i - 1 for i in range(lo, hi + 1))
        elif part.isdigit():
            picked.add(int(part) - 1)
        else:
            raise ValueError(f"Не понимаю элемент: {part!r}")
    bad = [i + 1 for i in picked if i < 0 or i >= total]
    if bad:
        raise ValueError(f"Нет эпизодов с номерами: {', '.join(map(str, bad))} (всего {total:d})")
    return sorted(picked)


def _parse_track_answer(ans, tracks):
    """Ответ на вопрос об озвучке -> список ВЫБРАННЫХ дорожек (словари).

    Понимает номера и диапазоны (3 / 1,3 / 1-3), коды из списка (ru3),
    названия дорожек («ru dubbed») и их сочетания; при опечатке печатает
    предупреждение и возвращает [] (скачается основная дорожка).
    """
    picked = []
    ok = True

    def _add(t):
        if t not in picked:
            picked.append(t)

    for part in ans.split(","):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(\d+)\s*-\s*(\d+)$", part)
        nums = None
        if m:
            lo, hi = sorted((int(m.group(1)), int(m.group(2))))
            nums = list(range(lo, hi + 1))
        elif part.isdigit():
            nums = [int(part)]
        else:
            p = _norm_track_name(part)
            hit = next((t for t in tracks
                        if p == (t.get("code") or "").lower()
                        or p == _norm_track_name(t.get("name"))), None)
            if hit:
                _add(hit)
            else:
                ok = False
            continue
        for n in nums:
            if 1 <= n <= len(tracks):
                _add(tracks[n - 1])
            else:
                ok = False
    if not ok:
        print(f"  [!] Не понял «{ans}» — беру основную дорожку.")
        return []
    return picked

# ------------------------------------------------------------- АНАЛИЗ --------

def analyze_url(url, site, jar, token, ytdlp, proxy=None):
    """Разбирает одну ссылку. Возвращает словарь-источник:
       {site, url, kind, items:[{url,label,prefix,site,src}], method, title,
        fast_url}  (items пуст, если получить список не удалось)
    """
    src = {"site": site, "url": url, "items": [], "method": None,
           "title": None, "kind": None, "fast_url": None}

    if site == "vk":
        kind = detect_vk_url(url)
        if kind[0] == "playlist":
            src["kind"] = "playlist"
            oid, album_id = kind[1], kind[2]
            season = parse_vk_season(url)
            # 1) VK Видео API — путь самого сайта (web-токен -> анонимный)
            videos, method = try_webapi_strategy(oid, album_id, jar,
                                                 proxy=proxy)
            if videos:
                src["method"] = method
            # 2) пользовательский --token (api.vk.com)
            if not videos:
                videos = try_api_strategy(oid, album_id, token, proxy=proxy)
                if videos:
                    src["method"] = "VK API (по токену)"
            # 3) разбор HTML-страницы (последний шанс для публичных)
            if not videos:
                videos, method, title = try_page_strategy(oid, album_id, jar,
                                                          proxy=proxy)
                if videos:
                    src["method"], src["title"] = method, title
            # сезон из ссылки (.../season_1): фильтруем по названиям
            if videos and season:
                total_all = len(videos)
                videos = filter_by_season(videos, season)
                if len(videos) < total_all:
                    print(f"  [i] Сезон {season:d}: {len(videos):d} из {total_all:d} видео альбома")
                else:
                    print(
                        f"  [!] Эпизодов «{season:d} сезон» в названиях не нашёл — "
                        f"беру все видео альбома ({total_all:d})"
                    )
            if videos:
                # название плейлиста добудем со страницы (не критично)
                if not src["title"]:
                    try:
                        s, body, _f = http_fetch(
                            f"https://vkvideo.ru/playlist/{oid}_{album_id}",
                            cookie_header=jar.header_for_vk("vkvideo.ru"),
                            proxy=proxy)
                        if s == 200:
                            src["title"] = extract_page_title(
                                body.decode("utf-8", "replace"))
                    except HttpError:
                        pass
                pad = max(2, len(str(len(videos))))
                for i, (owner, vid, t) in enumerate(videos, 1):
                    src["items"].append({
                        "url": f"https://vkvideo.ru/video{owner}_{vid}",
                        "label": t or (f"видео {owner}_{vid}"),
                        "prefix": f"{i:0{pad}d}",
                        "site": "vk", "src": src,
                    })
        elif kind[0] == "video":
            src["kind"] = "video"
            owner, vid = kind[1], kind[2]
            video_url = f"https://vkvideo.ru/video{owner}_{vid}"

            print("  [*] Получаю название видео через yt-dlp ...")

            # Получаем настоящее название до вывода списка [2/4].
            # Дополнительные запросы к MPD для уточнения названий
            # аудиодорожек здесь не нужны.
            info = probe_media_info(
                ytdlp,
                video_url,
                cookies_file=MERGED_COOKIES if len(jar) and os.path.isfile(MERGED_COOKIES) else None,
                proxy=proxy,
                want_tracks=False,
            )
            title = (info or {}).get("title")

            # Если yt-dlp не получил название, пробуем HTML.
            # Общие заголовки сайта не считаем названием ролика.
            generic_titles = {
                "vk видео",
                "vk видео — смотреть онлайн",
                "vk видео — смотреть онлайн бесплатно",
            }

            if not title:
                for host in ("vkvideo.ru", "vk.com"):
                    try:
                        status, body, _ = http_fetch(
                            f"https://{host}/video{owner}_{vid}",
                            cookie_header=jar.header_for_vk(host),
                            proxy=proxy,
                        )
                    except HttpError:
                        continue

                    if status != 200:
                        continue

                    candidate = extract_page_title(body.decode("utf-8", "replace"))
                    candidate = (candidate or "").strip()

                    if candidate and candidate.casefold() not in generic_titles:
                        title = candidate
                        break

            if not title:
                print("  [!] Название видео получить не удалось — временно показываю его ID.")

            src["title"] = title
            src["items"].append({
                "url": video_url,
                "label": title or f"видео {owner}_{vid}",
                "prefix": episode_prefix_from_title(title),
                "site": "vk",
                "src": src,
            })
            src["method"] = "одиночное видео"
        else:
            print("  [!] Ссылку ВК не распознал (нужен playlist/... или video...)")
        return src

    if site == "rutube":
        try:
            entries, title = rutube_enumerate(url, ytdlp)
        except RuntimeError as e:
            print(f"  [!] Rutube: {e}")
            return src
        if len(entries) == 1 and title and "/plst/" not in url:
            # одиночное видео
            src["kind"] = "video"
            u, t = entries[0]
            src["items"].append({"url": u, "label": t or url,
                                 "prefix": episode_prefix_from_title(t),
                                 "site": "rutube", "src": src})
            src["method"] = "одиночное видео"
            src["title"] = title
            return src
        src["kind"] = "playlist"
        pad = max(2, len(str(len(entries))))
        for i, (u, t) in enumerate(entries, 1):
            src["items"].append({"url": u, "label": t,
                                 "prefix": f"{i:0{pad}d}",
                                 "site": "rutube", "src": src})
        src["method"] = "yt-dlp flat-playlist"
        src["title"] = title
        src["fast_url"] = url   # можно качать одной командой
        return src

    # прочий сайт: отдаём yt-dlp как есть
    src["kind"] = "video"
    src["items"].append({"url": url, "label": url, "prefix": None,
                         "site": "site", "src": src})
    src["method"] = "напрямую через yt-dlp"
    return src

# ---------------------------------------------------------- СКАЧИВАНИЕ -------
ARCHIVE_FILE = os.path.join(PROJECT_ROOT, "downloaded.txt")
# Cookies — в отдельной папке cookies/ рядом со скриптом: всё секретное
# (экспорты и merged_cookies.txt) лежит в одном месте, и .gitignore
# закрывает папку целиком. Cookies рядом со скриптом тоже находятся
# (см. discover_cookie_files) — старые файлы продолжают работать.
COOKIES_DIR = os.path.join(PROJECT_ROOT, "cookies")
MERGED_COOKIES = os.path.join(COOKIES_DIR, "merged_cookies.txt")
# Скачанное по умолчанию раскладываем по подпапкам одного базового
# каталога: downloads/youtube, .../vk, .../rutube, .../unknown_sites
DOWNLOADS_DIR = os.path.join(PROJECT_ROOT, "downloads")
SITE_SUBDIRS = {"vk": "vk", "rutube": "rutube", "youtube": "youtube",
                "site": "unknown_sites"}


def run_download(items, indices, base_dir, quality, cookies_file,
                 ytdlp, ffmpeg, extra_args=None, proxy=None, fast_url=None,
                 fast_title=None, aria2c=None, audio_langs=None, subs=None,
                 sub_plan=None, sub_self_entries=None, probe_subs=None,
                 audio_tracks=None, ffprobe=None, track_adapt=None,
                 audio_ids=None, audio_sel_tracks=None, subs_mode="embed"):
    """Скачивает выбранные элементы. Возвращает код завершения.

    sub_plan — план субтитров от _resolve_sub_plan (hint для --sub-format
    или признак «качать самому»); sub_self_entries — данные пробника для
    одиночного видео; probe_subs — функция «элемент -> пробник» для
    самостоятельного скачивания субтитров в плейлисте; audio_tracks —
    дорожки из пробника (для записи имён в файл), ffprobe — путь к ffprobe;
    track_adapt — функция «элемент -> дорожки этого эпизода» (VK: состав
    дорожек меняется от серии к серии, поэтому перед каждой серией
    уточняем её дорожки и пересобираем выбор — см. main); audio_ids —
    точные id форматов дорожек для одиночного видео без кодов языков;
    audio_sel_tracks — выбранные дорожки (коды+названия) для тегов;
    subs_mode — хранение субтитров: 'embed' | 'file' | 'both'. Если файл
    эпизода уже скачан (архив/одноимённый mp4), субтитры добавляются
    в готовый файл без скачивания видео.
    """
    if not os.path.isdir(base_dir):
        os.makedirs(base_dir, exist_ok=True)

    plan = sub_plan or {}
    # «ручной» режим субтитров: yt-dlp про них не просим вообще
    yt_subs = None if plan.get("self") else subs
    sub_hint = plan.get("hint")

    ok = fail = 0
    selected = [items[i] for i in indices]
    last_events = {"flags": [], "file": None, "fmts": None}

    # уже скачанные эпизоды (downloaded.txt): yt-dlp их пропустит —
    # пробник дорожек для них не нужен, перезапуски не теряют времени
    archived = set()
    try:
        with open(ARCHIVE_FILE, "r", encoding="utf-8", errors="replace") as fh:
            archived = {ln.strip() for ln in fh if ln.strip()}
    except OSError:
        pass

    def _vk_archived(url):
        m = re.search(r"video(-?\d+)_(\d+)", url or "")
        return bool(m) and (f"vk {m.group(1)}_{m.group(2)}") in archived

    def call(cmd, label, label_from_line=False):
        nonlocal last_events
        last_events = {"flags": [], "file": None, "fmts": None}
        rc, already = run_ytdlp_streaming(cmd, label, label_from_line,
                                          events=last_events)
        if rc == 0:
            return "ok"
        if rc == "fail":
            return "fail"
        print(f"[!] yt-dlp завершился с кодом {rc}")
        return "fail"

    def self_subs(it, info=None):
        """Субтитры руками: ссылки из пробника, файл рядом с видео."""
        langs = plan.get("langs") or []
        if not langs:
            return []
        probed_item = info or sub_self_entries
        if probed_item is None and probe_subs is not None:
            print("      [i] Субтитры: уточняю ссылки (несколько секунд) ...")
            try:
                probed_item = probe_subs(it)
            except Exception:
                probed_item = None
        if not probed_item:
            print("      [!] Субтитры: не удалось узнать ссылки — пропускаю.")
            return []
        saved = _save_subs_sidecar(it, base_dir, probed_item, langs,
                                   ffmpeg, proxy=proxy)
        for path, _lang in saved:
            print(f"      + субтитры: {os.path.basename(path)}")
        return saved

    def retrofit_subs(it):
        """Файл этой серии уже скачан — добавить субтитры без видео.

        Возвращает True, если файл найден и субтитры обработаны (встроены
        в mp4 / сохранены рядом / у серии их нет) — тогда yt-dlp можно
        не запускать. False — файла нет, идём обычным путём.

        Файл ищем по ТОЧНОМУ имени «NN - Название.mp4» (label плейлиста
        совпадает с title серии у VK/Rutube). Если имя не сошлось —
        по архиву: серия в downloaded.txt и в папке ровно один файл
        с этим номером (файлы того же номера от другого плейлиста делают
        поиск неоднозначным — тогда остаёмся на обычном пути).
        """
        if not subs:
            return False
        mp4 = _expected_video_path(base_dir, it, it.get("label"))
        if not mp4 and not it.get("prefix"):
            # одиночное видео: имя по названию из пробника
            info0 = sub_self_entries
            if info0 is None and glob.glob(
                    os.path.join(base_dir, "*.mp4")):
                try:
                    info0 = probe_media_info(
                        ytdlp, it["url"],
                        cookies_file=(cookies_file
                                      if it["site"] == "vk" else None),
                        proxy=proxy, want_tracks=False)
                except Exception:
                    info0 = None
            if info0:
                mp4 = _expected_video_path(base_dir, it, info0.get("title"))
        if (not mp4 and it.get("prefix")
                and _url_in_archive(it["url"], archived)):
            hits = [p for p in glob.glob(
                        os.path.join(base_dir, f"{it['prefix']} - *.mp4"))
                    if not p.endswith(".part")]
            if len(hits) == 1:
                mp4 = hits[0]
        if not mp4:
            return False
        langs = plan.get("langs") or list(subs or [])
        want_embed = subs_mode in ("embed", "both") and ffmpeg
        already = _has_subtitle_stream(ffprobe, mp4) if want_embed else None
        if already and subs_mode == "embed":
            # уже встроены прошлым запуском — быстро пропускаем
            print("      [i] файл уже скачан, субтитры уже внутри")
            _cleanup_sidecar_subs(mp4, langs)
            return True
        if already and subs_mode == "both" and _sidecar_subs_exist(mp4):
            print("      [i] файл уже скачан, субтитры уже внутри и рядом")
            return True
        print("      [*] файл уже скачан — добавляю субтитры (несколько секунд) ...")
        info = sub_self_entries
        if info is None:
            try:
                info = probe_media_info(
                    ytdlp, it["url"],
                    cookies_file=cookies_file if it["site"] == "vk" else None,
                    proxy=proxy, want_tracks=False
                )
            except Exception:
                info = None
        if not info:
            print("      [!] Не удалось узнать субтитры этой серии —")
            print("          файл видео уже скачан, пропускаю.")
            return True
        if "all" in langs:
            # «все» раскрываем в конкретные языки этой серии
            have = list(info.get("sub_langs") or [])
            have += [l for l in (info.get("auto_sub_langs") or [])
                     if l not in have]
            if not have:
                print("      [i] субтитров у этой серии нет")
                return True
            langs = have
        saved = _save_subs_sidecar(it, base_dir, info, langs, ffmpeg,
                                   proxy=proxy, base_path=mp4)
        if not saved:
            if not already:
                print("      [i] субтитров у этой серии нет")
            return True
        if want_embed and not already:
            if embed_subs_into_mp4(ffmpeg, mp4, saved):
                if subs_mode == "embed":
                    print("      + субтитры встроены в уже скачанный файл")
                    for path, _lang in saved:
                        try:
                            os.remove(path)
                        except OSError:
                            pass
                else:
                    print("      + субтитры встроены в файл и сохранены рядом")
                saved = []
            else:
                print("      [!] Встроить субтитры не удалось — они лежат файлом .srt рядом с видео.")
        if saved:
            for path, _lang in saved:
                print(f"      + субтитры: {os.path.basename(path)}")
        return True

    # Быстрый путь: rutube-плейлист целиком одной командой (как в консоли).
    # Он не подходит, только если субтитры качаем руками (нужны ссылки
    # каждого эпизода) — тогда идём обычным циклом. Ещё случай: субтитры
    # requested, а часть серий уже скачана — yt-dlp пропустил бы их
    # (архив/одноимённый файл), и субтитры не добавились; идём обычным
    # циклом, retrofit добавит субтитры точечно.
    subs_skip_fast = False
    if yt_subs:
        for it in selected:
            if (_url_in_archive(it["url"], archived)
                    or _expected_video_path(base_dir, it, it.get("label"))):
                subs_skip_fast = True
                break
    if (fast_url and len(selected) > 1 and not plan.get("self")
            and not subs_skip_fast):
        template = os.path.join(
            base_dir, "%(playlist_index)02d - %(title)s.%(ext)s")
        cmd = build_ytdlp_cmd(ytdlp, fast_url, template, quality, ffmpeg,
                              archive=ARCHIVE_FILE, extra_args=extra_args,
                              proxy=proxy,
                              progress_template=PROGRESS_TMPL_PLAYLIST,
                              aria2c=aria2c, audio_langs=audio_langs,
                              subs=yt_subs, sub_format=sub_hint,
                              subs_mode=subs_mode)
        print()
        print("=" * 70)
        if fast_title:
            print(f"[>] Скачиваю плейлист целиком: «{fast_title}» ({len(selected):d} видео)")
        else:
            print(f"[>] Скачиваю плейлист целиком ({len(selected):d} видео)")
        print("=" * 70)
        try:
            if call(cmd, short_label(fast_title) if fast_title else "плейлист",
                    label_from_line=True) == "ok":
                ok = len(selected)
            else:
                fail = 1
        except KeyboardInterrupt:
            print(f"\nИтог (частичный): скачано {ok}, ошибок {fail}.")
            return 130
        print()
        print(f"Итог: скачано {ok}, ошибок {fail}.")
        return 0 if fail == 0 else 1

    for k, it in enumerate(selected, 1):
        if it.get("prefix"):
            template = os.path.join(base_dir, f"{it['prefix']} - %(title)s.%(ext)s")
        else:
            template = os.path.join(base_dir, "%(title)s.%(ext)s")

        print()
        print("-" * 70)
        print(f"  [{k:d}/{len(selected):d}] {it['label']}")
        print(f"  → папка: {base_dir}")
        print("-" * 70)
        try:
            # файл этой серии уже скачан? добавляем субтитры без видео
            if retrofit_subs(it):
                ok += 1
                continue
            # дорожки этого эпизода: у VK они меняются от серии к серии
            # (коды ru0…ru8 есть не везде, состав бывает другой) —
            # уточняем перед скачиванием; для уже скачанных не надо
            adapted = None
            if track_adapt is not None and not _vk_archived(it["url"]):
                try:
                    adapted = track_adapt(it)
                except Exception:
                    adapted = None
            if adapted:
                ep_ids = adapted.get("ids")
                ep_langs = adapted.get("langs")
                ep_sel = adapted.get("sel") or []
                ep_tracks = adapted.get("tracks")
                ep_info = adapted.get("info")
            else:
                ep_ids = audio_ids
                ep_langs = audio_langs
                ep_sel = ([{"code": t.get("code"), "name": t.get("name")}
                           for t in (audio_sel_tracks or [])]
                          if audio_sel_tracks is not None else
                          [{"code": c, "name": None}
                           for c in (audio_langs or [])])
                ep_tracks = audio_tracks
                ep_info = None

            def build(subs_on):
                return build_ytdlp_cmd(
                    ytdlp, it["url"], template, quality, ffmpeg,
                    cookies_file=cookies_file if it["site"] == "vk" else None,
                    archive=ARCHIVE_FILE, extra_args=extra_args, proxy=proxy,
                    aria2c=aria2c,
                    audio_langs=None if ep_ids else ep_langs,
                    audio_ids=ep_ids,
                    subs=subs_on, sub_format=sub_hint, subs_mode=subs_mode)

            status = call(build(yt_subs), f"[{k:d}/{len(selected):d}] {short_label(it['label'])}")
            if (status != "ok" and yt_subs and "unsafe_ext" in last_events["flags"]):
                # баг yt-dlp + VK: «расширением» субтитров стало название
                # дорожки — видео не скачалось. Повторяем без субтитров.
                print("  [!] yt-dlp не принял субтитры этого видео (ошибка")
                print("      «unusual extension» — известный баг VK) — "
                      "качаю без субтитров.")
                status = call(build(None), f"[{k:d}/{len(selected):d}] {short_label(it['label'])}")
            if status == "ok":
                ok += 1
                saved_subs = []
                if plan.get("self"):
                    saved_subs = self_subs(it, ep_info)
                if saved_subs:
                    _embed_self_subs(saved_subs, last_events, subs_mode, ffmpeg)
                if (ep_sel or ep_tracks) and ffmpeg:
                    # имена дорожек — в сам файл: VLC и «Кино и ТВ»
                    # показывают их вместо «Дорожка 1»
                    _tag_downloaded_audio(ffmpeg, ffprobe, last_events, ep_sel, ep_tracks)
            else:
                fail += 1
        except KeyboardInterrupt:
            print(f"\nИтог (частичный): скачано {ok}, ошибок {fail}.")
            return 130
    print()
    print(f"Итог: скачано {ok}, ошибок {fail}.")
    return 0 if fail == 0 else 1

# --------------------------------------------------------------- МЕНЮ --------
def main():
    global UA

    ap = argparse.ArgumentParser(
        description="Скачивание видео и плейлистов: VK Видео, Youtube, Rutube и др. (yt-dlp)",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
    )
    ap.add_argument("urls", nargs="*",
                    help="ссылки (VK / Rutube / другие сайты; можно несколько)")
    ap.add_argument("--cookies", nargs="+", default=None,
                    help="файлы cookies.txt (Netscape); по умолчанию ищутся автоматически")
    ap.add_argument("--dest", default=None, help="папка для скачивания")
    ap.add_argument("--items", default=None, help="какие эпизоды: all или '1-5,8,12'")
    ap.add_argument("--quality", default=None,
                    choices=list(QUALITY_MAP.keys()),
                    help="качество: best/2160/1440/1080/720/480/360/240/144/audio")
    ap.add_argument("--token", default=None,
                    help="access_token VK API (надёжный способ получения списка)")
    ap.add_argument("--list-only", action="store_true",
                    help="только показать список, не качать")
    ap.add_argument("--yes", "-y", action="store_true",
                    help="не задавать вопросов (всё/лучшее качество)")
    ap.add_argument("--proxy", default=None, help="прокси, напр. socks5://127.0.0.1:1080")
    ap.add_argument("--audio-lang", default=None, metavar="ЯЗЫК",
                    help="озвучка (аудио-дорожка): код языка из меню (ru,"
                         " ru3), несколько через запятую (ru,en — склеятся"
                         " в один файл) или all (все найденные; в VK-плей"
                         "листах состав дорожек уточняется для каждой серии)")
    ap.add_argument("--subs", default=None, metavar="ЯЗЫКИ",
                    help="субтитры: языки через запятую (ru,en), all или"
                         " none; способ хранения — --subs-mode")
    ap.add_argument("--subs-mode", dest="subs_mode", default=None,
                    choices=("embed", "file", "both"),
                    help="как хранить субтитры: embed — внутри mp4"
                         " (по умолчанию), file — файлом .srt рядом"
                         " с видео, both — и то и другое")
    ap.add_argument("--ytdlp-args", default=None,
                    help='доп. аргументы yt-dlp, напр. "--embed-thumbnail"')
    update_mode = ap.add_mutually_exclusive_group()
    update_mode.add_argument(
        "--check-update", action="store_true",
        help="проверить обновление приложения и выйти",
    )
    update_mode.add_argument(
        "--no-update-check", action="store_true",
        help="не проверять обновления приложения при этом запуске",
    )
    args = ap.parse_args()

    if args.check_update:
        tag, error = check_app_update()

        if error:
            print(f"[!] Не удалось проверить обновления: {error}")
            return 1

        if tag:
            print(f"Доступна новая версия Video_Downloader {tag}: {UPDATE_URL}")
        else:
            print("Новой версии нет.")
        return 0

    allow_install = bool(
        not args.yes
        and not args.list_only
        and os.environ.get("TEST_MODE") != "1"
    )

    update_result = None
    if allow_install and not args.no_update_check:
        update_result = start_app_update_check()

    tools = ensure_dependencies(allow_install=allow_install)
    show_app_update_result(update_result)

    ytdlp = tools.get("yt-dlp.exe")
    ffmpeg = tools.get("ffmpeg.exe")
    ffprobe = tools.get("ffprobe.exe")
    aria2c = tools.get("aria2c.exe")

    if _USER_AGENT_NOTE:
        print(f"[i] User-Agent из user_agent.txt: {_USER_AGENT_NOTE[:80]}")
    if not ytdlp:
        print("[!] yt-dlp не установлен. Без него скачать видео нельзя.")
        return 1

    print(f"yt-dlp: {ytdlp}")
    if ffmpeg:
        print(f"ffmpeg: {ffmpeg}")
        if not ffprobe:
            print("          [i] ffprobe не найден рядом — положите ffprobe.exe")
            print("              в ту же папку (метаданные, mp3-обложки, FixupM3u8)")
    else:
        print("ffmpeg: не найден (не обязателен, но желателен)")
        if find_ffmpeg_next_to_script():
            print("          [i] Вижу ffmpeg.exe рядом со скриптом: теперь ffmpeg")
            print(f"              ищется в third-party/apps/ и папке «{FFMPEG_DIRNAME}».")
            print("              Переложите ffmpeg.exe, ffprobe.exe и dll")
            print("              из архива — и всё заработает.")
        else:
            print("          [i] Положите его в third-party/apps/ffmpeg/ (или")
            print(f"              в папку «{FFMPEG_DIRNAME}» рядом со скриптом): ffmpeg.exe +")
            print("              ffprobe.exe + dll из архива")

    # --- ссылки ---
    if not args.urls:
        raw = ask("\nСсылка на видео или плейлист (VK / Rutube / другой сайт; можно несколько через пробел): ")
        args.urls = [u for u in re.split(r"[\s,]+", raw) if u]
    if not args.urls:
        print("[!] Ссылка не указана.")
        return 1
    for u in args.urls:
        log_line(f"[ссылка] {u}")

    # --- cookies (нужны для VK) ---
    jar = CookieJar()
    cookies_file = None
    if any(site_of(u) == "vk" for u in args.urls):
        files = args.cookies or discover_cookie_files()
        if not files:
            print()
            print("[!] Cookies не найдены — качаю без авторизации.")
            print("    Часть видео может не скачаться. Экспортируйте cookies.txt")
            print("    расширением «Get cookies.txt LOCALLY» со страницы")
            print("    vkvideo.ru (где вы залогинены) и положите файл рядом")
            print("    со скриптом; можно добавить и cookies с vk.com, войдя")
            print("    там отдельно — у ВК теперь своя сессия на каждый домен.")
        else:
            print()
            print("[i] Найдены файлы cookies:")
            for p in files:
                print(f"      - {p}")
            for p in files:
                try:
                    jar.add_file(p)
                    print(f"[i] Cookies загружены: {os.path.basename(p)} (всего уникальных: {len(jar):d})")
                except OSError as e:
                    print(f"[!] Не удалось прочитать cookies {p}: {e}")
            if len(jar):
                try:
                    jar.merge_into(MERGED_COOKIES)
                    print(
                        f"[i] Cookies объединены: {MERGED_COOKIES} ({len(jar):d} шт.) — формат проверен на корректность"
                    )
                    cookies_file = MERGED_COOKIES
                except OSError as e:
                    print(f"[!] Не удалось записать объединённые cookies: {e}")

    # --- [1/4] анализ ---
    print()
    print(f"[1/4] Анализирую ссылки: {len(args.urls):d} шт.")
    sources = []
    for u in args.urls:
        if len(args.urls) > 1:
            print(f"--- {u}")
        src = analyze_url(u, site_of(u), jar, args.token, ytdlp, proxy=args.proxy)
        sources.append(src)

    items = []
    for src in sources:
        items.extend(src["items"])

    if not items:
        print()
        print("[!] Список видео получить не удалось.")
        if any(s["site"] == "vk" for s in sources):
            print()
            report_vk_auth_cookies(jar)
            print()
            print("    Что попробовать по очереди:")
            print("    1) Заново экспортировать cookies расширением")
            print("       «Get cookies.txt LOCALLY» со страницы vkvideo.ru,")
            print("       где вы залогинены, и положить файл рядом со скриптом")
            print("       (в vk.com заходить не нужно: он редиректит на vk.ru).")
            print("    2) Создать рядом со скриптом файл user_agent.txt со")
            print("       строкой вашего браузера (101ip.ru/user-agent) — ВК сверяет")
            print("       User-Agent с сессией.")
            print("    3) Запуск с --token ТОКЕН (VK API) — живёт около суток.")
            print("    4) Ручной режим ниже: открыть плейлист в браузере и")
            print("       скопировать ссылки на нужные эпизоды.")
            videos = manual_paste_strategy()
            if videos:
                pad = max(2, len(str(len(videos))))
                src = {
                    "site": "vk", "url": "manual", "items": [], "kind": "manual",
                    "method": "вручную", "title": None, "fast_url": None
                }
                for i, (owner, vid, t) in enumerate(videos, 1):
                    src["items"].append({
                        "url": f"https://vkvideo.ru/video{owner}_{vid}",
                        "label": t or f"видео {owner}_{vid}",
                        "prefix": f"{i:0{pad}d}",
                        "site": "vk", "src": src})
                sources = [src]
                items = src["items"]
        if not items:
            return 1

    # --- [2/4] список ---
    print()
    print(f"[2/4] Найдено видео: {len(items):d}")
    show_n = min(len(items), 300)
    multi = len(sources) > 1
    pos = 0
    for src in sources:
        n = len(src["items"])
        if multi:
            extra = []
            if src.get("title"):
                extra.append(f"«{src['title']}»")
            if src.get("method"):
                extra.append(src["method"])
            details = f" ({', '.join(extra)})" if extra else ""
            print(
                f"--- Источник {sources.index(src) + 1}: "
                f"{src['site'].upper()}, {n} видео{details}"
            )
        for it in src["items"]:
            if pos >= show_n:
                break
            pos += 1
            print(f"  {pos:3d}. {it['label']}")
        if pos >= show_n:
            break
    if len(items) > show_n:
        print(f"  ... и ещё {len(items) - show_n:d} (показаны первые {show_n:d})")

    if args.list_only:
        return 0

    # --- [3/4] настройки ---
    first = sources[0]
    # Папка по умолчанию — одна базовая «downloads», внутри — по
    # сайту: youtube / vk / rutube / unknown_sites (названия файлов и так
    # содержат сериал/сезон/серии, а файлы не расползаются по отдельным
    # папкам). Если в одной пачке ссылки разных сайтов — качаем в базу.
    sites = {s["site"] for s in sources}
    if len(sites) == 1:
        default_dir = os.path.join(DOWNLOADS_DIR, SITE_SUBDIRS.get(first["site"], "unknown_sites"))
    else:
        default_dir = DOWNLOADS_DIR

    print()
    print("[3/4] Настройки скачивания")
    indices_spec, quality, dest = args.items, args.quality, args.dest
    from_cli = indices_spec is not None

    # эпизоды (с переспросом при опечатке)
    while True:
        if not args.yes and indices_spec is None:
            indices_spec = ask("  Какие эпизоды [all / 1-5,8] (Enter=all): ", "all")
        indices_spec = indices_spec or "all"
        try:
            indices = parse_items(indices_spec, len(items))
            break
        except ValueError as e:
            print(f"[!] {e}")
            if from_cli or args.yes:
                return 1
            indices_spec = None
    if not indices:
        print("Выбрано 0 эпизодов.")
        return 1

    # качество, озвучки и субтитры: одним запросом yt-dlp -J узнаём, что
    # реально доступно (первый выбранный эпизод), и показываем меню.
    # С --yes пробник нужен только для --audio-lang all (список дорожек).
    want_all_dubs = (args.audio_lang or "").strip().lower() in ("all", "все")
    probed = None
    if (not args.yes and (quality is None or args.audio_lang is None or args.subs is None)) or want_all_dubs:
        probe_item = items[indices[0]]
        print("  [*] Уточняю доступные качества (несколько секунд) ...")
        probed = probe_media_info(
            ytdlp, probe_item["url"],
            cookies_file=cookies_file if probe_item["site"] == "vk" else None,
            proxy=args.proxy)

        if probed and probed["title"] and probe_item.get("label") == probe_item.get("url"):
            # одиночное видео «прочего сайта»: вместо ссылки в прогрессе
            # будет настоящее название (YouTube и др.)
            probe_item["label"] = probed["title"]

    # качество: показываем только реально доступные высоты
    if quality is None and not args.yes:
        heights = probed["heights"] if probed else None
        if heights:
            avail = [str(h) for h in heights]
            print(f"  [i] Доступные качества: {', '.join(avail)}")
            q = ask(f"  Качество [best/{'/'.join(avail)}/audio] (Enter=best): ", "best")
        else:
            print("  [i] Список качеств получить не удалось — стандартный набор")
            std = "/".join(k for k in QUALITY_MAP if k not in ("best", "audio"))
            q = ask(f"  Качество [best/{std}/audio] (Enter=best): ", "best")
        if q not in ("best", "audio") and not q.isdigit():
            print(f"  [!] Не понял «{q}» — беру best.")
            q = "best"
        elif q.isdigit() and heights and int(q) not in heights:
            want = int(q)
            lower = [h for h in heights if h <= want]
            fixed = max(lower) if lower else min(heights)
            print(f"  [!] {want:d} недоступно — беру ближайшее: {fixed:d}.")
            q = str(fixed)
        quality = q
    quality = quality or "best"

    # озвучка (аудио-дорожка): предлагаем выбор, только если сайт указал
    # языки нескольких дорожек ИЛИ дорожки различимы иначе (VK: без кодов,
    # но с названиями из манифеста); названия — из данных сайта
    audio_langs = []
    sel_all = want_all_dubs
    picked_tracks = []          # выбранные дорожки (словари)
    menu_tracks = []
    if probed:
        labeled = probed["audio_tracks"]
        everything = probed["audio_tracks_all"]
        menu_tracks = labeled if len(labeled) >= 2 else (
            everything if len(everything) >= 2 else [])
    if args.audio_lang:
        audio_langs = [x.strip() for x in args.audio_lang.split(",")
                       if x.strip()]
        if want_all_dubs:
            sel_all = True
            picked_tracks = list(menu_tracks)
            audio_langs = _dedup_track_codes(picked_tracks)
            if not audio_langs and not picked_tracks:
                print("  [!] Состав озвучек первой серии узнать не удалось — у каждой серии возьму все найденные дорожки.")
    elif probed and not args.yes and menu_tracks:
        print("  [i] Озвучки (аудио-дорожки):")
        names = [t["name"] or t["code"] or f"Дорожка {i + 1:d}"
                 for i, t in enumerate(menu_tracks)]
        dups = len(set(names)) != len(names)
        for i, t in enumerate(menu_tracks, 1):
            shown = names[i - 1]
            if dups and shown != t["code"] and t["code"]:
                shown = f"{shown} ({t['code']})"
            print(f"      {i:d}) {shown}")
        a = ask("  Озвучка [Enter=основная / номер или номера"
                " (3 или 1,3) / все]: ", "").strip()
        al = a.lower()
        if al in ("все", "all"):
            sel_all = True
            picked_tracks = list(menu_tracks)
            audio_langs = [t["code"] for t in picked_tracks if t.get("code")]
        elif al:
            picked_tracks = _parse_track_answer(al, menu_tracks)
            audio_langs = [t["code"] for t in picked_tracks if t.get("code")]
    elif probed and not args.yes and probed["audio_unlabeled"] >= 2:
        print(
            f"  [i] Аудио-дорожек: {probed['audio_unlabeled']:d}, но сайт не указал "
            'их языки — выбрать конкретную нельзя, скачается основная.'
        )
    if (len(picked_tracks or []) >= 2 or len(audio_langs) >= 2) \
            and not ffmpeg:
        print("  [!] Склейка нескольких озвучек в один файл требует ffmpeg — "
              "качается основная дорожка.")
        audio_langs = []
    # дорожки пробника: имена нужны не только в меню, но и для записи
    # в файл (VLC/«Кино и ТВ» покажут их вместо «Дорожка 1»)
    audio_tracks = (list(probed["audio_tracks_all"])
                    if ((audio_langs or picked_tracks) and probed) else None)

    # выбор озвучек: запоминаем сами дорожки (коды И названия) — у VK
    # дорожки разных серий не совпадают кодами (где-то ru0…ru8, где-то
    # без кода), а названия озвучек одинаковы во всём сезоне
    audio_sel = None
    if picked_tracks or sel_all:
        if sel_all:
            audio_sel = {"all": True, "tracks": list(menu_tracks)}
        else:
            audio_sel = {"all": False, "tracks": list(picked_tracks)}
    elif audio_langs:
        tracks0 = list(probed["audio_tracks"]) if probed else []
        by_code = {t["code"]: t for t in tracks0}
        audio_sel = {"all": False,
                     "tracks": [by_code.get(c)
                                or {"code": c, "name": None}
                                for c in audio_langs]}
    # одиночное видео: дорожки выбираем точными id — надёжнее языковых
    # фильтров (коды языков у озвучек VK бывают неуникальными)
    single_ids = None
    if (audio_sel and len(indices) == 1 and ffmpeg and audio_sel["tracks"]):
        ids = [t.get("fmt") for t in audio_sel["tracks"]]
        if all(ids):
            single_ids = ids
    track_adapt = None
    if audio_sel is not None and len(indices) > 1 and ffmpeg:
        track_adapt = _make_track_adapt(
            ytdlp, cookies_file, args.proxy, audio_sel, probed,
            items[indices[0]]["url"])

    # субтитры: показываем ручные и автоматические (если ручных нет)
    subs = None
    if args.subs is not None:
        v = args.subs.strip().lower()
        if v in ("", "none", "нет", "no", "-"):
            subs = None
        elif v in ("all", "все"):
            subs = ["all"]
        else:
            subs = [x.strip() for x in v.split(",") if x.strip()] or None
    elif probed and not args.yes:
        manual = probed["sub_langs"]
        auto = probed["auto_sub_langs"]
        if manual or auto:
            avail = manual + auto
            labels = [l + (" (авто)" if l in auto else "") for l in avail]
            shown = ", ".join(labels[:10])
            if len(labels) > 10:
                shown += f", … (ещё {len(labels) - 10:d})"
            print(f"  [i] Субтитры: {shown}")
            s = ask("  Субтитры [Enter=нет / языки через запятую / все]: ",
                    "").strip().lower()
            if s in ("все", "all"):
                # «все» = ручные; если ручных нет — автоматические
                subs = list(manual) if manual else list(auto)
                if not subs:
                    subs = None
            elif s:
                want = [x.strip() for x in s.split(",") if x.strip()]
                good = [l for l in want if l in avail]
                bad = [l for l in want if l not in avail]
                if bad:
                    print(f"  [!] Субтитров {', '.join(bad)} нет — пропускаю.")
                subs = good or None
    if subs and quality == "audio":
        print("  [!] Субтитры к mp3 не прикрепить — отключаю их.")
        subs = None

    # как хранить субтитры: внутри mp4, файлом рядом или оба варианта
    subs_mode = "embed"
    if subs:
        if not ffmpeg:
            subs_mode = "file"
            print("  [i] Без ffmpeg субтитры сохраняются файлом .vtt/.srt"
                  " рядом с видео.")
        elif args.subs_mode:
            subs_mode = args.subs_mode
        elif not args.yes:
            print("  [i] Субтитры можно встроить прямо в mp4 (включаются")
            print("      в плеере: VLC, «Кино и ТВ», MPC-BE, iPhone, Plex)")
            print("      или сохранить файлом .srt рядом с видео (его")
            print("      понимают даже простые телевизоры).")
            m = ask("  Хранить субтитры [1=внутри mp4 / 2=файлом .srt /"
                    " 3=оба; Enter=1]: ", "1").strip().lower()
            subs_mode = {"1": "embed", "внутри": "embed",
                         "встроить": "embed", "mp4": "embed",
                         "2": "file", "файлом": "file", "файл": "file",
                         "srt": "file",
                         "3": "both", "оба": "both"}.get(m, "embed")
        if subs_mode in ("embed", "both") and not ffmpeg:
            subs_mode = "file"

    # как именно качать субтитры (обход бага yt-dlp с «расширениями» VK)
    sub_plan = _resolve_sub_plan(probed, subs) if subs else None
    if sub_plan and sub_plan.get("self"):
        print("  [i] Субтитры этого видео yt-dlp не принимает (баг VK) —")
        print("      скачаю их отдельно, файлом .srt рядом с видео.")
    probe_subs = None
    if sub_plan and sub_plan.get("self") and len(indices) > 1:
        def probe_subs(it):
            return probe_media_info(
                ytdlp, it["url"],
                cookies_file=cookies_file if it["site"] == "vk" else None,
                proxy=args.proxy, want_tracks=False)

    if dest is None and not args.yes:
        dest = ask(f"  Папка [Enter={default_dir}]: ", default_dir)
    dest = dest or default_dir
    if quality == "audio" and not ffmpeg:
        print("  [!] Извлечение mp3 требует ffmpeg — скачается обычное видео.")
        quality = "best"

    base_dir = os.path.abspath(dest.replace("%", "_"))
    # быстрый путь: единственный rutube-плейлист и выбраны все элементы
    fast_url = None
    if (len(sources) == 1 and first.get("fast_url")
            and indices == list(range(len(items)))):
        fast_url = first["fast_url"]

    if aria2c:
        print("  [i] Найден aria2c — файлы качаются в несколько потоков (быстрее).")
    elif first["site"] == "vk":
        print("  [i] Совет: ВК режет скорость одного соединения. Положите")
        print("      aria2c.exe в third-party/apps/aria2/ (или рядом со скриптом)")
        print("      (github.com/aria2/aria2/releases) — скачивание пойдёт")
        print("      в 8 потоков и заметно быстрее.")

    if track_adapt:
        print("  [i] У VK состав дорожек бывает разным у разных серий —")
        print("      перед каждой серией уточню её озвучки (несколько"
              " секунд).")
    if not args.yes:
        extra = ""
        if audio_langs:
            tmap = {t["code"]: (t["name"] or t["code"])
                    for t in ((probed or {}).get("audio_tracks") or [])}
            extra += f", озвучка: {'+'.join(tmap.get(c, c) for c in audio_langs)}"
        if subs:
            _how = {"embed": "внутри mp4", "file": "файлом .srt",
                    "both": "внутри mp4 + файлом"}.get(subs_mode, "")
            extra += f", субтитры: {','.join(subs)} ({_how})"
        confirm = ask(f"  Скачиваю {len(indices):d} шт. в {base_dir}{extra}. Начать? [Enter/д]: ", "д")
        if confirm.lower() not in ("", "д", "y", "yes", "да"):
            print("Отменено.")
            return 0

    # --- [4/4] скачивание ---
    print()
    print("[4/4] Скачивание (выход/пауза — Ctrl+C, докачка поддерживается)")
    extra_args = shlex.split(args.ytdlp_args) if args.ytdlp_args else None
    rc = run_download(
        items, indices, base_dir, quality, cookies_file,
        ytdlp, ffmpeg, extra_args=extra_args,
        proxy=args.proxy, fast_url=fast_url,
        fast_title=first.get("title") if fast_url else None,
        aria2c=aria2c, audio_langs=audio_langs, subs=subs,
        sub_plan=sub_plan,
        sub_self_entries=probed if (probed and len(indices) == 1) else None,
        probe_subs=probe_subs,
        audio_tracks=audio_tracks, ffprobe=ffprobe,
        track_adapt=track_adapt, audio_ids=single_ids,
        audio_sel_tracks=(picked_tracks or None),
        subs_mode=subs_mode
    )
    if rc in (0, 130) and not ffmpeg:
        print()
        print("[i] Совет: положите ffmpeg в third-party/apps/ffmpeg/")
        print(f"    (или в папку «{FFMPEG_DIRNAME}» рядом со скриптом: ffmpeg.exe,")
        print("    ffprobe.exe и dll из архива) — появится склейка лучшего")
        print("    качества (bv+ba), встраивание субтитров и метаданные.")
        print("    https://www.gyan.dev/ffmpeg/builds/  (release essentials)")
        print("    или https://github.com/BtbN/FFmpeg-Builds/releases (win64-gpl)")
    return rc


if __name__ == "__main__":
    if IS_COMPILED:
        r = subprocess.run("mode con cols=150 lines=40", shell=True, capture_output=True, encoding='cp866')
        if r.returncode != 0:
            print(f"[i] Окно консоли не расширено. Код {r.returncode}")
    raise SystemExit(run_with_crash_guard(main, log_prefix="download", app_name=f"Video_Downloader", short_description="VK / Youtube / Rutube / другие сайты"))
