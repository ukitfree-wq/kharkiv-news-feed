#!/usr/bin/env python3
"""Mirror published news_feed.xml files to the owner's hosting over FTP(S).

Used by .github/workflows/update-feed.yml right after each feed job publishes to
main (GitHub Pages stays the backup). Target: https://kostopilnews.com/feedon/

Environment:
  FEEDS_FTP_HOST        FTP server (required)
  FEEDS_FTP_USER        FTP login (required)
  FEEDS_FTP_PASS        FTP password (required; never printed)
  FEEDS_FTP_REMOTE_DIR  directory that maps to /feedon/ (default: public_html/feedon)
  FEEDS_FTP_TLS         auto (default: try explicit FTPS, fall back to plain FTP),
                        require (FTPS only) or off (plain FTP only)

Usage (from the repo root):
  python engine/ci/upload_feed_ftp.py odesa/news_feed.xml [more files ...]
  python engine/ci/upload_feed_ftp.py --all [--htaccess]

Each file keeps its repo-relative path under the remote directory
(odesa/news_feed.xml -> <remote>/odesa/news_feed.xml). Upload is atomic: the file
goes to <name>.tmp first and is then renamed over the live name, so a reader
never gets a half-written XML. Transient errors are retried 3 times.
Exit code 0 when everything was uploaded or the secrets are not configured,
1 when an upload failed.
"""
from __future__ import annotations

import ftplib
import os
import posixpath
import ssl
import sys
import time

ALL_FEEDS = [
    "news_feed.xml",
    "kharkiv-primary/news_feed.xml",
    "odesa/news_feed.xml",
    "odesa-primary/news_feed.xml",
    "dnipro/news_feed.xml",
    "dnipro-primary/news_feed.xml",
    "lviv/news_feed.xml",
    "world/news_feed.xml",
]
HTACCESS_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "feedon.htaccess")
ATTEMPTS = 3
BACKOFF = (5, 15)


def log(msg: str) -> None:
    print(msg, flush=True)


class _NoVerifyTLS(ftplib.FTP_TLS):
    """Explicit FTPS without certificate checks (some shared hosts present a
    certificate for another hostname); the transport is still encrypted."""

    def __init__(self, *a, **kw):
        kw.setdefault("context", ssl._create_unverified_context())
        super().__init__(*a, **kw)


def connect(host: str, user: str, password: str, tls_mode: str = "auto"):
    """Return (ftp, mode_label). Tries explicit FTPS first unless tls_mode == 'off'."""
    errors = []
    if tls_mode != "off":
        for cls, label in ((ftplib.FTP_TLS, "FTPS"), (_NoVerifyTLS, "FTPS (unverified cert)")):
            try:
                ftp = cls(timeout=60)
                ftp.connect(host, 21)
                ftp.auth()
                ftp.login(user, password)
                ftp.prot_p()
                ftp.set_pasv(True)
                return ftp, label
            except ssl.SSLError as e:
                errors.append(f"{label}: {type(e).__name__}")
                continue
            except ftplib.error_perm as e:
                # Login refused over TLS: plain FTP would refuse it too.
                raise
            except (ftplib.Error, OSError, EOFError) as e:
                errors.append(f"{label}: {type(e).__name__}: {str(e)[:120]}")
                break
        if tls_mode == "require":
            raise RuntimeError("FTPS connection failed: " + "; ".join(errors))
        log("FTPS not available (" + "; ".join(errors) + "); falling back to plain FTP")
    ftp = ftplib.FTP(timeout=60)
    ftp.connect(host, 21)
    ftp.login(user, password)
    ftp.set_pasv(True)
    return ftp, "plain FTP"


def ensure_dir(ftp, remote_dir: str) -> None:
    """cd into remote_dir (absolute or relative to the login dir), creating parts."""
    if remote_dir.startswith("/"):
        ftp.cwd("/")
    for part in [p for p in remote_dir.split("/") if p and p != "."]:
        try:
            ftp.cwd(part)
        except ftplib.error_perm:
            ftp.mkd(part)
            ftp.cwd(part)


def upload_atomic(ftp, local: str, remote_rel: str) -> None:
    base = ftp.pwd()
    try:
        d = posixpath.dirname(remote_rel)
        if d:
            ensure_dir(ftp, d)
        name = posixpath.basename(remote_rel)
        tmp = name + ".tmp"
        with open(local, "rb") as fh:
            ftp.storbinary("STOR " + tmp, fh)
        try:
            ftp.rename(tmp, name)
        except ftplib.error_perm:
            # Server refuses to rename over an existing file: remove, then rename.
            try:
                ftp.delete(name)
            except ftplib.error_perm:
                pass
            ftp.rename(tmp, name)
    finally:
        ftp.cwd(base)


def remote_name(path: str) -> str:
    rel = os.path.relpath(os.path.abspath(path), os.getcwd()).replace(os.sep, "/")
    if rel.startswith("../"):
        rel = os.path.basename(path)
    return rel


def main(argv: list[str]) -> int:
    host = os.environ.get("FEEDS_FTP_HOST", "").strip()
    user = os.environ.get("FEEDS_FTP_USER", "").strip()
    password = os.environ.get("FEEDS_FTP_PASS", "")
    remote_dir = os.environ.get("FEEDS_FTP_REMOTE_DIR", "").strip() or "public_html/feedon"
    tls_mode = os.environ.get("FEEDS_FTP_TLS", "auto").strip().lower() or "auto"
    if not (host and user and password):
        log("FTP upload skipped: FEEDS_FTP_HOST/USER/PASS not configured")
        return 0

    files: list[tuple[str, str]] = []
    if "--all" in argv:
        files = [(p, p) for p in ALL_FEEDS]
    for a in argv:
        if a.startswith("--"):
            continue
        files.append((a, remote_name(a)))
    if "--htaccess" in argv:
        files.append((HTACCESS_SRC, ".htaccess"))
    if not files:
        log("nothing to upload")
        return 0

    failed = []
    for local, rel in files:
        if not os.path.isfile(local) or os.path.getsize(local) == 0:
            log(f"WARNING: {local} missing or empty; not uploaded")
            failed.append(rel)
            continue
        ok = False
        for attempt in range(1, ATTEMPTS + 1):
            ftp = None
            try:
                ftp, mode = connect(host, user, password, tls_mode)
                ensure_dir(ftp, remote_dir)
                upload_atomic(ftp, local, rel)
                log(f"uploaded {rel} ({os.path.getsize(local)} bytes) via {mode}")
                ok = True
                break
            except Exception as e:  # noqa: BLE001 - report and retry
                msg = str(e).replace(password, "***")
                log(f"attempt {attempt}/{ATTEMPTS} failed for {rel}: {type(e).__name__}: {msg[:200]}")
                if attempt < ATTEMPTS:
                    time.sleep(BACKOFF[min(attempt - 1, len(BACKOFF) - 1)])
            finally:
                if ftp is not None:
                    try:
                        ftp.close()
                    except Exception:  # noqa: BLE001
                        pass
        if not ok:
            failed.append(rel)
    if failed:
        log("FTP upload FAILED for: " + ", ".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
