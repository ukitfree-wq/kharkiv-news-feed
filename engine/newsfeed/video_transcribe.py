"""Automatic video-to-text transcription for official *-primary Telegram channels.

Official channels (OVA, MVA, mayors, DSNS, police) occasionally publish video
addresses with only a one-line caption (or no caption at all) and no subtitles,
where all the factual news is spoken in the video (e.g. t.me/izyum_official/51359).
Without transcription those posts are dropped as too_short.

Pipeline for each eligible fresh video post on *-primary feeds:
  1. Guardrails: primary region only, OPENAI_API_KEY set, video present, short
     caption (< 220 chars), fresh (<= 6 h), not alert/greeting/routine noise,
     duration <= 300 s, file size <= 50 MB, per-run cap (default 4).
  2. SQLite cache (video_transcripts table in state.db): every attempted
     (channel, post_id) is recorded so we never download or transcribe the same
     video twice. no_tg_creds is retryable once TG_* secrets are configured.
  3. Download:
     - Path A: direct web-preview <video src> URL (no Telegram creds needed).
     - Path B: Telethon MTProto fallback when web preview says "Media is too big"
       (requires TG_API_ID, TG_API_HASH, TG_SESSION). Single reused client per run.
  4. Audio extraction via ffmpeg (-vn -ac 1 -ar 16000 -b:a 32k -> .mp3).
  5. OpenAI /v1/audio/transcriptions (gpt-transcribe with Ukrainian language hint
     + Ukrainian prompt; automatic fallback to gpt-4o-transcribe on 400/404 or
     when the transcript drifts into Belarusian/Russian spelling).
  6. Merge caption + transcript into the post and re-evaluate primary filters.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from newsfeed.dates import parse_datetime
from newsfeed.primary_filter import (
    ALERT_RE,
    COMMEMORATION_RE,
    GREETING_RE,
    INCIDENT_RE,
    MOTIVATIONAL_RE,
    RECRUITING_RE,
    ROUTINE_RE,
    SELFPROMO_RE,
)

log = logging.getLogger(__name__)

MAX_SHORT_CAPTION_CHARS = 220
MAX_VIDEO_AGE_HOURS = 6
MAX_DURATION_SECONDS = 300
MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_PER_RUN = 4

OPENAI_TRANSCRIPTIONS_URL = "https://api.openai.com/v1/audio/transcriptions"
# gpt-transcribe (Jul 2026) is OpenAI's current recommended file-transcription model.
# gpt-4o-mini-transcribe / gpt-4o-transcribe / whisper-1 are deprecated (shutdown 2027-02-26).
# Override with OPENAI_TRANSCRIBE_MODEL / OPENAI_TRANSCRIBE_FALLBACK_MODEL if needed.
PRIMARY_MODEL = (os.environ.get("OPENAI_TRANSCRIBE_MODEL") or "").strip() or "gpt-transcribe"
FALLBACK_MODEL = (os.environ.get("OPENAI_TRANSCRIBE_FALLBACK_MODEL") or "").strip() or "gpt-4o-transcribe"

UKRAINIAN_PROMPT = (
    "Офіційне звернення та новини України українською мовою. "
    "Харківська, Одеська, Дніпропетровська області, Ізюм, ДСНС, ЗСУ, БпЛА, ППО, громада."
)

# Models that take the plural `languages[]` hint instead of the singular `language`.
_PLURAL_LANGUAGE_MODELS = ("gpt-transcribe",)

# Letters that exist in Belarusian/Russian but not in the Ukrainian alphabet.
_NON_UKRAINIAN_LETTERS = frozenset("ўЎыЫэЭъЪ")
_BELARUSIAN_TOKENS = (
    "шаноўн", "сённяшн", "грамад", "атакава", "пашкоджан", "выніку", "супрацоўн",
    "ратаўнік", "бяспечн", "паветранай", "жыхар",
)

_URL_RE = re.compile(r"https?://\S+|t\.me/\S+", re.IGNORECASE)
_DURATION_RE = re.compile(r"^\s*(?:(\d+):)?(\d{1,2}):(\d{2})\s*$")

TRANSCRIPT_SCHEMA = """
CREATE TABLE IF NOT EXISTS video_transcripts (
    channel TEXT NOT NULL,
    post_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    transcript TEXT,
    duration_sec INTEGER,
    size_bytes INTEGER,
    model TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (channel, post_id)
);
CREATE INDEX IF NOT EXISTS idx_video_transcripts_created ON video_transcripts(created_at);
"""


# --------------------------------------------------------------------------- helpers
def is_primary_region(region_id: str | None) -> bool:
    return bool(region_id and str(region_id).strip().lower().endswith("-primary"))


def has_tg_creds() -> bool:
    api_id = (os.environ.get("TG_API_ID") or "").strip()
    api_hash = (os.environ.get("TG_API_HASH") or "").strip()
    session = (os.environ.get("TG_SESSION") or "").strip()
    if not (api_id and api_hash and session):
        return False
    try:
        return int(api_id) > 0
    except ValueError:
        return False


def _max_per_run(override: int | None = None) -> int:
    if override is not None:
        return max(0, int(override))
    raw = (os.environ.get("MAX_VIDEO_TRANSCRIPTIONS_PER_RUN") or "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return DEFAULT_MAX_PER_RUN


def parse_duration_seconds(raw: str | None) -> int | None:
    """Parse Telegram duration text like '0:57', '4:12', or '1:02:03' into seconds."""
    if not raw:
        return None
    s = str(raw).strip()
    if s.isdigit():
        return int(s)
    m = _DURATION_RE.match(s)
    if not m:
        return None
    h = int(m.group(1) or 0)
    mins = int(m.group(2))
    secs = int(m.group(3))
    return h * 3600 + mins * 60 + secs


def clean_caption_length(text: str | None) -> int:
    """Visible length of caption after stripping URLs and excess whitespace."""
    if not text:
        return 0
    cleaned = _URL_RE.sub("", text)
    cleaned = " ".join(cleaned.split())
    return len(cleaned)


def is_caption_noise(caption: str, primary_skip: str = "") -> str | None:
    """Return a skip tag if the short caption is clearly non-news noise (skip download)."""
    skip = (primary_skip or "").strip()
    if skip and not skip.startswith("too_short") and skip != "not_news:empty":
        return skip

    text = (caption or "").strip()
    if not text:
        return None

    has_incident = bool(INCIDENT_RE.search(text))
    if ALERT_RE.search(text) and not has_incident:
        return "alert"
    if COMMEMORATION_RE.search(text):
        return "commemoration"
    if GREETING_RE.search(text) and not has_incident:
        return "greeting"
    if MOTIVATIONAL_RE.search(text) and not has_incident:
        return "motivational"
    if SELFPROMO_RE.search(text) and not has_incident:
        return "selfpromo"
    if RECRUITING_RE.search(text):
        return "recruiting"
    if ROUTINE_RE.search(text) and not has_incident:
        return "routine"
    return None


def check_eligibility(
    item: dict[str, Any],
    region_id: str,
    now: datetime | None = None,
    api_key: str | None = None,
) -> tuple[bool, str]:
    """Check whether a Telegram item should be considered for video transcription."""
    if not is_primary_region(region_id):
        return False, "not_primary"

    key = api_key if api_key is not None else (os.environ.get("OPENAI_API_KEY") or "").strip()
    if not key:
        return False, "no_openai_key"

    if not item.get("tg_has_video"):
        return False, "no_video"

    channel = (item.get("tg_channel") or "").strip().lstrip("@").lower()
    post_id = item.get("tg_post_id")
    if not channel or not post_id:
        return False, "missing_tg_id"

    caption = (item.get("content_text") or "").strip()
    if not caption and isinstance(item.get("prefetched"), dict):
        caption = (item["prefetched"].get("content_text") or "").strip()
    if clean_caption_length(caption) >= MAX_SHORT_CAPTION_CHARS:
        return False, "caption_long_enough"

    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    pub_raw = item.get("published_at") or item.get("feed_published_raw") or ""
    pub_dt = parse_datetime(pub_raw, default_tz=timezone.utc)
    if pub_dt is None:
        return False, "no_publish_date"
    age = now_utc - pub_dt.astimezone(timezone.utc)
    if age > timedelta(hours=MAX_VIDEO_AGE_HOURS):
        return False, "too_old"

    noise = is_caption_noise(caption, item.get("primary_skip") or "")
    if noise:
        return False, f"noise:{noise}"

    dur = item.get("tg_video_duration")
    if dur is not None and int(dur) > MAX_DURATION_SECONDS:
        return False, "skipped_too_long"

    return True, "eligible"


# --------------------------------------------------------------------------- SQLite cache
def ensure_transcript_table(conn: sqlite3.Connection) -> None:
    conn.executescript(TRANSCRIPT_SCHEMA)


def get_cached_transcript(
    conn: sqlite3.Connection, channel: str, post_id: int
) -> dict[str, Any] | None:
    ensure_transcript_table(conn)
    row = conn.execute(
        "SELECT channel, post_id, status, transcript, duration_sec, size_bytes, model, error, created_at "
        "FROM video_transcripts WHERE channel = ? AND post_id = ?",
        (channel.lower(), int(post_id)),
    ).fetchone()
    return dict(row) if row is not None else None


def save_transcript_cache(
    conn: sqlite3.Connection,
    channel: str,
    post_id: int,
    status: str,
    transcript: str = "",
    duration_sec: int | None = None,
    size_bytes: int | None = None,
    model: str = "",
    error: str = "",
) -> None:
    ensure_transcript_table(conn)
    created = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """
        INSERT INTO video_transcripts
            (channel, post_id, status, transcript, duration_sec, size_bytes, model, error, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(channel, post_id) DO UPDATE SET
            status = excluded.status,
            transcript = excluded.transcript,
            duration_sec = excluded.duration_sec,
            size_bytes = excluded.size_bytes,
            model = excluded.model,
            error = excluded.error,
            created_at = excluded.created_at
        """,
        (
            channel.lower(),
            int(post_id),
            status,
            transcript or "",
            duration_sec,
            size_bytes,
            model or "",
            (error or "")[:500],
            created,
        ),
    )
    conn.commit()


# --------------------------------------------------------------------------- downloaders
def download_direct_video(
    url: str,
    dest_path: Path,
    user_agent: str,
    timeout: float = 30.0,
    max_bytes: int = MAX_FILE_SIZE_BYTES,
) -> tuple[bool, str, int]:
    """Path A: stream video from public Telegram web-preview <video src> URL."""
    headers = {"User-Agent": user_agent}
    try:
        with requests.get(url, headers=headers, stream=True, timeout=timeout) as resp:
            if resp.status_code != 200:
                return False, f"http_{resp.status_code}", 0
            cl = resp.headers.get("Content-Length")
            if cl and cl.isdigit() and int(cl) > max_bytes:
                return False, "skipped_too_big", int(cl)
            total = 0
            with open(dest_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        return False, "skipped_too_big", total
                    f.write(chunk)
            if total == 0:
                return False, "empty_download", 0
            return True, "ok", total
    except Exception as exc:  # noqa: BLE001
        return False, f"direct_error:{exc}", 0


class _TelethonDownloader:
    """Lazy, single-connection Telethon MTProto downloader reused across one run."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client: Any = None

    def _ensure_client(self) -> tuple[asyncio.AbstractEventLoop, Any]:
        if self._client is not None and self._loop is not None:
            return self._loop, self._client

        from telethon import TelegramClient
        from telethon.sessions import StringSession

        api_id = int((os.environ.get("TG_API_ID") or "").strip())
        api_hash = (os.environ.get("TG_API_HASH") or "").strip()
        session = (os.environ.get("TG_SESSION") or "").strip()

        loop = asyncio.new_event_loop()
        client = TelegramClient(StringSession(session), api_id, api_hash, loop=loop)
        loop.run_until_complete(asyncio.wait_for(client.connect(), timeout=25))
        if not loop.run_until_complete(asyncio.wait_for(client.is_user_authorized(), timeout=15)):
            loop.run_until_complete(client.disconnect())
            loop.close()
            raise RuntimeError("TG_SESSION is not authorized")
        self._loop = loop
        self._client = client
        return loop, client

    def download(
        self,
        channel: str,
        post_id: int,
        dest_path: Path,
        max_duration: int = MAX_DURATION_SECONDS,
        max_bytes: int = MAX_FILE_SIZE_BYTES,
        timeout: float = 90.0,
    ) -> tuple[bool, str, int | None, int | None]:
        """Fetch message metadata, enforce duration/size caps, then download video."""
        try:
            loop, client = self._ensure_client()
        except Exception as exc:  # noqa: BLE001
            return False, f"telethon_connect_error:{exc}", None, None

        async def _fetch() -> tuple[bool, str, int | None, int | None]:
            from telethon.tl.types import DocumentAttributeVideo

            msg = await asyncio.wait_for(client.get_messages(channel, ids=int(post_id)), timeout=25)
            if msg is None or not getattr(msg, "media", None):
                return False, "no_media", None, None

            doc = getattr(msg, "document", None) or getattr(msg, "video", None)
            duration: int | None = None
            size: int | None = None
            if doc is not None:
                size = getattr(doc, "size", None)
                for attr in getattr(doc, "attributes", None) or ():
                    if isinstance(attr, DocumentAttributeVideo):
                        duration = int(getattr(attr, "duration", 0) or 0)
                        break

            if duration is not None and duration > max_duration:
                return False, "skipped_too_long", duration, size
            if size is not None and size > max_bytes:
                return False, "skipped_too_big", duration, size

            saved = await asyncio.wait_for(
                client.download_media(msg, file=str(dest_path)),
                timeout=timeout,
            )
            if not saved or not Path(saved).exists() or Path(saved).stat().st_size == 0:
                return False, "empty_download", duration, size
            actual_size = Path(saved).stat().st_size
            if actual_size > max_bytes:
                return False, "skipped_too_big", duration, actual_size
            return True, "ok", duration, actual_size

        try:
            return loop.run_until_complete(_fetch())
        except Exception as exc:  # noqa: BLE001
            return False, f"telethon_error:{exc}", None, None

    def close(self) -> None:
        if self._client is not None and self._loop is not None:
            try:
                self._loop.run_until_complete(asyncio.wait_for(self._client.disconnect(), timeout=10))
            except Exception as exc:  # noqa: BLE001
                log.debug("video_transcribe: telethon disconnect error: %s", exc)
        if self._loop is not None:
            try:
                self._loop.close()
            except Exception:  # noqa: BLE001
                pass
        self._client = None
        self._loop = None


# --------------------------------------------------------------------------- ffmpeg + OpenAI
def extract_audio(video_path: Path, audio_path: Path, timeout: float = 60.0) -> None:
    """Extract mono 16 kHz 32 kbps MP3 audio track from video using ffmpeg."""
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(video_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-b:a",
        "32k",
        str(audio_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    if proc.returncode != 0 or not audio_path.exists() or audio_path.stat().st_size == 0:
        err = (proc.stderr or "").strip()[:300]
        raise RuntimeError(f"ffmpeg failed (rc={proc.returncode}): {err}")


def looks_belarusian(text: str) -> bool:
    """Detect transcription language drift into Belarusian (or Russian) spelling.

    Ukrainian orthography has no ў / ы / э / ъ, so any of those letters is a sure
    sign of drift. Some Belarusian forms are also caught by characteristic tokens.
    """
    if not text:
        return False
    if any(ch in _NON_UKRAINIAN_LETTERS for ch in text):
        return True
    low = text.lower()
    return any(tok in low for tok in _BELARUSIAN_TOKENS)


def _transcription_fields(model: str) -> dict[str, str]:
    """Form fields for one transcription request: Ukrainian hint + Ukrainian prompt."""
    fields = {"model": model, "prompt": UKRAINIAN_PROMPT}
    if model.startswith(_PLURAL_LANGUAGE_MODELS):
        fields["languages[]"] = "uk"
    else:
        fields["language"] = "uk"
    return fields


def transcribe_audio_openai(
    audio_path: Path,
    api_key: str,
    timeout: float = 60.0,
) -> tuple[str, str]:
    """Call OpenAI Audio Transcriptions API (PRIMARY_MODEL -> FALLBACK_MODEL).

    Falls back when the primary model returns HTTP 400/404, or when it returns
    HTTP 200 but the text looks Belarusian (language drift).
    """
    headers = {"Authorization": f"Bearer {api_key}"}

    def _call(model: str) -> requests.Response:
        with open(audio_path, "rb") as f:
            return requests.post(
                OPENAI_TRANSCRIPTIONS_URL,
                headers=headers,
                files={"file": (audio_path.name, f, "audio/mpeg")},
                data=_transcription_fields(model),
                timeout=timeout,
            )

    def _text(resp: requests.Response) -> str:
        return " ".join(str(resp.json().get("text") or "").split())

    model = PRIMARY_MODEL
    resp = _call(model)
    if resp.status_code in (400, 404) and FALLBACK_MODEL != model:
        log.info("video_transcribe: %s returned HTTP %d, falling back to %s", model, resp.status_code, FALLBACK_MODEL)
        model = FALLBACK_MODEL
        resp = _call(model)

    if resp.status_code != 200:
        raise RuntimeError(f"OpenAI transcription HTTP {resp.status_code}: {resp.text[:300]}")

    text = _text(resp)

    if model != FALLBACK_MODEL and looks_belarusian(text):
        log.warning(
            "video_transcribe: %s transcript looks Belarusian/non-Ukrainian, retrying with %s",
            model, FALLBACK_MODEL,
        )
        try:
            fb = _call(FALLBACK_MODEL)
        except requests.RequestException as exc:
            log.warning("video_transcribe: fallback %s request failed: %s", FALLBACK_MODEL, exc)
            return text, model
        if fb.status_code == 200:
            fb_text = _text(fb)
            if fb_text and not looks_belarusian(fb_text):
                return fb_text, FALLBACK_MODEL
            if not text and fb_text:
                return fb_text, FALLBACK_MODEL
            log.warning("video_transcribe: fallback %s did not yield clean Ukrainian text either", FALLBACK_MODEL)
        else:
            log.warning("video_transcribe: fallback %s returned HTTP %d", FALLBACK_MODEL, fb.status_code)

    return text, model


# --------------------------------------------------------------------------- orchestration
def enrich_video_items(
    items: list[dict[str, Any]],
    conn: sqlite3.Connection,
    region_id: str,
    user_agent: str,
    now: datetime | None = None,
    max_per_run: int | None = None,
    tg_downloader: _TelethonDownloader | None = None,
) -> dict[str, int]:
    """Transcribe eligible short-caption Telegram video posts on *-primary feeds."""
    stats = {
        "eligible": 0,
        "cached": 0,
        "transcribed": 0,
        "no_tg_creds": 0,
        "skipped_cap": 0,
        "skipped_limit": 0,
        "failed": 0,
    }
    if not is_primary_region(region_id):
        return stats
    if os.environ.get("VIDEO_TRANSCRIBE", "1") == "0":
        return stats
    api_key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    if not api_key:
        return stats

    from newsfeed.telegram import apply_transcript_to_item

    cap = _max_per_run(max_per_run)
    attempts = 0
    owns_downloader = tg_downloader is None
    downloader = tg_downloader or _TelethonDownloader()
    creds_ready = has_tg_creds()

    try:
        for item in items:
            ok, reason = check_eligibility(item, region_id=region_id, now=now, api_key=api_key)
            channel = (item.get("tg_channel") or "").strip().lstrip("@").lower()
            post_id = item.get("tg_post_id")

            if not ok:
                if reason == "skipped_too_long" and channel and post_id:
                    save_transcript_cache(
                        conn,
                        channel,
                        int(post_id),
                        status="skipped_too_long",
                        duration_sec=item.get("tg_video_duration"),
                    )
                    stats["skipped_limit"] += 1
                continue

            stats["eligible"] += 1
            cached = get_cached_transcript(conn, channel, int(post_id))
            if cached is not None:
                c_status = cached["status"]
                if c_status == "ok" and (cached.get("transcript") or "").strip():
                    apply_transcript_to_item(item, cached["transcript"])
                    stats["cached"] += 1
                    continue
                if c_status == "no_tg_creds":
                    if not creds_ready:
                        stats["no_tg_creds"] += 1
                        continue
                    # Creds are now configured: fall through and retry!
                else:
                    # Terminal cached outcome (skipped_too_long / skipped_too_big / failed / empty).
                    continue

            if attempts >= cap:
                stats["skipped_cap"] += 1
                continue

            video_url = (item.get("tg_video_url") or "").strip()
            duration_sec = item.get("tg_video_duration")
            size_bytes: int | None = None

            if not video_url and not creds_ready:
                log.info(
                    "video_transcribe: %s/%s needs Telegram API (TG_API_ID/TG_API_HASH/TG_SESSION not set); skipping",
                    channel,
                    post_id,
                )
                save_transcript_cache(conn, channel, int(post_id), status="no_tg_creds", duration_sec=duration_sec)
                stats["no_tg_creds"] += 1
                continue

            attempts += 1
            with tempfile.TemporaryDirectory(prefix="tg_vid_") as tmp:
                tmp_dir = Path(tmp)
                video_path = tmp_dir / "video.mp4"
                audio_path = tmp_dir / "audio.mp3"

                downloaded = False
                dl_status = "failed"

                if video_url:
                    ok_a, status_a, sz_a = download_direct_video(video_url, video_path, user_agent=user_agent)
                    size_bytes = sz_a or size_bytes
                    if ok_a:
                        downloaded = True
                    elif status_a == "skipped_too_big":
                        save_transcript_cache(
                            conn, channel, int(post_id), status="skipped_too_big",
                            duration_sec=duration_sec, size_bytes=size_bytes,
                        )
                        stats["skipped_limit"] += 1
                        continue
                    else:
                        dl_status = status_a
                        log.info("video_transcribe: direct download failed for %s/%s (%s)", channel, post_id, status_a)

                if not downloaded:
                    if not creds_ready:
                        log.info(
                            "video_transcribe: %s/%s needs Telegram API fallback (TG_* not set); skipping",
                            channel,
                            post_id,
                        )
                        save_transcript_cache(conn, channel, int(post_id), status="no_tg_creds", duration_sec=duration_sec)
                        stats["no_tg_creds"] += 1
                        continue

                    ok_b, status_b, dur_b, sz_b = downloader.download(channel, int(post_id), video_path)
                    if dur_b is not None:
                        duration_sec = dur_b
                    if sz_b is not None:
                        size_bytes = sz_b
                    if ok_b:
                        downloaded = True
                    elif status_b in ("skipped_too_long", "skipped_too_big"):
                        save_transcript_cache(
                            conn, channel, int(post_id), status=status_b,
                            duration_sec=duration_sec, size_bytes=size_bytes,
                        )
                        stats["skipped_limit"] += 1
                        continue
                    else:
                        dl_status = status_b

                if not downloaded:
                    log.warning("video_transcribe: download failed for %s/%s: %s", channel, post_id, dl_status)
                    save_transcript_cache(
                        conn, channel, int(post_id), status="failed",
                        duration_sec=duration_sec, size_bytes=size_bytes, error=dl_status,
                    )
                    stats["failed"] += 1
                    continue

                try:
                    extract_audio(video_path, audio_path)
                    transcript, model_used = transcribe_audio_openai(audio_path, api_key=api_key)
                except Exception as exc:  # noqa: BLE001
                    log.warning("video_transcribe: transcription failed for %s/%s: %s", channel, post_id, exc)
                    save_transcript_cache(
                        conn, channel, int(post_id), status="failed",
                        duration_sec=duration_sec, size_bytes=size_bytes, error=str(exc),
                    )
                    stats["failed"] += 1
                    continue

                if not transcript:
                    save_transcript_cache(
                        conn, channel, int(post_id), status="empty",
                        duration_sec=duration_sec, size_bytes=size_bytes, model=model_used,
                    )
                    continue

                save_transcript_cache(
                    conn, channel, int(post_id), status="ok",
                    transcript=transcript, duration_sec=duration_sec, size_bytes=size_bytes, model=model_used,
                )
                apply_transcript_to_item(item, transcript)
                stats["transcribed"] += 1
                log.info(
                    "video_transcribe: %s/%s transcribed (%d chars, model=%s, dur=%ss)",
                    channel, post_id, len(transcript), model_used, duration_sec,
                )
    finally:
        if owns_downloader:
            downloader.close()

    return stats
