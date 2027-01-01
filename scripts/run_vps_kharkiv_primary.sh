#!/usr/bin/env bash
# run_vps_kharkiv_primary.sh — build the "Харків — першоджерела" (kharkiv-primary) feed
# directly on the 1svobodnyi.kh.ua VPS, once per minute from /etc/cron.d/kharkiv-primary.
#
# Installed by scripts/install_vps_kharkiv_primary.sh into
#   /opt/kharkiv-primary/repo      (clone of ukitfree-wq/kharkiv-news-feed, branch main)
#   /opt/kharkiv-primary/venv      (Python >= 3.12 + engine/requirements.txt)
#   /opt/kharkiv-primary/state.db  (own dedup history, seeded from origin/state-kharkiv-primary)
#
# It runs EXACTLY the GitHub Actions job "update-kharkiv-primary"
# (.github/workflows/update-feed.yml):
#   cd engine && NEWSFEED_CONFIG=regions/kharkiv-primary/config.yaml python -m newsfeed
# with TZ=UTC, PYTHONUNBUFFERED=1, HF_HUB_DISABLE_TELEMETRY=1 and (optionally)
# OPENAI_API_KEY / TG_API_ID / TG_API_HASH / TG_SESSION for video transcription.
#
# The output XML is published as a plain file in the WordPress root:
#   /home/svobodnyi/htdocs/1svobodnyi.kh.ua/feed-kharkiv-primary.xml
# (NEVER a /feed/ folder: that would break the WordPress /feed/ rewrite.)
# Mirrored photos are published next to it in feed-kharkiv-primary-img/.
#
# Optional overrides (in /etc/kharkiv-primary.env or the environment):
#   SITE_ROOT, SITE_USER, FEED_OUTPUT, FEED_PUBLIC_BASE, IMAGE_DIR, TRIGGER_WP_CRON (1/0),
#   PHP_BIN, GIT_PULL_INTERVAL (s, default 3600), PEER_REFRESH_INTERVAL (s, default 240),
#   COMPACT_INTERVAL (s, default 86400), RUN_TIMEOUT (s, default 540).
set -uo pipefail
umask 022

main() {
BASE_DIR="${BASE_DIR:-/opt/kharkiv-primary}"
REPO_DIR="$BASE_DIR/repo"
VENV_DIR="$BASE_DIR/venv"
STATE_DB="$BASE_DIR/state.db"
ENV_FILE="${ENV_FILE:-/etc/kharkiv-primary.env}"
LOCK_FILE="${LOCK_FILE:-/run/kharkiv-primary.lock}"

# Secrets / overrides: parsed as KEY=VALUE lines (never executed as shell code).
if [[ -r "$ENV_FILE" ]]; then
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ "$line" =~ ^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]] || continue
    key="${BASH_REMATCH[2]}"; val="${BASH_REMATCH[3]}"
    val="${val%$'\r'}"
    if [[ "$val" =~ ^\"(.*)\"$ || "$val" =~ ^\'(.*)\'$ ]]; then val="${BASH_REMATCH[1]}"; fi
    export "$key=$val"
  done < "$ENV_FILE"
fi

SITE_ROOT="${SITE_ROOT:-/home/svobodnyi/htdocs/1svobodnyi.kh.ua}"
SITE_USER="${SITE_USER:-svobodnyi}"
FEED_OUTPUT="${FEED_OUTPUT:-$SITE_ROOT/feed-kharkiv-primary.xml}"
IMAGE_DIR="${IMAGE_DIR:-$SITE_ROOT/feed-kharkiv-primary-img}"
FEED_PUBLIC_BASE="${FEED_PUBLIC_BASE:-https://1svobodnyi.kh.ua}"
TRIGGER_WP_CRON="${TRIGGER_WP_CRON:-1}"
PHP_BIN="${PHP_BIN:-php}"
GIT_PULL_INTERVAL="${GIT_PULL_INTERVAL:-3600}"
PEER_REFRESH_INTERVAL="${PEER_REFRESH_INTERVAL:-240}"
COMPACT_INTERVAL="${COMPACT_INTERVAL:-86400}"
RUN_TIMEOUT="${RUN_TIMEOUT:-540}"

GH_IMG_BASE="https://ukitfree-wq.github.io/kharkiv-news-feed/kharkiv-primary/img/"
LOCAL_IMG_BASE="${FEED_PUBLIC_BASE%/}/$(basename "$IMAGE_DIR")/"

ts() { TZ=Europe/Kyiv date '+%Y-%m-%d %H:%M:%S'; }
log() { echo "[$(ts)] $*"; }

# Low CPU + idle I/O priority, so WordPress / MariaDB always come first.
if [[ -z "${KHARKIV_PRIMARY_LOWPRIO:-}" ]]; then
  export KHARKIV_PRIMARY_LOWPRIO=1
  if command -v ionice >/dev/null 2>&1; then
    exec nice -n 10 ionice -c3 "$0" "$@"
  fi
  exec nice -n 10 "$0" "$@"
fi

# Never let two runs overlap (a slow run just makes the next minute skip).
[[ -d "$(dirname "$LOCK_FILE")" && -w "$(dirname "$LOCK_FILE")" ]] || LOCK_FILE="$BASE_DIR/.lock"
exec 9>"$LOCK_FILE" || { log "ERROR: cannot open lock $LOCK_FILE"; exit 1; }
flock -n 9 || exit 0

PY="$VENV_DIR/bin/python"
[[ -x "$PY" ]] || { log "ERROR: venv python missing: $PY (run install_vps_kharkiv_primary.sh)"; exit 1; }
[[ -d "$REPO_DIR/.git" ]] || { log "ERROR: repo missing: $REPO_DIR"; exit 1; }

# due <marker> <seconds>: true if the marker is missing or older than <seconds>
due() {
  local m="$1" s="$2" now mt
  [[ -e "$m" ]] || return 0
  now=$(date +%s); mt=$(stat -c %Y "$m" 2>/dev/null || echo 0)
  (( now - mt >= s ))
}

git_repo() { GIT_TERMINAL_PROMPT=0 git -C "$REPO_DIR" -c safe.directory="$REPO_DIR" "$@"; }
export -f git_repo 2>/dev/null || true
export REPO_DIR

# ---------------------------------------------------------------- hourly code update
if due "$BASE_DIR/.last_git_pull" "$GIT_PULL_INTERVAL"; then
  touch "$BASE_DIR/.last_git_pull"
  old_head=$(git_repo rev-parse HEAD 2>/dev/null)
  # fp/kharkiv.json may be refreshed from origin below; reset it so it never blocks the pull
  git_repo checkout -q -- fp/kharkiv.json 2>/dev/null || true
  if git_repo diff --quiet && git_repo diff --cached --quiet; then
    # shallow update: fetch only the latest main commit and point the checkout at it,
    # so the clone never grows beyond ~one snapshot of the repo
    if timeout 120 bash -c 'git_repo fetch -q --depth 1 origin main && git_repo reset -q --hard FETCH_HEAD'; then
      new_head=$(git_repo rev-parse HEAD 2>/dev/null)
      [[ "$old_head" != "$new_head" ]] && log "git pull: updated ${old_head:0:8} -> ${new_head:0:8}"
    else
      log "WARN: git pull --ff-only failed; continuing with current code"
    fi
  else
    log "WARN: local changes in $REPO_DIR; skipping git pull"
  fi
  req_hash=$(sha256sum "$REPO_DIR/engine/requirements.txt" 2>/dev/null | cut -d' ' -f1)
  if [[ -n "$req_hash" && "$req_hash" != "$(cat "$BASE_DIR/.requirements.sha256" 2>/dev/null)" ]]; then
    if timeout 600 "$PY" -m pip install --disable-pip-version-check -q -r "$REPO_DIR/engine/requirements.txt"; then
      echo "$req_hash" > "$BASE_DIR/.requirements.sha256"
      log "pip: engine/requirements.txt changed, dependencies reinstalled"
    else
      log "WARN: pip install failed"
    fi
  fi
fi

# --------------------------------------- fresh peer fingerprints (cross-feed dedup)
# The Kharkiv media job on GitHub Actions commits fp/kharkiv.json to main every few
# minutes. Refresh just that file so cross-feed dedup (one event never in both feeds
# of 1svobodnyi.kh.ua) sees the media feed as fresh as the GitHub job does.
if due "$BASE_DIR/.last_peer_refresh" "$PEER_REFRESH_INTERVAL"; then
  touch "$BASE_DIR/.last_peer_refresh"
  if timeout 60 bash -c 'git_repo fetch -q --depth 1 --no-tags origin main'; then
    tmp_fp=$(mktemp "$REPO_DIR/fp/.kharkiv.json.XXXXXX" 2>/dev/null || true)
    if [[ -n "$tmp_fp" ]] && git_repo show FETCH_HEAD:fp/kharkiv.json > "$tmp_fp" 2>/dev/null && [[ -s "$tmp_fp" ]]; then
      chmod 644 "$tmp_fp"; mv -f "$tmp_fp" "$REPO_DIR/fp/kharkiv.json"
    elif [[ -n "$tmp_fp" ]]; then
      rm -f "$tmp_fp"
    fi
  fi
fi

# ---------------------------------------------------------------- state.db location
mkdir -p "$REPO_DIR/engine/data/kharkiv-primary"
DB_LINK="$REPO_DIR/engine/data/kharkiv-primary/state.db"
if [[ ! -L "$DB_LINK" || "$(readlink "$DB_LINK")" != "$STATE_DB" ]]; then
  rm -f "$DB_LINK"; ln -s "$STATE_DB" "$DB_LINK"
fi
[[ -s "$STATE_DB" ]] || log "WARN: $STATE_DB missing/empty; starting with empty history"

# ---------------------------------------------------------------- run the engine
export TZ=UTC PYTHONUNBUFFERED=1 HF_HUB_DISABLE_TELEMETRY=1
export NEWSFEED_CONFIG="regions/kharkiv-primary/config.yaml"
export HF_HOME="${HF_HOME:-$BASE_DIR/hf-cache}"
ENGINE_OUT="$REPO_DIR/engine/output/kharkiv-primary/feed.xml"
STAGING_IMG="$REPO_DIR/engine/output/kharkiv-primary/img"
PUBLIC_IMG="$REPO_DIR/kharkiv-primary/img"

start=$(date +%s)
run_log=$(mktemp)
( cd "$REPO_DIR/engine" && timeout "$RUN_TIMEOUT" "$PY" -m newsfeed ) >"$run_log" 2>&1
rc=$?
if (( rc != 0 )); then
  log "ERROR: engine exited with code $rc"
  tail -n 25 "$run_log" | sed 's/^/    /'
  rm -f "$run_log"
  exit 1
fi
engine_summary=$(grep -E 'video_transcribe: .*(transcribed|ok)' "$run_log" | tail -n 1 | cut -c1-200)
rm -f "$run_log"

if [[ ! -s "$ENGINE_OUT" ]]; then
  log "ERROR: engine produced no output ($ENGINE_OUT); keeping previous feed"
  exit 1
fi

# ---------------------------------------------------------------- images
# Telegram CDN links expire, so the engine mirrors photos and links them as
# https://ukitfree-wq.github.io/.../kharkiv-primary/img/<sha1>.jpg — files that GitHub
# Actions commits only minutes later. On the VPS the mirrored files are published
# into $IMAGE_DIR and the feed points at them, so photos are available instantly.
mkdir -p "$IMAGE_DIR"
for d in "$PUBLIC_IMG" "$STAGING_IMG"; do
  [[ -d "$d" ]] || continue
  for f in "$d"/*; do
    [[ -f "$f" ]] || continue
    b=$(basename "$f")
    if [[ ! -f "$IMAGE_DIR/$b" || "$f" -nt "$IMAGE_DIR/$b" ]]; then
      cp -f "$f" "$IMAGE_DIR/.$b.tmp" && chmod 644 "$IMAGE_DIR/.$b.tmp" && mv -f "$IMAGE_DIR/.$b.tmp" "$IMAGE_DIR/$b"
    fi
  done
done
# prune published images older than 7 days (the feed keeps at most 2 days)
find "$IMAGE_DIR" -maxdepth 1 -type f -mtime +7 -delete 2>/dev/null || true

WORK_DIR=$(dirname "$FEED_OUTPUT")
TMP_FEED=$(mktemp "$WORK_DIR/.feed-kharkiv-primary.XXXXXX") || { log "ERROR: cannot write to $WORK_DIR"; exit 1; }
trap 'rm -f "$TMP_FEED" "$TMP_FEED".ids.old "$TMP_FEED".ids.new' EXIT

"$PY" - "$ENGINE_OUT" "$TMP_FEED" "$IMAGE_DIR" "$GH_IMG_BASE" "$LOCAL_IMG_BASE" <<'PYEOF'
import re, sys, pathlib
src, dst, img_dir, gh_base, local_base = sys.argv[1:6]
xml = pathlib.Path(src).read_text(encoding="utf-8")
have = {p.name for p in pathlib.Path(img_dir).iterdir() if p.is_file()}
def repl(m):
    return local_base + m.group(1) if m.group(1) in have else m.group(0)
xml = re.sub(re.escape(gh_base) + r"([0-9a-f]{20}\.(?:jpg|png|webp|gif))", repl, xml)
pathlib.Path(dst).write_text(xml, encoding="utf-8")
PYEOF

# validate: non-empty, well-formed XML with an <rss> root
if [[ ! -s "$TMP_FEED" ]] || ! grep -q '<rss' "$TMP_FEED" || ! grep -q '</rss>' "$TMP_FEED" \
   || ! "$PY" -c 'import sys, xml.etree.ElementTree as ET; sys.exit(0 if ET.parse(sys.argv[1]).getroot().tag == "rss" else 1)' "$TMP_FEED"; then
  log "ERROR: generated feed is empty or invalid XML; keeping previous feed"
  exit 1
fi
items=$(grep -c '<item>' "$TMP_FEED" || true)

# ---------------------------------------------------------------- new-item detection
# Compare the sets of item ids (guid, falling back to link). <lastBuildDate> and other
# channel metadata change on every run and are ignored, so wp-cron fires only on real news.
ids_of() {
  "$PY" - "$1" <<'PYEOF'
import sys, xml.etree.ElementTree as ET
try:
    root = ET.parse(sys.argv[1]).getroot()
except Exception:
    sys.exit(0)
ids = set()
for it in root.iter("item"):
    v = (it.findtext("guid") or "").strip() or (it.findtext("link") or "").strip()
    if v:
        ids.add(v)
print("\n".join(sorted(ids)))
PYEOF
}
ids_of "$FEED_OUTPUT" > "$TMP_FEED.ids.old" 2>/dev/null || : > "$TMP_FEED.ids.old"
ids_of "$TMP_FEED" > "$TMP_FEED.ids.new"
new_count=$(comm -13 <(sort -u "$TMP_FEED.ids.old") <(sort -u "$TMP_FEED.ids.new") | grep -c . || true)

changed=1
if [[ -f "$FEED_OUTPUT" ]] && cmp -s "$TMP_FEED" "$FEED_OUTPUT"; then changed=0; fi
if (( changed )); then
  chmod 644 "$TMP_FEED"
  chown "$SITE_USER:$SITE_USER" "$TMP_FEED" 2>/dev/null || log "WARN: chown $SITE_USER failed for feed"
  mv -f "$TMP_FEED" "$FEED_OUTPUT"
fi
chown -R "$SITE_USER:$SITE_USER" "$IMAGE_DIR" 2>/dev/null || true

# ---------------------------------------------------------------- trigger WP cron
if (( new_count > 0 )) && [[ "$TRIGGER_WP_CRON" == "1" ]]; then
  if [[ -f "$SITE_ROOT/wp-cron.php" ]]; then
    if [[ "$(id -u)" == "0" ]] && id "$SITE_USER" >/dev/null 2>&1; then
      su -s /bin/bash "$SITE_USER" -c "cd '$SITE_ROOT' && '$PHP_BIN' '$SITE_ROOT/wp-cron.php'" >/dev/null 2>&1 &
    else
      ( cd "$SITE_ROOT" && "$PHP_BIN" "$SITE_ROOT/wp-cron.php" ) >/dev/null 2>&1 &
    fi
    log "new items: $new_count -> triggered wp-cron.php"
  else
    log "WARN: $SITE_ROOT/wp-cron.php not found; wp-cron not triggered"
  fi
fi

# ---------------------------------------------------------------- daily compact
if due "$BASE_DIR/.last_compact" "$COMPACT_INTERVAL"; then
  touch "$BASE_DIR/.last_compact"
  if ( cd "$REPO_DIR/engine" && timeout 300 "$PY" -m ci.compact "$STATE_DB" ) >/dev/null 2>&1; then
    log "compact: state.db $(du -h "$STATE_DB" 2>/dev/null | cut -f1)"
  else
    log "WARN: compact failed"
  fi
fi

dur=$(( $(date +%s) - start ))
if (( new_count > 0 )) || (( changed )) || [[ "${VERBOSE:-0}" == "1" ]]; then
  log "ok: ${items} items, ${new_count} new, feed $( (( changed )) && echo updated || echo unchanged), ${dur}s${engine_summary:+ | $engine_summary}"
fi
exit 0
}

# Parse the whole file before running: the hourly git pull may replace this script.
main "$@"
exit $?
