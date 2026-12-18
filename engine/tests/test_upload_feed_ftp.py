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


# --- mirrored images on the hosting (17.12.2026) -----------------------------

GH = "https://ukitfree-wq.github.io/kharkiv-news-feed/"
KH = "https://kostopilnews.com/feedon/"


class ImgFTP(FakeFTP):
    def mlsd(self):
        pre = self.cwd_.rstrip("/") + "/"
        out = [(".", {"type": "cdir"}), ("..", {"type": "pdir"})]
        for d in self.dirs:
            if d.startswith(pre) and d != self.cwd_ and "/" not in d[len(pre):]:
                out.append((d[len(pre):], {"type": "dir"}))
        for f in self.files:
            if f.startswith(pre) and "/" not in f[len(pre):]:
                out.append((f[len(pre):], {"type": "file"}))
        return out

    def size(self, p):
        return len(self.files[self._abs(p)])

    def delete(self, p):
        super().delete(p)
        self.log.append(("DELE", self._abs(p)))


def _feed(sub, imgs, items=1):
    pre = GH + (sub + "/" if sub else "") + "img/"
    body = "".join(
        f'<item><title>t{i}</title><enclosure url="{pre}{n}" type="image/jpeg"/>'
        f'<description>&lt;img src="{pre}{n}"/&gt;</description></item>'
        for i, n in enumerate(imgs))
    body += "<item><title>x</title></item>" * max(0, items - len(imgs))
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{body}</channel></rss>'.encode()


def _setup(monkeypatch, tmp_path, sub="kharkiv-primary"):
    set_env(monkeypatch, FEEDS_FTP_HOST="h", FEEDS_FTP_USER="u", FEEDS_FTP_PASS="p",
            FEEDS_FTP_REMOTE_DIR="/feedon")
    monkeypatch.chdir(tmp_path)
    d = tmp_path / sub if sub else tmp_path
    (d / "img").mkdir(parents=True, exist_ok=True)
    srv = ImgFTP()
    rimg = "/feedon/" + (sub + "/" if sub else "") + "img"
    srv.dirs |= {"/feedon", os.path.dirname(rimg) if sub else "/feedon", rimg}
    monkeypatch.setattr(mod, "connect", lambda *a, **k: (srv, "FTPS"))
    return d, srv, rimg


def test_images_uploaded_before_xml_and_urls_rewritten(monkeypatch, tmp_path):
    d, srv, rimg = _setup(monkeypatch, tmp_path)
    (d / "news_feed.xml").write_bytes(_feed("kharkiv-primary", ["aaaaaaaaaaaaaaaaaaaa.jpg", "bbbbbbbbbbbbbbbbbbbb.png"]))
    (d / "img" / "aaaaaaaaaaaaaaaaaaaa.jpg").write_bytes(b"A" * 10)
    (d / "img" / "bbbbbbbbbbbbbbbbbbbb.png").write_bytes(b"B" * 10)
    assert mod.main(["kharkiv-primary/news_feed.xml"]) == 0
    stored = [e[1] for e in srv.log if e[0] == "STOR"]
    xml_pos = stored.index("/feedon/kharkiv-primary/news_feed.xml.tmp")
    assert stored.index(rimg + "/aaaaaaaaaaaaaaaaaaaa.jpg.tmp") < xml_pos
    assert stored.index(rimg + "/bbbbbbbbbbbbbbbbbbbb.png.tmp") < xml_pos
    assert srv.files[rimg + "/aaaaaaaaaaaaaaaaaaaa.jpg"] == b"A" * 10
    xml = srv.files["/feedon/kharkiv-primary/news_feed.xml"].decode()
    assert GH + "kharkiv-primary/img/" not in xml
    assert xml.count(KH + "kharkiv-primary/img/aaaaaaaaaaaaaaaaaaaa.jpg") == 2
    # repo copy untouched
    assert GH.encode() in (d / "news_feed.xml").read_bytes()


def test_root_feed_uses_root_img(monkeypatch, tmp_path):
    d, srv, rimg = _setup(monkeypatch, tmp_path, sub="")
    (d / "news_feed.xml").write_bytes(_feed("", ["cccccccccccccccccccc.webp"]))
    (d / "img" / "cccccccccccccccccccc.webp").write_bytes(b"C")
    assert mod.main(["news_feed.xml"]) == 0
    assert rimg == "/feedon/img"
    assert srv.files["/feedon/img/cccccccccccccccccccc.webp"] == b"C"
    assert KH + "img/cccccccccccccccccccc.webp" in srv.files["/feedon/news_feed.xml"].decode()


def test_existing_remote_images_not_reuploaded(monkeypatch, tmp_path):
    d, srv, rimg = _setup(monkeypatch, tmp_path)
    (d / "news_feed.xml").write_bytes(_feed("kharkiv-primary", ["aaaaaaaaaaaaaaaaaaaa.jpg", "bbbbbbbbbbbbbbbbbbbb.png"]))
    (d / "img" / "aaaaaaaaaaaaaaaaaaaa.jpg").write_bytes(b"A" * 10)
    (d / "img" / "bbbbbbbbbbbbbbbbbbbb.png").write_bytes(b"B" * 10)
    srv.files[rimg + "/aaaaaaaaaaaaaaaaaaaa.jpg"] = b"A" * 10
    assert mod.main(["kharkiv-primary/news_feed.xml"]) == 0
    stored = [e[1] for e in srv.log if e[0] == "STOR"]
    assert rimg + "/aaaaaaaaaaaaaaaaaaaa.jpg.tmp" not in stored
    assert rimg + "/bbbbbbbbbbbbbbbbbbbb.png.tmp" in stored


def test_stale_images_deleted_after_xml_and_htaccess_kept(monkeypatch, tmp_path):
    d, srv, rimg = _setup(monkeypatch, tmp_path)
    (d / "news_feed.xml").write_bytes(_feed("kharkiv-primary", ["aaaaaaaaaaaaaaaaaaaa.jpg"]))
    (d / "img" / "aaaaaaaaaaaaaaaaaaaa.jpg").write_bytes(b"A")
    srv.files[rimg + "/aaaaaaaaaaaaaaaaaaaa.jpg"] = b"A"
    srv.files[rimg + "/dddddddddddddddddddd.jpg"] = b"old"
    srv.files[rimg + "/eeeeeeeeeeeeeeeeeeee.webp"] = b"old"
    srv.files[rimg + "/.htaccess"] = b"x"
    srv.files[rimg + "/ffffffffffffffffff.jpg.tmp"] = b"partial"
    srv.dirs.add(rimg + "/sub.jpg")
    assert mod.main(["kharkiv-primary/news_feed.xml"]) == 0
    ops = srv.log
    xml_rn = next(i for i, e in enumerate(ops) if e[0] == "RN" and e[2] == "/feedon/kharkiv-primary/news_feed.xml")
    dels = [i for i, e in enumerate(ops) if e[0] == "DELE"]
    assert dels and all(i > xml_rn for i in dels)
    assert rimg + "/dddddddddddddddddddd.jpg" not in srv.files
    assert rimg + "/eeeeeeeeeeeeeeeeeeee.webp" not in srv.files
    assert srv.files[rimg + "/aaaaaaaaaaaaaaaaaaaa.jpg"] == b"A"
    assert rimg + "/.htaccess" in srv.files
    assert rimg + "/ffffffffffffffffff.jpg.tmp" in srv.files
    assert rimg + "/sub.jpg" in srv.dirs


def test_invalid_or_empty_xml_skips_pruning(monkeypatch, tmp_path):
    d, srv, rimg = _setup(monkeypatch, tmp_path)
    srv.files[rimg + "/dddddddddddddddddddd.jpg"] = b"old"
    (d / "news_feed.xml").write_bytes(b"<rss><channel><item></channel>")
    assert mod.main(["kharkiv-primary/news_feed.xml"]) == 0
    assert rimg + "/dddddddddddddddddddd.jpg" in srv.files
    (d / "news_feed.xml").write_bytes(b'<?xml version="1.0"?><rss><channel><title>empty</title></channel></rss>')
    assert mod.main(["kharkiv-primary/news_feed.xml"]) == 0
    assert rimg + "/dddddddddddddddddddd.jpg" in srv.files
    assert not [e for e in srv.log if e[0] == "DELE"]


def test_missing_image_blocks_xml_upload(monkeypatch, tmp_path, capsys):
    d, srv, rimg = _setup(monkeypatch, tmp_path)
    srv.files["/feedon/kharkiv-primary/news_feed.xml"] = b"previous"
    (d / "news_feed.xml").write_bytes(_feed("kharkiv-primary", ["aaaaaaaaaaaaaaaaaaaa.jpg"]))
    assert mod.main(["kharkiv-primary/news_feed.xml"]) == 1
    assert srv.files["/feedon/kharkiv-primary/news_feed.xml"] == b"previous"
    # ...but fine when the image is already on the hosting
    srv.files[rimg + "/aaaaaaaaaaaaaaaaaaaa.jpg"] = b"A"
    assert mod.main(["kharkiv-primary/news_feed.xml"]) == 0
    assert srv.files["/feedon/kharkiv-primary/news_feed.xml"] != b"previous"


def test_other_hosts_img_paths_untouched(monkeypatch, tmp_path):
    d, srv, rimg = _setup(monkeypatch, tmp_path, sub="world")
    xml = _feed("world", []).replace(
        b"</channel>", b'<item><description>&lt;img src="https://zn.ua/img/abc.jpg"/&gt;</description></item></channel>')
    (d / "news_feed.xml").write_bytes(xml)
    assert mod.main(["world/news_feed.xml"]) == 0
    assert b"https://zn.ua/img/abc.jpg" in srv.files["/feedon/world/news_feed.xml"]
