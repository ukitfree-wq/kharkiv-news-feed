"""Tests for engine/ci/upload_feed_ftp.py (FTP mirror of the feeds to the owner's hosting)."""
import importlib.util
import os
import ftplib

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = importlib.util.spec_from_file_location(
    "upload_feed_ftp", os.path.join(HERE, "..", "ci", "upload_feed_ftp.py"))
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


class FakeFTP:
    """Minimal in-memory FTP server: directories, files, rename rules."""

    def __init__(self, rename_over_existing=True, fail_times=0):
        self.dirs = {"/"}
        self.files = {}
        self.cwd_ = "/"
        self.rename_over_existing = rename_over_existing
        self.fail_times = fail_times
        self.log = []
        self.closed = False

    def _abs(self, p):
        if p.startswith("/"):
            return os.path.normpath(p)
        return os.path.normpath(os.path.join(self.cwd_, p))

    def pwd(self):
        return self.cwd_

    def cwd(self, p):
        a = self._abs(p)
        if a not in self.dirs:
            raise ftplib.error_perm("550 no such dir")
        self.cwd_ = a

    def mkd(self, p):
        self.dirs.add(self._abs(p))

    def storbinary(self, cmd, fh):
        if self.fail_times:
            self.fail_times -= 1
            raise OSError("connection reset")
        name = cmd.split(" ", 1)[1]
        self.files[self._abs(name)] = fh.read()
        self.log.append(("STOR", self._abs(name)))

    def rename(self, a, b):
        a, b = self._abs(a), self._abs(b)
        if b in self.files and not self.rename_over_existing:
            raise ftplib.error_perm("550 exists")
        self.files[b] = self.files.pop(a)
        self.log.append(("RN", a, b))

    def delete(self, p):
        a = self._abs(p)
        if a not in self.files:
            raise ftplib.error_perm("550 missing")
        del self.files[a]

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)


def set_env(monkeypatch, **kw):
    for k in ("FEEDS_FTP_HOST", "FEEDS_FTP_USER", "FEEDS_FTP_PASS", "FEEDS_FTP_REMOTE_DIR", "FEEDS_FTP_TLS"):
        monkeypatch.delenv(k, raising=False)
    for k, v in kw.items():
        monkeypatch.setenv(k, v)


def test_noop_without_secrets(monkeypatch, capsys):
    set_env(monkeypatch)
    called = []
    monkeypatch.setattr(mod, "connect", lambda *a, **k: called.append(1))
    assert mod.main(["--all"]) == 0
    assert not called
    assert "skipped" in capsys.readouterr().out


def test_atomic_upload_creates_dirs(monkeypatch, tmp_path):
    set_env(monkeypatch, FEEDS_FTP_HOST="h", FEEDS_FTP_USER="u", FEEDS_FTP_PASS="p",
            FEEDS_FTP_REMOTE_DIR="domains/site/public_html/feedon")
    monkeypatch.chdir(tmp_path)
    os.makedirs("odesa")
    (tmp_path / "odesa" / "news_feed.xml").write_bytes(b"<rss>new</rss>")
    srv = FakeFTP()
    srv.dirs |= {"/domains", "/domains/site", "/domains/site/public_html", "/domains/site/public_html/feedon"}
    srv.files["/domains/site/public_html/feedon/odesa/news_feed.xml"] = b"old"
    srv.dirs.add("/domains/site/public_html/feedon/odesa")
    monkeypatch.setattr(mod, "connect", lambda *a, **k: (srv, "FTPS"))
    assert mod.main(["odesa/news_feed.xml"]) == 0
    base = "/domains/site/public_html/feedon/odesa/"
    assert srv.files[base + "news_feed.xml"] == b"<rss>new</rss>"
    assert base + "news_feed.xml.tmp" not in srv.files
    assert srv.log[0] == ("STOR", base + "news_feed.xml.tmp")
    assert srv.log[1][0] == "RN"


def test_rename_when_server_refuses_overwrite(tmp_path):
    srv = FakeFTP(rename_over_existing=False)
    srv.files["/news_feed.xml"] = b"old"
    f = tmp_path / "news_feed.xml"
    f.write_bytes(b"new")
    mod.upload_atomic(srv, str(f), "news_feed.xml")
    assert srv.files["/news_feed.xml"] == b"new"


def test_retry_then_success(monkeypatch, tmp_path, capsys):
    set_env(monkeypatch, FEEDS_FTP_HOST="h", FEEDS_FTP_USER="u", FEEDS_FTP_PASS="secretpw",
            FEEDS_FTP_REMOTE_DIR="/feedon")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "news_feed.xml").write_bytes(b"<rss/>")
    srv = FakeFTP(fail_times=2)
    monkeypatch.setattr(mod, "connect", lambda *a, **k: (srv, "FTPS"))
    assert mod.main(["news_feed.xml"]) == 0
    assert srv.files["/feedon/news_feed.xml"] == b"<rss/>"


def test_failure_exit_code_and_no_password_leak(monkeypatch, tmp_path, capsys):
    set_env(monkeypatch, FEEDS_FTP_HOST="h", FEEDS_FTP_USER="u", FEEDS_FTP_PASS="secretpw")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "news_feed.xml").write_bytes(b"<rss/>")

    def boom(*a, **k):
        raise OSError("login problem with secretpw")

    monkeypatch.setattr(mod, "connect", boom)
    assert mod.main(["news_feed.xml"]) == 1
    out = capsys.readouterr().out
    assert "secretpw" not in out
    assert out.count("attempt") == 3


def test_all_feeds_list():
    assert len(mod.ALL_FEEDS) == 8
    assert os.path.isfile(mod.HTACCESS_SRC)
