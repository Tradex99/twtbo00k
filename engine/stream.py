#!/usr/bin/env python3
"""
engine/stream.py

Pull a Twitch stream that's embedded on a Cloudflare Worker page —
with optional headless (no GUI) and background modes.

Flow:
  1. Pick a random User-Agent from ../user_agents.txt
  2. GET the Worker URL with that UA
  3. Parse "player.twitch.tv/?channel=<name>" out of the returned HTML
  4. Resolve the live HLS stream via Streamlink's Twitch plugin
  5. Hand the stream URL to a player (mpv / vlc / ffplay)
     — normal: opens a window
     — --headless: null video/audio, no window, ~0 CPU
     — --detach: run in the background, survives terminal close

Usage:
    python engine/stream.py                          # normal, GUI
    python engine/stream.py --headless               # pull, no window
    python engine/stream.py --headless --detach      # pull, background
    python engine/stream.py --channel sushidog       # skip Worker fetch
    python engine/stream.py --quality 720p
    python engine/stream.py --player vlc
    python engine/stream.py --list                   # show qualities
    python engine/stream.py --dry-run                # print stream URL
"""

from __future__ import annotations

import argparse
import random
import re
import subprocess
import sys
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

# ../user_agents.txt relative to this file (i.e. <project>/user_agents.txt)
UA_FILE = Path(__file__).resolve().parent.parent / "user_agents.txt"

# Matches: player.twitch.tv/?channel=sushidog&parent=...
CHANNEL_RE = re.compile(r"player\.twitch\.tv/\?channel=([A-Za-z0-9_]{1,25})")

# ---- Helpers --------------------------------------------------------------

def load_user_agents(path: Path) -> list[str]:
    """Read one UA per line. Blanks and '#' comments skipped.
    'Label: Mozilla/...' style lines are trimmed to the Mozilla part."""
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
    return streamlink.streams(url, options=options)

def build_player_cmd(player: str, stream_url: str, headless: bool) -> list[str]:
    """Construct the player command line for GUI or headless mode."""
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
    # Unknown player: pass URL as-is (may open a window anyway)
    return [player, stream_url]

# ---- Main -----------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Pull a Twitch embed from a Worker page (GUI or headless)."
    )
    ap.add_argument("--worker", default=DEFAULT_WORKER,
                    help=f"Cloudflare Worker URL (default: {DEFAULT_WORKER})")
    ap.add_argument("--channel",
                    help="Skip the Worker fetch and use this channel directly")
    ap.add_argument("--quality", default="best",
                    help="best | worst | 1080p | 720p | 480p | audio_only ...")
    ap.add_argument("--player", default="mpv",
                    help="mpv | vlc | ffplay | mplayer (default: mpv)")
    ap.add_argument("--ua-file", type=Path, default=UA_FILE,
                    help=f"Path to user_agents.txt (default: {UA_FILE})")
    ap.add_argument("--ua", help="Use this User-Agent instead of loading from file")
    ap.add_argument("--list", action="store_true",
                    help="List available qualities and exit")
    ap.add_argument("--dry-run", action="store_true",
                    help="Print the resolved stream URL and exit")
    ap.add_argument("--headless", action="store_true",
                    help="Pull the stream with no GUI (null video/audio output)")
    ap.add_argument("--detach", action="store_true",
                    help="Run detached in the background (usually with --headless)")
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

    # ---- 3. Resolve streams ------------------------------------------
    print(f"[+] Resolving streams for twitch.tv/{channel}")
    streams = resolve_streams(channel, ua)
    if not streams:
        sys.exit(f"No streams returned for {channel} (offline or geo-blocked?).")

    if args.list:
        print("[+] Available qualities:")
        for name in streams:
            print(f"    - {name}")
        return

    if args.quality in streams:
        stream = streams[args.quality]
    elif "best" in streams:
        print(f"[!] Quality '{args.quality}' unavailable, using 'best'")
        stream = streams["best"]
    else:
        print(f"[!] Quality '{args.quality}' unavailable, using first available")
        stream = next(iter(streams.values()))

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
            start_new_session=True,   # survive terminal close (Linux/macOS)
        )
        print("[+] Detached in background.")
        print(f"    Stop with: pkill -f '{player}.*{channel}'")
    else:
        try:
            subprocess.run(cmd, check=True)
        except FileNotFoundError:
            sys.exit(f"Player '{player}' not found in PATH.")
        except subprocess.CalledProcessError as e:
            sys.exit(f"Player exited with code {e.returncode}")
        except KeyboardInterrupt:
            print("\n[+] Stopped.")

if __name__ == "__main__":
    main()