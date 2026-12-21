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

Mirrored images (17.12.2026): GitHub Pages deploys 1-3 minutes after a push, so
importing sites that read the XML from this hosting could hit 404 on images
still served from github.io. For every news_feed.xml upload:
  1. mirrored image URLs of this feed (https://ukitfree-wq.github.io/
     kharkiv-news-feed/[<feed>/]img/<file>) are rewritten in the uploaded copy
     to https://kostopilnews.com/feedon/[<feed>/]img/<file> (the repo copy and
     GitHub Pages stay unchanged);
  2. BEFORE the XML: every referenced mirrored image that is not yet in the
     remote <feed>/img/ is uploaded from the repo's <feed>/img/ (atomic .tmp +
     rename). If a referenced image is neither local nor remote, the XML is not
     uploaded (the previous XML stays live);
  3. the XML is uploaded atomically;
  4. AFTER the XML: files in remote <feed>/img/ that the just-uploaded XML no
     longer references are deleted (only .jpg/.jpeg/.png/.webp/.gif files;
     .htaccess, .tmp and subdirectories are never touched). Pruning is skipped
     when the XML does not parse or has no <item>.
The generation itself keeps writing github.io URLs on purpose: the wave /
chronicle generator (attack_wave.py) recognises already mirrored images by the
github.io host.
Exit code 0 when everything was uploaded or the secrets are not configured,
1 when an upload failed.
"""
from __future__ import annotations

import ftplib
import os
import posixpath
import re
import ssl
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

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

PAGES_BASE = "https://ukitfree-wq.github.io/kharkiv-news-feed/"
HOSTING_BASE = "https://kostopilnews.com/feedon/"
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif")
_IMG_NAME = r"([A-Za-z0-9._-]+\.(?:jpe?g|png|webp|gif|JPE?G|PNG|WEBP|GIF))"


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


def feed_subdir(remote_rel: str) -> str | None:
    """'' for the root feed, 'odesa' for odesa/news_feed.xml, None if not a feed."""
    if posixpath.basename(remote_rel) != "news_feed.xml":
        return None
    return posixpath.dirname(remote_rel)


def mirror_prefixes(subdir: str) -> tuple[str, str]:
    mid = (subdir.strip("/") + "/") if subdir.strip("/") else ""
    return PAGES_BASE + mid + "img/", HOSTING_BASE + mid + "img/"


def rewrite_and_collect(xml_bytes: bytes, subdir: str) -> tuple[bytes, set[str], int, bool]:
    """Return (rewritten xml, referenced mirrored file names, item count, parsed_ok)."""
    pages, hosting = mirror_prefixes(subdir)
    text = xml_bytes.decode("utf-8")
    pat = re.compile("(?:" + "|".join(re.escape(p) for p in (pages, hosting)) + ")" + _IMG_NAME)
    names = set(pat.findall(text))
    text = text.replace(pages, hosting)
    try:
        root = ET.fromstring(xml_bytes)
        items = sum(1 for el in root.iter() if el.tag.rsplit("}", 1)[-1] in ("item", "entry"))
        parsed = True
    except ET.ParseError:
        items, parsed = 0, False
    return text.encode("utf-8"), names, items, parsed


def list_remote_files(ftp, img_rel: str) -> set[str]:
    """Basenames of entries in remote_dir/img_rel (cwd must be remote_dir on entry)."""
    base = ftp.pwd()
    try:
        try:
            ftp.cwd(img_rel)
        except ftplib.error_perm:
            return set()
        names: list[str] = []
        try:
            for name, facts in ftp.mlsd():
                if facts.get("type", "file") in ("cdir", "pdir"):
                    continue
                names.append(name if facts.get("type", "file") == "file" else name + "/")
        except (ftplib.Error, AttributeError, OSError):
            names = ftp.nlst()
        return {posixpath.basename(n.rstrip("/")) + ("/" if n.endswith("/") else "") for n in names
                if posixpath.basename(n.rstrip("/")) not in (".", "..")}
    finally:
        ftp.cwd(base)


def remote_size(ftp, path: str) -> int | None:
    try:
        return ftp.size(path)
    except Exception:  # noqa: BLE001 - SIZE not supported / error
        return None


def sync_images_before(ftp, local_img_dir: str, img_rel: str, names: set[str]) -> list[str]:
    """Upload referenced images missing on the remote. Returns names that are unavailable."""
    ensure_dir_from_base(ftp, img_rel)
    remote = list_remote_files(ftp, img_rel)
    missing = []
    for name in sorted(names):
        local = os.path.join(local_img_dir, name)
        have_local = os.path.isfile(local) and os.path.getsize(local) > 0
        if name in remote:
            if have_local:
                rsize = remote_size(ftp, posixpath.join(img_rel, name))
                if rsize is not None and rsize != os.path.getsize(local):
                    upload_atomic(ftp, local, posixpath.join(img_rel, name))
                    log(f"  re-uploaded image {img_rel}/{name} (size differed)")
            continue
        if not have_local:
            missing.append(name)
            continue
        upload_atomic(ftp, local, posixpath.join(img_rel, name))
        log(f"  uploaded image {img_rel}/{name} ({os.path.getsize(local)} bytes)")
    return missing


def ensure_dir_from_base(ftp, rel: str) -> None:
    base = ftp.pwd()
    try:
        ensure_dir(ftp, rel)
    finally:
        ftp.cwd(base)


def prune_images_after(ftp, img_rel: str, names: set[str]) -> int:
    remote = list_remote_files(ftp, img_rel)
    base = ftp.pwd()
    deleted = 0
    try:
        ftp.cwd(img_rel)
        for name in sorted(remote):
            if name.endswith("/"):
                continue  # subdirectory
            if not name.lower().endswith(IMAGE_EXT):
                continue  # .htaccess, .tmp, anything else
            if name in names:
                continue
            try:
                ftp.delete(name)
                deleted += 1
            except ftplib.Error as e:
                log(f"  WARNING: could not delete {img_rel}/{name}: {e}")
    except ftplib.error_perm:
        pass
    finally:
        ftp.cwd(base)
    if deleted:
        log(f"  pruned {deleted} stale image(s) from {img_rel}/")
    return deleted


class MissingImages(Exception):
    pass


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
        subdir = feed_subdir(rel)
        upload_src = local
        tmp_xml = None
        names: set[str] = set()
        items, parsed = 0, False
        if subdir is not None:
            with open(local, "rb") as fh:
                rewritten, names, items, parsed = rewrite_and_collect(fh.read(), subdir)
            fd, tmp_xml = tempfile.mkstemp(suffix=".xml")
            with os.fdopen(fd, "wb") as fh:
                fh.write(rewritten)
            upload_src = tmp_xml
            local_img_dir = os.path.join(os.path.dirname(os.path.abspath(local)), "img")
            img_rel = posixpath.join(subdir, "img") if subdir else "img"
        try:
          for attempt in range(1, ATTEMPTS + 1):
            ftp = None
            try:
                ftp, mode = connect(host, user, password, tls_mode)
                ensure_dir(ftp, remote_dir)
                if subdir is not None and names:
                    missing = sync_images_before(ftp, local_img_dir, img_rel, names)
                    if missing:
                        raise MissingImages(", ".join(missing[:10]))
                upload_atomic(ftp, upload_src, rel)
                log(f"uploaded {rel} ({os.path.getsize(upload_src)} bytes) via {mode}"
                    + (f"; {len(names)} mirrored image(s) served from hosting" if subdir is not None else ""))
                if subdir is not None:
                    if not parsed or items == 0:
                        log(f"  pruning of {img_rel}/ skipped: XML "
                            + ("does not parse" if not parsed else "has 0 items"))
                    else:
                        try:
                            prune_images_after(ftp, img_rel, names)
                        except Exception as e:  # noqa: BLE001 - pruning must not fail the upload
                            log(f"  WARNING: pruning {img_rel}/ failed: {type(e).__name__}: {str(e)[:160]}")
                ok = True
                break
            except MissingImages as e:
                log(f"ERROR: {rel} not uploaded: referenced mirrored image(s) missing locally and remotely: {e}")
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
        finally:
            if tmp_xml and os.path.exists(tmp_xml):
                os.remove(tmp_xml)
        if not ok:
            failed.append(rel)
    if failed:
        log("FTP upload FAILED for: " + ", ".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
