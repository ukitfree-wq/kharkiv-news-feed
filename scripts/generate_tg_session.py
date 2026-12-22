#!/usr/bin/env python3
"""Generate a Telethon StringSession for GitHub Secrets (TG_SESSION).

Run locally (e.g. on Windows) using a dedicated technical Telegram account:
    pip install telethon
    python scripts/generate_tg_session.py

Then copy the printed string into your GitHub repository Secrets as:
    TG_API_ID   - numeric API ID from https://my.telegram.org
    TG_API_HASH - 32-char API hash from https://my.telegram.org
    TG_SESSION  - the string printed by this script
"""
from __future__ import annotations

import getpass
import sys


def main() -> int:
    try:
        from telethon.sync import TelegramClient
        from telethon.sessions import StringSession
    except ImportError:
        print("Telethon is not installed. Run: pip install telethon", file=sys.stderr)
        return 1

    print("=== Telegram StringSession generator (for TG_SESSION secret) ===")
    print("Get api_id and api_hash at https://my.telegram.org -> API development tools\n")

    raw_id = input("TG_API_ID (numbers only): ").strip()
    if not raw_id.isdigit():
        print("Error: TG_API_ID must be a number.", file=sys.stderr)
        return 1
    api_id = int(raw_id)

    api_hash = input("TG_API_HASH: ").strip()
    if not api_hash:
        print("Error: TG_API_HASH cannot be empty.", file=sys.stderr)
        return 1

    with TelegramClient(StringSession(), api_id, api_hash) as client:
        client.start(
            phone=lambda: input("Phone number (international format, e.g. +380...): ").strip(),
            code_callback=lambda: input("Login code from Telegram: ").strip(),
            password=lambda: getpass.getpass("2FA password (if enabled): "),
        )
        session_str = client.session.save()

    print("\n=== SUCCESS! Copy the line below into GitHub Secret TG_SESSION ===")
    print(session_str)
    print("==================================================================")
    print("Keep this string private — anyone with it can read your Telegram account.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
