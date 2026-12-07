#!/usr/bin/env python3
"""
engine/stream.py

Pull a Twitch stream embedded on a Cloudflare Worker page —
GUI, headless, or background; graceful when offline.

Exit codes:
    0   Stream played, offline (not an error), --list/--check/--dry-run OK
    1   Real error (network failure, missing file, no player, etc.)
    2   --check mode and stream is offline

Usage:
    python engine/stream.py                          # normal GUI
    python engine/stream.py --headless               # pull, no window
    python engine/stream.py --headless --detach      # background pull
    python engine/stream.py --check                  # status only, no player
    python engine/stream.py --wait 60                # poll every 60s until online
    python engine/stream.py --channel sushidog       # skip Worker fetch
    python engine/stream.py --list                   # show qualities
    python engine/stream.py --dry-run                # print stream URL only
"""

from __future__ import annotations

import argparse
import random
import re
import subprocess
import sys
import time
from pathlib import Path
from shutil import which
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:
    import streamlink
except ImportError:
    sys.exit("Missing dependency: pip install streamlink")

# ---- Defaults -------------------------------------------------------------

DEFAULT_WORKER = "https://my-twitch-app.qringgreen.workers.dev"
UA_FILE = Path(__file__).resolve().parent.parent / "user_agents.txt"
CHANNEL_RE = re.compile(r"player\.twitch\.tv/\?channel=([A-Za-z0-9_]{1,25})")

# ---- Helpers --------------------------------------------------------------

def load_user_agents(path: Path) -> list[str]:
    if not path.exists():
        sys.exit(f"User-agent file not found: {path}")
    agents: list[str] = []
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line and not line.lower().startswith("mozilla"):
            line = line.split(":", 1)[1].strip()
        if line:
            agents.append(line)
    if not agents:
        sys.exit(f"No user-agents found in {path}")
    return agents

def fetch_page(url: str, user_agent: str) -> str:
    req = Request(url, headers={"User-Agent": user_agent})
    try:
        with urlopen(req, timeout=20) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except HTTPError as e:
        sys.exit(f"HTTP {e.code} fetching {url}")
    except URLError as e:
        sys.exit(f"Network error fetching {url}: {e.reason}")

def extract_channel(html: str) -> str:
    m = CHANNEL_RE.search(html)
    if not m:
        sys.exit("Could not find a Twitch channel name in the page HTML.")
    return m.group(1)

def resolve_streams(channel: str, user_agent: str) -> dict:
    url = f"https://www.twitch.tv/{channel}"
    options = {"http-headers": {"User-Agent": user_agent}}
    try:
        return streamlink.streams(url, options=options)
    except Exception as e:
        # Don't crash on transient API hiccups — treat as "no streams"
        print(f"[!] streamlink error: {e}")
        return {}

def build_player_cmd(player: str, stream_url: str, headless: bool) -> list[str]:
    if not headless:
        return [player, stream_url]
    if player == "mpv":
        return [player, "--vo=null", "--ao=null", "--really-quiet", stream_url]
    if player == "vlc":
        return [player, "--intf", "dummy", "--dummy-quiet",
                "--play-and-exit", stream_url]
    if player == "ffplay":
        return [player, "-nodisp", "-autoexit", "-loglevel", "quiet", stream_url]
    if player == "mplayer":
        return [player, "-novideo", "-nosound", "-quiet", stream_url]
    return [player, stream_url]

def pick_quality(streams: dict, wanted: str):
    if wanted in streams:
        return streams[wanted]
    if "best" in streams:
        print(f"[!] Quality '{wanted}' unavailable, using 'best'")
        return streams["best"]
    print(f"[!] Quality '{wanted}' unavailable, using first available")
    return next(iter(streams.values()))

# ---- Main -----------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Pull a Twitch embed (GUI / headless / background)."
    )
    ap.add_argument("--worker", default=DEFAULT_WORKER)
    ap.add_argument("--channel")
    ap.add_argument("--quality", default="best")
    ap.add_argument("--player", default="mpv")
    ap.add_argument("--ua-file", type=Path, default=UA_FILE)
    ap.add_argument("--ua")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--detach", action="store_true")
    ap.add_argument("--check", action="store_true",
                    help="Only report whether the channel is live, then exit "
                         "(0 = live, 2 = offline)")
    ap.add_argument("--wait", type=int, metavar="SECONDS", default=0,
                    help="If offline, poll every SECONDS until online "
                         "(0 = don't wait; default)")
    args = ap.parse_args()

    # ---- 1. User-Agent ------------------------------------------------
    ua = args.ua or random.choice(load_user_agents(args.ua_file))
    print(f"[+] User-Agent: {ua[:90]}{'...' if len(ua) > 90 else ''}")

    # ---- 2. Channel ---------------------------------------------------
    if args.channel:
        channel = args.channel
        print(f"[+] Channel (arg): {channel}")
    else:
        print(f"[+] Fetching {args.worker}")
        html = fetch_page(args.worker, ua)
        channel = extract_channel(html)
        print(f"[+] Channel (parsed): {channel}")

    # ---- 3. Resolve streams (with optional wait loop) -----------------
    attempt = 0
    while True:
        attempt += 1
        print(f"[+] Resolving streams for twitch.tv/{channel} "
              f"(attempt {attempt})")
        streams = resolve_streams(channel, ua)

        if streams:
            break

        # Offline — decide what to do based on flags
        if args.wait > 0 and not args.check and not args.list and not args.dry_run:
            print(f"[~] Offline. Retrying in {args.wait}s "
                  f"(Ctrl+C to stop)...")
            try:
                time.sleep(args.wait)
            except KeyboardInterrupt:
                print("\n[+] Stopped by user.")
                return            # exit 0
            continue

        # No wait requested — clean exit, code 0 (offline is not an error)
        print(f"[~] {channel} is offline (or geo-blocked). Nothing to play.")
        if args.check:
            sys.exit(2)
        return                    # exit 0

    # Stream is live past this point
    if args.check:
        print(f"[+] {channel} is LIVE.")
        return                    # exit 0

    if args.list:
        print("[+] Available qualities:")
        for name in streams:
            print(f"    - {name}")
        return

    stream = pick_quality(streams, args.quality)

    if args.dry_run:
        print(stream.url)
        return

    # ---- 4. Pick a player that exists --------------------------------
    candidates = [args.player, "mpv", "vlc", "ffplay", "mplayer"]
    player = next((p for p in candidates if which(p)), None)
    if not player:
        sys.exit("No video player found. Install mpv, vlc, or ffmpeg/ffplay.")

    cmd = build_player_cmd(player, stream.url, args.headless)
    mode = "headless" if args.headless else "GUI"
    print(f"[+] Launching {player} ({mode})")

    # ---- 5. Launch ----------------------------------------------------
    if args.detach:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        print("[+] Detached in background.")
        print(f"    Stop with: pkill -f '{player}.*{channel}'")
        return

    try:
        subprocess.run(cmd, check=True)
    except FileNotFoundError:
        sys.exit(f"Player '{player}' not found in PATH.")
    except subprocess.CalledProcessError as e:
        # Player exiting nonzero is common (user quits, stream ends).
        # Not an error condition for us — treat as normal exit.
        print(f"[~] Player exited with code {e.returncode}.")
    except KeyboardInterrupt:
        print("\n[+] Stopped.")

if __name__ == "__main__":
    main()