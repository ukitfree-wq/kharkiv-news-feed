# Kharkiv news feed

Merged RSS 2.0 feed of Kharkiv-region news from local outlets.

- Live feed (GitHub Pages): https://ukitfree-wq.github.io/kharkiv-news-feed/news_feed.xml
- Raw file: https://raw.githubusercontent.com/ukitfree-wq/kharkiv-news-feed/main/news_feed.xml
- Odesa city and oblast feed (same engine and rules): https://ukitfree-wq.github.io/kharkiv-news-feed/odesa/news_feed.xml
- Dnipro city and Dnipropetrovsk oblast feed (same engine and rules): https://ukitfree-wq.github.io/kharkiv-news-feed/dnipro/news_feed.xml
- Lviv city and Lviv oblast feed (same engine and rules, no Suspilne source): https://ukitfree-wq.github.io/kharkiv-news-feed/lviv/news_feed.xml
- Ukraine and world feed (national outlets, every headline, for 1bpost.com): https://ukitfree-wq.github.io/kharkiv-news-feed/world/news_feed.xml

## How it is updated

`.github/workflows/update-feed.yml` runs the aggregator in `engine/` on GitHub Actions.
It is triggered every 5 minutes by an external cron (cron-job.org calling the
`workflow_dispatch` API), with a `schedule` trigger as a backup.

- `engine/feeds.yaml`: source feeds (add, remove or disable)
- `engine/config.yaml`: region, 30-minute intake window, retention, dedup thresholds
- `engine/title_keywords.txt`: a story is kept only if its title contains one of these words
- Dedup state (`state.db`) lives on the `state` branch as a single commit and is
  restored and saved on every run, so a story is never added twice.
- The published feed keeps the 30 newest items (`feed_retention.max_items` in
  each region's config). Dedup history is not trimmed by this cap, so a story
  that has left the feed is not published again. Mirrored images stay on GitHub
  Pages after their item leaves the feed, because importing sites may still use
  those URLs.
- An item is published only if it has a lead image (the RSS enclosure). A source
  with no photo is stored as `no_image` and stays out of the feed. If scraping
  or image mirroring fails, the item stays `pending_image` and is retried on
  later runs while it is still inside the 30-minute intake window. Imageless
  items do not occupy a dedup slot: a later duplicate that has an image can
  still be published. The same rule applies to the Odesa, Dnipro and Lviv feeds.
- Feed commits on `main` are squashed once a day to keep the repository small.

### Videos from social networks

Some sources re-upload a Telegram (or YouTube, Instagram, …) video to their own
player, which the feed cannot carry, and cite the original post in the text. The
user's WordPress sites turn a bare post URL alone in a paragraph into an embed
widget, so the feed puts that post there instead (`engine/newsfeed/social_video.py`):

- A video is a `<video>` tag, a JS player (video.js, Plyr, JW Player, MediaElement,
  `data-video…` containers) or an unknown video iframe in the article body. If the
  page only declares a video (og:video, twitter:player, schema.org VideoObject) and
  the body has no video or embed, the post goes after the first paragraph, and only
  from Telegram, YouTube, TikTok, Instagram or Facebook.
- A candidate is a post-level link in the article text or links: `t.me/<channel>/<id>`
  (`telegram.me` and `t.me/s/…` are normalized), YouTube watch/shorts/youtu.be,
  Instagram p/reel/tv, Facebook videos/reel/posts/watch/share and fb.watch, X/Twitter
  status, TikTok video, Threads post. Channel homepages and subscribe/promo lines
  never qualify.
- Each video takes a candidate within 3 blocks of it (8 if that line mentions
  video, e.g. «Відео: …»), Telegram first, then the nearest. A distant link is used only
  when it is the article's only social post, so live blogs do not mix stories. At
  most 2 per article; a URL that is already an embed is not repeated. A video with
  no candidate stays as it was.
- The URL replaces the video as plain text: `<p>https://t.me/channel/123</p>`, with no `<a>`.
- Telegram post widgets (`<script data-telegram-post>`) and `t.me/…?embed=1` iframes
  also become a bare `t.me` URL. Before this change they were dropped or turned into a link.

`Probe sources` (manual workflow) checks that every source can be fetched and scraped.

## Regions

The workflow runs one job per region in parallel; a failing region does not stop the others.

| Region | Config | State branch | Published file |
|---|---|---|---|
| Kharkiv | `engine/config.yaml`, `engine/feeds.yaml`, `engine/title_keywords.txt` | `state` | `news_feed.xml` |
| Odesa | `engine/regions/odesa/` (`config.yaml`, `feeds.yaml`, `title_keywords.txt`, `title_guards.txt`) | `state-odesa` | `odesa/news_feed.xml` |
| Dnipro | `engine/regions/dnipro/` (`config.yaml`, `feeds.yaml`, `title_keywords.txt`, `title_guards.txt`) | `state-dnipro` | `dnipro/news_feed.xml` |
| Lviv | `engine/regions/lviv/` (`config.yaml`, `feeds.yaml`, `title_keywords.txt`, `title_guards.txt`) | `state-lviv` | `lviv/news_feed.xml` |
| Ukraine and world | `engine/regions/world/` (`config.yaml`, `feeds.yaml`) | `state-world` | `world/news_feed.xml` |

A region config is selected with `NEWSFEED_CONFIG=regions/<name>/config.yaml` (relative to `engine/`).
Region-only options: `title_keyword_guards_file` (regexes for headline phrases that must not count
as a keyword hit, e.g. "Подільський район Києва"), `site_overrides` (per-site profile changes),
and in `dedup.semantic`: `incident_places`, `incident_city_prefixes`, `incident_weapons_extra`,
`incident_targets_extra`, `entity_stop_extra`, `digest_title_re`, `topic_rules`.
`engine/ci/publish.sh` takes `STATE_BRANCH`, `STATE_DB`, `FEED_SRC`, `FEED_DEST`, `FEED_LABEL`
and `SQUASH` (only the Kharkiv job squashes the daily history).

Options used only by the world feed (other regions leave them unset, so their output is unchanged):
- `title_keyword_filter: false`: take every headline instead of matching `title_keywords_file`.
- `title_exclude_re` / `exclude_url_re` (region-wide) and `exclude_url_re` per feed in `feeds.yaml`:
  skip betting tips, horoscopes, lotteries, live blogs and text broadcasts (stored as `filtered_keyword`).
- `min_article_chars`: articles with less text and fewer than 3 photos get the terminal status
  `too_short`. They never reach the feed and never count as a dedup reference.
- `source_metadata: true`: every item gets `<nfs:source name url published/>`, plus one `<nfs:also .../>`
  for each other publisher whose copy of the same story was dropped as a duplicate. The namespace is
  `https://ukitfree-wq.github.io/kharkiv-news-feed/ns/sources/1.0`.

### 048.ua relay

www.048.ua returns HTTP 403 to GitHub Actions runners. `engine/ci/feedproxy-048.php` is a
small PHP relay for the user's own web hosting: it only fetches `https://www.048.ua/…` and
`https://048.ua/…`, requires the shared key in the `X-Proxy-Key` header (the copy in the repo has
a placeholder and refuses every request), caches responses for 60 s and gzips its replies.
When the Actions secrets `PROXY_048_URL` (full URL of the uploaded PHP file) and `PROXY_048_KEY`
are both set, the Odesa job routes 048.ua's feed, JSON API and article pages through it
(`engine/newsfeed/proxy.py`); otherwise it fetches directly. Image URLs in the feed stay on
`s.048.ua`.
