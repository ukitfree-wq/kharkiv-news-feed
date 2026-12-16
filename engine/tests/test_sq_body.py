"""Status Quo live chronicle with a short body must not take the sidebar card."""

from pathlib import Path

from newsfeed.extract import extract_article
from newsfeed.sq_body import sq_wrong_body_reason

FIXTURE = Path(__file__).parent / "fixtures" / "sq_live_short_body.html"
URL = "https://sq.com.ua/ukr/novini/16.12.2026/obstrili-xarkova-16-grudnya-de-buli-udari-ta-skilki-postrazdalix"
TITLE = "Обстріли Харкова 16 грудня: де були удари та скільки постраждалих"


class _Resp:
    status_code = 200
    url = URL
    text = FIXTURE.read_text(encoding="utf-8")
    encoding = "utf-8"
    apparent_encoding = "utf-8"


class _Sess:
    def get(self, url, timeout=None, allow_redirects=None):
        return _Resp()


def test_sq_short_live_body_does_not_take_editors_choice_card():
    item = extract_article(URL, _Sess(), timeout=10, min_text_chars=250, fallback_title=TITLE)
    text = item.get("content_text") or ""
    assert "низьку напругу" not in text
    assert "Росіяни двома ракетами атакували Київський район" in text


def test_sq_foreign_card_body_is_rejected():
    bad = {
        "source_url": URL,
        "title": TITLE,
        "content_text": (
            "Яка техніка першою вийде з ладу через низьку напругу в мережі та як її захистити "
            "15.12.2026, 16:06 Якщо ввечері чайник закипає довше, ніж зазвичай, холодильник клацає."
        ),
        "content_html": '<a href="https://www.sq.com.ua/ukr/novini/15.12.2026/yaka-texnika-persoyu-viide-z-ladu-cerez-nizku-naprugu-v-merezi-ta-yak-yiyi-zaxistiti">x</a>',
    }
    assert sq_wrong_body_reason(bad) == "wrong_body:sq_foreign_card"
    good = dict(bad, content_text="8:31 Росіяни двома ракетами атакували Київський район. Наслідки уточнюються.", content_html="")
    assert sq_wrong_body_reason(good) == ""
    other_site = dict(bad, source_url="https://www.057.ua/news/1")
    assert sq_wrong_body_reason(other_site) == ""
