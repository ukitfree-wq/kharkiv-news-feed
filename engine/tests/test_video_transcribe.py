"""Tests for automatic video-to-text transcription on *-primary Telegram feeds."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from bs4 import BeautifulSoup

from newsfeed import telegram as tg
from newsfeed import video_transcribe as vt
from newsfeed.min_length import min_length_reason, telegram_min_length_reason


IZYUM_51359_HTML = """
<div class="tgme_widget_message js-widget_message" data-post="izyum_official/51359">
  <div class="tgme_widget_message_bubble">
    <a class="tgme_widget_message_video_player not_supported js-message_video_player" href="https://t.me/izyum_official/51359">
      <i class="tgme_widget_message_video_thumb" style="background-image:url('https://cdn4.telesco.pe/file/izyum-thumb.jpg')"></i>
      <div class="tgme_widget_message_video_wrap"></div>
      <time class="message_video_duration js-message_video_duration">0:57</time>
      <div class="message_media_not_supported_wrap">
        <div class="message_media_not_supported_label">Media is too big</div>
      </div>
    </a>
    <div class="tgme_widget_message_text js-message_text" dir="auto">Інформація щодо ворожих обстрілів в Ізюмській ТГ - начальник Ізюмської МВА Сергій Федченко.<br/><br/><a href="https://city-izyum.gov.ua/">Сайт</a> | <a href="https://www.facebook.com/groups/1710567215837001">Facebook</a> | <a href="https://www.instagram.com/izyumska_mva/">Instagram</a> | <a href="https://t.me/izyum_official">Telegram</a></div>
    <div class="tgme_widget_message_footer">
      <span class="tgme_widget_message_meta">
        <a class="tgme_widget_message_date" href="https://t.me/izyum_official/51359">
          <time datetime="{published_iso}" class="time">06:51</time>
        </a>
      </span>
    </div>
  </div>
</div>
"""

DIRECT_VIDEO_HTML = """
<div class="tgme_widget_message js-widget_message" data-post="kharkivoda/99001">
  <div class="tgme_widget_message_bubble">
    <a class="tgme_widget_message_video_player js-message_video_player" href="https://t.me/kharkivoda/99001">
      <i class="tgme_widget_message_video_thumb" style="background-image:url('https://cdn4.telesco.pe/file/kh-thumb.jpg')"></i>
      <div class="tgme_widget_message_video_wrap">
        <video src="https://cdn4.telesco.pe/file/small-video.mp4"></video>
      </div>
      <time class="message_video_duration js-message_video_duration">1:15</time>
    </a>
    <div class="tgme_widget_message_text js-message_text" dir="auto">{caption}</div>
    <div class="tgme_widget_message_footer">
      <span class="tgme_widget_message_meta">
        <a class="tgme_widget_message_date" href="https://t.me/kharkivoda/99001">
          <time datetime="{published_iso}" class="time">08:00</time>
        </a>
      </span>
    </div>
  </div>
</div>
"""

IZYUM_TRANSCRIPT = (
    "Сьогодні вночі ворог знову атакував Ізюмську громаду ударними безпілотниками. "
    "Атака тривала з опівночі до четвертої години сорока хвилин ранку. "
    "Зафіксовано шість влучань ворожих БпЛА по території громади. "
    "Внаслідок ударів пошкоджено об'єкти цивільної інфраструктури та житлові будинки, "
    "виникли кілька пожеж. Під час ліквідації наслідків повторного обстрілу "
    "поранення отримав співробітник ДСНС, рятувальника госпіталізували до медичного закладу, "
    "йому надається вся необхідна допомога. На місцях працюють усі екстрені служби."
)


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _parse_single(html: str, feed: dict) -> dict:
    soup = BeautifulSoup(html, "lxml")
    msg = soup.select_one(".tgme_widget_message[data-post]")
    assert msg is not None
    item = tg.parse_message(msg, feed)
    assert item is not None
    # Mirror extract_many copying prefetched fields onto item.
    for k, v in item["prefetched"].items():
        item.setdefault(k, v)
    return item


def _izyum_feed() -> dict:
    return {
        "id": "tg-izium-mva",
        "type": "telegram",
        "channel": "izyum_official",
        "url": "https://t.me/s/izyum_official",
        "category": "Харківщина",
        "name": "Telegram-канал Ізюмської міської військової адміністрації",
    }


def test_parse_duration_seconds():
    assert vt.parse_duration_seconds("0:57") == 57
    assert vt.parse_duration_seconds("4:59") == 299
    assert vt.parse_duration_seconds("1:02:03") == 3723
    assert vt.parse_duration_seconds("45") == 45
    assert vt.parse_duration_seconds("") is None
    assert vt.parse_duration_seconds("bad") is None


def test_eligibility_guardrails():
    now = datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc)
    fresh_iso = (now - timedelta(minutes=30)).isoformat()
    old_iso = (now - timedelta(hours=7)).isoformat()

    base = {
        "tg_has_video": True,
        "tg_channel": "izyum_official",
        "tg_post_id": 51359,
        "tg_video_duration": 57,
        "content_text": "Інформація щодо ворожих обстрілів в Ізюмській ТГ.",
        "published_at": fresh_iso,
        "primary_skip": "too_short:49",
    }

    assert vt.check_eligibility(base, "kharkiv-primary", now=now, api_key="sk-test") == (True, "eligible")
    assert vt.check_eligibility(base, "odesa-primary", now=now, api_key="sk-test") == (True, "eligible")
    assert vt.check_eligibility(base, "dnipro-primary", now=now, api_key="sk-test") == (True, "eligible")

    # Non-primary region rejected.
    assert vt.check_eligibility(base, "kharkiv", now=now, api_key="sk-test") == (False, "not_primary")
    # Missing API key rejected.
    assert vt.check_eligibility(base, "kharkiv-primary", now=now, api_key="") == (False, "no_openai_key")
    # No video rejected.
    assert vt.check_eligibility({**base, "tg_has_video": False}, "kharkiv-primary", now=now, api_key="sk-test") == (
        False,
        "no_video",
    )
    # Long caption (>= 220 chars) rejected.
    long_text = "У Харківській області рятувальники ліквідували масштабну пожежу. " * 5
    assert vt.check_eligibility({**base, "content_text": long_text}, "kharkiv-primary", now=now, api_key="sk-test") == (
        False,
        "caption_long_enough",
    )
    # Old post (> 6h) rejected.
    assert vt.check_eligibility({**base, "published_at": old_iso}, "kharkiv-primary", now=now, api_key="sk-test") == (
        False,
        "too_old",
    )
    # Duration > 300s rejected.
    assert vt.check_eligibility({**base, "tg_video_duration": 301}, "kharkiv-primary", now=now, api_key="sk-test") == (
        False,
        "skipped_too_long",
    )
    # Noise captions rejected before downloading.
    for noise_text in (
        "Повітряна тривога у Харківській області! Перебувайте в укриттях!",
        "Щодня о 09:00 хвилина мовчання. Вшануємо пам'ять загиблих.",
        "Щиро вітаємо зі святом усіх мешканців громади!",
    ):
        ok, reason = vt.check_eligibility(
            {**base, "content_text": noise_text, "primary_skip": ""},
            "kharkiv-primary",
            now=now,
            api_key="sk-test",
        )
        assert not ok and reason.startswith("noise:"), (noise_text, reason)


def test_izyum_51359_end_to_end_with_telethon_and_filters(monkeypatch):
    now = datetime(2026, 12, 22, 7, 15, tzinfo=timezone.utc)
    pub_iso = (now - timedelta(minutes=24)).isoformat()
    item = _parse_single(IZYUM_51359_HTML.format(published_iso=pub_iso), _izyum_feed())

    # Before transcription: dropped as too_short, no direct video src, 57s duration, thumbnail kept.
    assert item["tg_has_video"] is True
    assert item["tg_video_url"] == ""
    assert item["tg_video_duration"] == 57
    assert item["primary_skip"].startswith("too_short:")
    assert item["lead_image"] == "https://cdn4.telesco.pe/file/izyum-thumb.jpg"
    assert "Facebook" not in item["content_text"]

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("TG_API_ID", "123456")
    monkeypatch.setenv("TG_API_HASH", "0123456789abcdef0123456789abcdef")
    monkeypatch.setenv("TG_SESSION", "fake-session-string")

    fake_dl = MagicMock()

    def _fake_download(channel, post_id, dest_path, **_kw):
        assert channel == "izyum_official"
        assert post_id == 51359
        Path(dest_path).write_bytes(b"fake-mp4-bytes")
        return True, "ok", 57, 12_000_000

    fake_dl.download.side_effect = _fake_download
    monkeypatch.setattr(vt, "extract_audio", lambda v, a, **_kw: Path(a).write_bytes(b"fake-mp3"))
    monkeypatch.setattr(vt, "transcribe_audio_openai", lambda a, api_key, **_kw: (IZYUM_TRANSCRIPT, vt.PRIMARY_MODEL))

    conn = _conn()
    stats = vt.enrich_video_items([item], conn, "kharkiv-primary", "test-ua", now=now, tg_downloader=fake_dl)

    assert stats["transcribed"] == 1
    assert item["tg_transcribed"] is True
    assert item["primary_skip"] == ""
    assert "Сергій Федченко" in item["content_text"]
    assert "поранення отримав співробітник ДСНС" in item["content_text"]
    assert "https://cdn4.telesco.pe/file/izyum-thumb.jpg" in item["content_html"]
    assert "https://t.me/izyum_official/51359" in item["content_html"]
    assert "Джерело:" in item["content_html"]

    # Passes kharkiv-primary min_body_chars=250 and telegram_min_body_chars=550.
    assert min_length_reason(item["title"], item["content_html"], item["content_text"], 250) == ""
    assert telegram_min_length_reason(item["title"], item["content_html"], item["content_text"], 550, 250) == ""


def test_sqlite_cache_and_no_tg_creds_retry(monkeypatch):
    now = datetime(2026, 12, 22, 7, 15, tzinfo=timezone.utc)
    pub_iso = (now - timedelta(minutes=20)).isoformat()
    conn = _conn()

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("TG_API_ID", raising=False)
    monkeypatch.delenv("TG_API_HASH", raising=False)
    monkeypatch.delenv("TG_SESSION", raising=False)

    # Run 1: no TG creds -> gracefully skips, records no_tg_creds, zero crash.
    item1 = _parse_single(IZYUM_51359_HTML.format(published_iso=pub_iso), _izyum_feed())
    stats1 = vt.enrich_video_items([item1], conn, "kharkiv-primary", "test-ua", now=now)
    assert stats1["no_tg_creds"] == 1
    assert stats1["transcribed"] == 0
    cached = vt.get_cached_transcript(conn, "izyum_official", 51359)
    assert cached is not None and cached["status"] == "no_tg_creds"

    # Run 2: TG creds now configured -> retries no_tg_creds and transcribes!
    monkeypatch.setenv("TG_API_ID", "123456")
    monkeypatch.setenv("TG_API_HASH", "0123456789abcdef0123456789abcdef")
    monkeypatch.setenv("TG_SESSION", "valid-session")

    fake_dl = MagicMock()
    fake_dl.download.side_effect = lambda ch, pid, dst, **_kw: (Path(dst).write_bytes(b"mp4"), True)[1] and (
        True,
        "ok",
        57,
        5_000_000,
    )
    oai_mock = MagicMock(return_value=(IZYUM_TRANSCRIPT, vt.PRIMARY_MODEL))
    monkeypatch.setattr(vt, "extract_audio", lambda v, a, **_kw: Path(a).write_bytes(b"mp3"))
    monkeypatch.setattr(vt, "transcribe_audio_openai", oai_mock)

    item2 = _parse_single(IZYUM_51359_HTML.format(published_iso=pub_iso), _izyum_feed())
    stats2 = vt.enrich_video_items([item2], conn, "kharkiv-primary", "test-ua", now=now, tg_downloader=fake_dl)
    assert stats2["transcribed"] == 1
    assert oai_mock.call_count == 1

    # Run 3: cached 'ok' -> returns cached transcript without downloading or calling OpenAI again!
    item3 = _parse_single(IZYUM_51359_HTML.format(published_iso=pub_iso), _izyum_feed())
    stats3 = vt.enrich_video_items([item3], conn, "kharkiv-primary", "test-ua", now=now, tg_downloader=fake_dl)
    assert stats3["cached"] == 1
    assert stats3["transcribed"] == 0
    assert fake_dl.download.call_count == 1
    assert oai_mock.call_count == 1
    assert item3["primary_skip"] == ""


def test_direct_video_download_no_tg_creds_and_empty_caption(monkeypatch):
    now = datetime(2026, 12, 22, 8, 30, tzinfo=timezone.utc)
    pub_iso = (now - timedelta(minutes=15)).isoformat()
    feed = {
        "id": "tg-kharkivoda",
        "type": "telegram",
        "channel": "kharkivoda",
        "url": "https://t.me/s/kharkivoda",
        "category": "Харківщина",
        "name": "Telegram-канал Харківської ОВА",
    }
    item = _parse_single(DIRECT_VIDEO_HTML.format(published_iso=pub_iso, caption=""), feed)
    assert item["tg_video_url"] == "https://cdn4.telesco.pe/file/small-video.mp4"
    assert item["tg_video_duration"] == 75
    assert item["title"] == ""

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("TG_API_ID", raising=False)
    monkeypatch.delenv("TG_API_HASH", raising=False)
    monkeypatch.delenv("TG_SESSION", raising=False)

    monkeypatch.setattr(
        vt,
        "download_direct_video",
        lambda url, dst, **_kw: (Path(dst).write_bytes(b"mp4"), (True, "ok", 1_500_000))[1],
    )
    monkeypatch.setattr(vt, "extract_audio", lambda v, a, **_kw: Path(a).write_bytes(b"mp3"))
    monkeypatch.setattr(vt, "transcribe_audio_openai", lambda a, api_key, **_kw: (IZYUM_TRANSCRIPT, vt.PRIMARY_MODEL))

    conn = _conn()
    stats = vt.enrich_video_items([item], conn, "kharkiv-primary", "test-ua", now=now)
    assert stats["transcribed"] == 1
    assert item["title"].startswith("Сьогодні вночі ворог знову атакував Ізюмську громаду")
    assert item["primary_skip"] == ""


def test_size_limit_and_per_run_cap(monkeypatch, tmp_path):
    # Direct download rejects > 50 MB via Content-Length before reading body.
    class _FakeResp:
        status_code = 200
        headers = {"Content-Length": str(vt.MAX_FILE_SIZE_BYTES + 1)}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_content(self, chunk_size=65536):
            raise AssertionError("should not stream when Content-Length exceeds cap")

    monkeypatch.setattr(vt.requests, "get", lambda *a, **kw: _FakeResp())
    ok, status, sz = vt.download_direct_video("https://cdn4.telesco.pe/file/huge.mp4", tmp_path / "v.mp4", "ua")
    assert not ok
    assert status == "skipped_too_big"
    assert sz == vt.MAX_FILE_SIZE_BYTES + 1

    # Per-run cap stops after max_per_run=2.
    now = datetime(2026, 12, 22, 8, 30, tzinfo=timezone.utc)
    pub_iso = (now - timedelta(minutes=10)).isoformat()
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(
        vt,
        "download_direct_video",
        lambda url, dst, **_kw: (Path(dst).write_bytes(b"mp4"), (True, "ok", 1024))[1],
    )
    monkeypatch.setattr(vt, "extract_audio", lambda v, a, **_kw: Path(a).write_bytes(b"mp3"))
    monkeypatch.setattr(vt, "transcribe_audio_openai", lambda a, api_key, **_kw: (IZYUM_TRANSCRIPT, vt.PRIMARY_MODEL))

    items = [
        {
            "source_url": f"https://t.me/kharkivoda/{9000 + i}",
            "publisher": "Telegram-канал Харківської ОВА",
            "tg_has_video": True,
            "tg_channel": "kharkivoda",
            "tg_post_id": 9000 + i,
            "tg_video_url": f"https://cdn4.telesco.pe/file/v{i}.mp4",
            "tg_video_duration": 40,
            "content_text": "Короткий підпис до відео.",
            "published_at": pub_iso,
            "primary_skip": "too_short:25",
            "images": [],
        }
        for i in range(4)
    ]
    conn = _conn()
    stats = vt.enrich_video_items(items, conn, "kharkiv-primary", "ua", now=now, max_per_run=2)
    assert stats["transcribed"] == 2
    assert stats["skipped_cap"] == 2


def test_openai_transcription_primary_and_whisper_fallback(monkeypatch, tmp_path):
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"ID3fake")

    calls = []

    class _Resp:
        def __init__(self, code, data=None, text=""):
            self.status_code = code
            self._data = data or {}
            self.text = text

        def json(self):
            return self._data

    def _fake_post(url, headers=None, files=None, data=None, timeout=None):
        calls.append((url, data["model"], data.get("language") or data.get("languages[]"), headers["Authorization"]))
        if data["model"] == vt.PRIMARY_MODEL:
            return _Resp(404, text="model not found")
        return _Resp(200, data={"text": "  Тестовий   текст   розшифровки.  "})

    monkeypatch.setattr(vt.requests, "post", _fake_post)
    text, model = vt.transcribe_audio_openai(audio, api_key="sk-secret")
    assert text == "Тестовий текст розшифровки."
    assert model == vt.FALLBACK_MODEL
    assert calls == [
        (vt.OPENAI_TRANSCRIPTIONS_URL, vt.PRIMARY_MODEL, "uk", "Bearer sk-secret"),
        (vt.OPENAI_TRANSCRIPTIONS_URL, vt.FALLBACK_MODEL, "uk", "Bearer sk-secret"),
    ]


BELARUSIAN_IZYUM = (
    "Шаноўныя жыхары Ізюмскай грамады! Сёння ўначы вораг зноў атакаваў Ізюмскую грамаду "
    "ўдарнымі беспілотнікамі. У выніку ўдараў пашкоджаны аб'екты цывільнай інфраструктуры. "
    "Паранены супрацоўнік ДСНС, ратаўнік."
)
UKRAINIAN_IZYUM = (
    "Шановні жителі Ізюмської громади! Сьогодні вночі ворог знову атакував Ізюмську громаду "
    "ударними безпілотниками. Внаслідок ударів пошкоджено об'єкти цивільної інфраструктури. "
    "Поранено співробітника ДСНС, рятувальника."
)


class _ApiResp:
    def __init__(self, code, data=None, text=""):
        self.status_code = code
        self._data = data or {}
        self.text = text

    def json(self):
        return self._data


def test_default_models_are_current():
    assert vt.PRIMARY_MODEL == "gpt-transcribe"
    assert vt.FALLBACK_MODEL == "gpt-4o-transcribe"


def test_ukrainian_prompt_and_language_sent(monkeypatch, tmp_path):
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"ID3fake")
    seen = []

    def _fake_post(url, headers=None, files=None, data=None, timeout=None):
        seen.append(dict(data))
        return _ApiResp(200, data={"text": UKRAINIAN_IZYUM})

    monkeypatch.setattr(vt.requests, "post", _fake_post)
    text, model = vt.transcribe_audio_openai(audio, api_key="sk-secret")
    assert text == UKRAINIAN_IZYUM
    assert model == vt.PRIMARY_MODEL
    assert len(seen) == 1
    assert seen[0]["model"] == "gpt-transcribe"
    assert seen[0]["languages[]"] == "uk"
    assert "language" not in seen[0]  # gpt-transcribe must not get both fields
    assert seen[0]["prompt"] == vt.UKRAINIAN_PROMPT
    assert "українською мовою" in seen[0]["prompt"]

    # Legacy models keep the singular `language` field.
    legacy = vt._transcription_fields("gpt-4o-transcribe")
    assert legacy["language"] == "uk" and "languages[]" not in legacy
    assert legacy["prompt"] == vt.UKRAINIAN_PROMPT


def test_looks_belarusian():
    assert vt.looks_belarusian(BELARUSIAN_IZYUM) is True
    assert vt.looks_belarusian(UKRAINIAN_IZYUM) is False
    assert vt.looks_belarusian("") is False
    assert vt.looks_belarusian("Сёння грамада") is True  # tokens without ў/ы
    assert vt.looks_belarusian("В Харькове объявили тревогу") is True  # Russian ы
    assert vt.looks_belarusian("У Харкові оголосили повітряну тривогу, працює ППО.") is False


def test_belarusian_drift_triggers_fallback(monkeypatch, tmp_path):
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"ID3fake")
    models = []

    def _fake_post(url, headers=None, files=None, data=None, timeout=None):
        models.append(data["model"])
        if data["model"] == vt.PRIMARY_MODEL:
            return _ApiResp(200, data={"text": BELARUSIAN_IZYUM})
        return _ApiResp(200, data={"text": UKRAINIAN_IZYUM})

    monkeypatch.setattr(vt.requests, "post", _fake_post)
    text, model = vt.transcribe_audio_openai(audio, api_key="sk-secret")
    assert models == [vt.PRIMARY_MODEL, vt.FALLBACK_MODEL]
    assert text == UKRAINIAN_IZYUM
    assert model == vt.FALLBACK_MODEL


def test_belarusian_drift_keeps_text_when_fallback_fails(monkeypatch, tmp_path):
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"ID3fake")

    def _fake_post(url, headers=None, files=None, data=None, timeout=None):
        if data["model"] == vt.PRIMARY_MODEL:
            return _ApiResp(200, data={"text": BELARUSIAN_IZYUM})
        return _ApiResp(500, text="server error")

    monkeypatch.setattr(vt.requests, "post", _fake_post)
    text, model = vt.transcribe_audio_openai(audio, api_key="sk-secret")
    assert text == BELARUSIAN_IZYUM
    assert model == vt.PRIMARY_MODEL
