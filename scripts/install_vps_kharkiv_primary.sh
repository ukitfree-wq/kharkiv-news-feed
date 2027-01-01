#!/usr/bin/env bash
# install_vps_kharkiv_primary.sh — idempotent installer: run the kharkiv-primary feed
# ("Харків — першоджерела") every minute directly on the 1svobodnyi.kh.ua VPS
# (Ubuntu 22.04/24.04, CloudPanel). Safe to re-run: it never overwrites secrets in
# /etc/kharkiv-primary.env and never replaces an existing /opt/kharkiv-primary/state.db.
#
#   curl -fsSL https://raw.githubusercontent.com/ukitfree-wq/kharkiv-news-feed/main/scripts/install_vps_kharkiv_primary.sh | bash
#
# Result:
#   /opt/kharkiv-primary/repo                     code (auto-updated from GitHub hourly)
#   /opt/kharkiv-primary/venv                     Python >= 3.12 environment
#   /opt/kharkiv-primary/state.db                 dedup history
#   /etc/kharkiv-primary.env                      optional secrets (chmod 600)
#   /etc/cron.d/kharkiv-primary                   every-minute run
#   /etc/logrotate.d/kharkiv-primary              log rotation
#   /home/svobodnyi/htdocs/1svobodnyi.kh.ua/feed-kharkiv-primary.xml   the feed
set -euo pipefail

if [[ "$(id -u)" != "0" ]]; then
  echo "ERROR: run as root" >&2; exit 1
fi

BASE_DIR=/opt/kharkiv-primary
REPO_URL=https://github.com/ukitfree-wq/kharkiv-news-feed.git
REPO_DIR="$BASE_DIR/repo"
VENV_DIR="$BASE_DIR/venv"
STATE_DB="$BASE_DIR/state.db"
ENV_FILE=/etc/kharkiv-primary.env
SITE_ROOT=/home/svobodnyi/htdocs/1svobodnyi.kh.ua
SITE_USER=svobodnyi
FEED_OUTPUT="$SITE_ROOT/feed-kharkiv-primary.xml"
LOG_FILE=/var/log/kharkiv-primary.log

say() { echo "==> $*"; }

# ---------------------------------------------------------------- OS packages
say "Checking OS packages"
export DEBIAN_FRONTEND=noninteractive
missing=()
for pkg in git curl ffmpeg python3 python3-venv python3-pip util-linux logrotate ca-certificates; do
  dpkg -s "$pkg" >/dev/null 2>&1 || missing+=("$pkg")
done
command -v flock >/dev/null 2>&1 || missing+=(util-linux)
if (( ${#missing[@]} )); then
  say "Installing: ${missing[*]}"
  apt-get update -q
  apt-get install -y -q "${missing[@]}"
fi

# The engine pins numpy 2.5 / uses Python 3.13 on GitHub Actions; numpy needs Python >= 3.12.
py_ok() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1; }
PYBIN=""
for c in python3.13 python3.12 python3; do
  if command -v "$c" >/dev/null 2>&1 && py_ok "$c"; then PYBIN=$(command -v "$c"); break; fi
done
if [[ -z "$PYBIN" ]]; then
  say "Python >= 3.12 not found; installing python3.12"
  if ! apt-get install -y -q python3.12 python3.12-venv; then
    . /etc/os-release
    if [[ "${ID:-}" == "ubuntu" ]]; then
      apt-get install -y -q software-properties-common
      add-apt-repository -y ppa:deadsnakes/ppa
      apt-get update -q
      apt-get install -y -q python3.12 python3.12-venv
    fi
  fi
  for c in python3.13 python3.12; do
    if command -v "$c" >/dev/null 2>&1 && py_ok "$c"; then PYBIN=$(command -v "$c"); break; fi
  done
fi
[[ -n "$PYBIN" ]] || { echo "ERROR: need Python >= 3.12" >&2; exit 1; }
say "Using $PYBIN ($($PYBIN -V 2>&1))"

mkdir -p "$BASE_DIR" "$BASE_DIR/hf-cache"

# ---------------------------------------------------------------- code
if [[ -d "$REPO_DIR/.git" ]]; then
  say "Updating $REPO_DIR"
  git -C "$REPO_DIR" -c safe.directory="$REPO_DIR" checkout -q -- fp/kharkiv.json 2>/dev/null || true
  # shallow: only the latest main commit, never the full (multi-GB) history
  if GIT_TERMINAL_PROMPT=0 git -C "$REPO_DIR" -c safe.directory="$REPO_DIR" fetch -q --depth 1 origin main; then
    git -C "$REPO_DIR" -c safe.directory="$REPO_DIR" reset -q --hard FETCH_HEAD
  else
    echo "WARN: git fetch failed; keeping current code"
  fi
else
  say "Cloning $REPO_URL"
  GIT_TERMINAL_PROMPT=0 git clone -q --depth 1 --single-branch --branch main "$REPO_URL" "$REPO_DIR"
fi
touch "$BASE_DIR/.last_git_pull"

# ---------------------------------------------------------------- venv
if [[ -x "$VENV_DIR/bin/python" ]] && ! py_ok "$VENV_DIR/bin/python"; then
  say "Existing venv uses old Python; recreating"
  rm -rf "$VENV_DIR"
fi
if [[ ! -x "$VENV_DIR/bin/python" ]]; then
  say "Creating venv $VENV_DIR"
  "$PYBIN" -m venv "$VENV_DIR"
fi
say "Installing Python dependencies"
"$VENV_DIR/bin/python" -m pip install --disable-pip-version-check -q --upgrade pip
"$VENV_DIR/bin/python" -m pip install --disable-pip-version-check -q -r "$REPO_DIR/engine/requirements.txt"
sha256sum "$REPO_DIR/engine/requirements.txt" | cut -d' ' -f1 > "$BASE_DIR/.requirements.sha256"

say "Pre-warming the semantic dedup model cache"
( cd "$REPO_DIR/engine" && HF_HUB_DISABLE_TELEMETRY=1 "$VENV_DIR/bin/python" - <<'PY'
from huggingface_hub import hf_hub_download
kw = dict(cache_dir="data/models", revision="761b726dd34fb83930e26aab4e9ac3899aa1fa78")
for f in ("onnx/model_quantized.onnx", "tokenizer.json"):
    print("  ", hf_hub_download("Xenova/multilingual-e5-small", f, **kw))
PY
) || echo "WARN: model pre-warm failed; it will be downloaded on the first run"

# ---------------------------------------------------------------- state.db seed
if [[ ! -s "$STATE_DB" ]]; then
  say "Seeding state.db from origin/state-kharkiv-primary"
  if GIT_TERMINAL_PROMPT=0 git -C "$REPO_DIR" fetch -q --depth 1 --no-tags origin +refs/heads/state-kharkiv-primary:refs/remotes/origin/state-kharkiv-primary; then
    git -C "$REPO_DIR" show origin/state-kharkiv-primary:state.db > "$STATE_DB.tmp"
    [[ -s "$STATE_DB.tmp" ]] && mv -f "$STATE_DB.tmp" "$STATE_DB"
    "$VENV_DIR/bin/python" -c 'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); print("  integrity:", c.execute("PRAGMA integrity_check").fetchone()[0], "rows:", c.execute("select count(*) from articles").fetchone()[0])' "$STATE_DB" || true
  else
    echo "WARN: state-kharkiv-primary branch not found; first run starts with empty history"
  fi
else
  say "Keeping existing $STATE_DB"
fi

# ---------------------------------------------------------------- secrets file
if [[ ! -e "$ENV_FILE" ]]; then
  say "Creating $ENV_FILE (empty placeholders)"
  umask 077
  cat > "$ENV_FILE" <<'EOF'
# kharkiv-primary on this VPS. Fill in to enable video transcription (optional).
# Leave empty to run without transcription. Never share this file.
OPENAI_API_KEY=
TG_API_ID=
TG_API_HASH=
TG_SESSION=

# Optional overrides (defaults shown):
# SITE_ROOT=/home/svobodnyi/htdocs/1svobodnyi.kh.ua
# SITE_USER=svobodnyi
# FEED_OUTPUT=/home/svobodnyi/htdocs/1svobodnyi.kh.ua/feed-kharkiv-primary.xml
# TRIGGER_WP_CRON=1
EOF
  umask 022
else
  say "Keeping existing $ENV_FILE"
fi
chmod 600 "$ENV_FILE"
chown root:root "$ENV_FILE"

# ---------------------------------------------------------------- cron + logrotate
say "Installing /etc/cron.d/kharkiv-primary"
cat > /etc/cron.d/kharkiv-primary <<EOF
# kharkiv-primary feed for 1svobodnyi.kh.ua, every minute (installed by scripts/install_vps_kharkiv_primary.sh)
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
MAILTO=""
* * * * * root $REPO_DIR/scripts/run_vps_kharkiv_primary.sh >> $LOG_FILE 2>&1
EOF
chmod 644 /etc/cron.d/kharkiv-primary

cat > /etc/logrotate.d/kharkiv-primary <<EOF
$LOG_FILE {
    daily
    rotate 7
    compress
    missingok
    notifempty
    copytruncate
}
EOF
chmod 644 /etc/logrotate.d/kharkiv-primary

touch "$LOG_FILE"
chmod 755 "$REPO_DIR/scripts/run_vps_kharkiv_primary.sh"

if [[ ! -d "$SITE_ROOT" ]]; then
  echo "WARN: $SITE_ROOT not found; set SITE_ROOT in $ENV_FILE"
fi
id "$SITE_USER" >/dev/null 2>&1 || echo "WARN: user $SITE_USER not found; set SITE_USER in $ENV_FILE"

# ---------------------------------------------------------------- test run
say "Running one test execution"
set +e
VERBOSE=1 "$REPO_DIR/scripts/run_vps_kharkiv_primary.sh" 2>&1 | tee -a "$LOG_FILE"
set -e

echo
if [[ -s "$FEED_OUTPUT" ]]; then
  items=$(grep -c '<item>' "$FEED_OUTPUT" || true)
  echo "OK: feed written: $FEED_OUTPUT ($items items)"
  echo "Feed URL for the News Feed Rewriter kharkiv-primary campaign:"
  echo "    https://1svobodnyi.kh.ua/feed-kharkiv-primary.xml"
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 https://1svobodnyi.kh.ua/feed-kharkiv-primary.xml || true)
  echo "HTTP check of that URL: $code"
else
  echo "ERROR: $FEED_OUTPUT was not created; see $LOG_FILE"
fi
cat <<EOF

Next steps:
  1. In News Feed Rewriter, set the kharkiv-primary campaign feed URL to
     https://1svobodnyi.kh.ua/feed-kharkiv-primary.xml
  2. Optional, for video transcription: put OPENAI_API_KEY, TG_API_ID, TG_API_HASH,
     TG_SESSION into $ENV_FILE (chmod 600), e.g.  nano $ENV_FILE
  3. Watch the log:  tail -f $LOG_FILE
  GitHub Actions keeps publishing kharkiv-primary/news_feed.xml as a backup.
EOF
