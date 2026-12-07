#!/usr/bin/env python3
"""
engine/stream.py

Twitch monitor — pulls the stream embedded on a Cloudflare Worker page
and keeps it running (reconnects on drops, retries when offline).

Edit the CONFIG block below. Then just run:

    python engine/stream.py

No command-line args needed.
"""

# =========================================================================
# CONFIG — edit these
# =========================================================================

# Fetch the channel from this Worker page. Set to None to use CHANNEL below.
WORKER_URL   = "https://my-twitch-app.qringgreen.workers.dev"

# Used only if WORKER_URL is None. Otherwise auto-detected from the page.
CHANNEL      = "sushidog"

# Pull silently with no video/audio window (True) or open a GUI player (False).
HEADLESS     = True

# Run in background so the terminal is free (True). HEADLESS must be True.
DETACH       = False

# Keep retrying forever, even if the player exits or the channel goes offline.
FOREVER      = False

# Seconds to wait between retries / offline polls.
RETRY_WAIT   = 15

# Stream quality: "best", "worst", "1080p", "720p", "480p", "audio_only".
QUALITY      = "best"

# Preferred player. Falls back to vlc → ffplay → mplayer if not installed.
PLAYER       = "mpv"

# Show the player's own output (helpful when debugging).
VERBOSE      = False

# Path to user_agents.txt, resolved relative to this file's parent folder.
UA_FILE      = "../user_agents.txt"

# =========================================================================
# Everything below is implementation — no need to touch it.
# =========================================================================

from __future__ import annotations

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

HERE        = Path(__file__).resolve().parent
UA_PATH     = (HERE / UA_FILE).resolve()
CHANNEL_RE  = re.compile(r"player\.twitch\.tv/\?channel=([A-Za-z0-9_]{1,25})")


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
        print(f"[!] streamlink error: {e}")
        return {}


def build_player_cmd(player: str, stream_url: str) -> list[str]:
    """Headless = no window, reconnects on drops, stays alive on EOF."""
    if not HEADLESS:
        return [player, stream_url]

    if player == "mpv":
        cmd = [
            player,
            "--vo=null",
            "--ao=null",
            "--no-terminal",
            "--keep-open=yes",
            "--idle=yes",
            "--cache=yes",
            "--cache-secs=15",
            "--stream-lavf-o=reconnect=1,reconnect_streamed=1,reconnect_delay_max=5",
        ]
        if not VERBOSE:
            cmd.append("--really-quiet")
        cmd.append(stream_url)
        return cmd
    if player == "vlc":
        return [player, "--intf", "dummy", "--dummy-quiet",
                "--play-and-exit", stream_url]
    if player == "ffplay":
        return [player, "-nodisp", "-autoexit", "-loglevel",
                "info" if VERBOSE else "quiet", stream_url]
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


def main() -> None:
    if DETACH and not HEADLESS:
        sys.exit("DETACH requires HEADLESS = True.")

    user_agents = load_user_agents(UA_PATH)
    ua = random.choice(user_agents)
    print(f"[+] User-Agent: {ua[:90]}{'...' if len(ua) > 90 else ''}")

    # Determine channel
    if WORKER_URL:
        print(f"[+] Fetching {WORKER_URL}")
        channel = extract_channel(fetch_page(WORKER_URL, ua))
    else:
        channel = CHANNEL
    print(f"[+] Channel: {channel}")

    attempt = 0
    while True:
        attempt += 1
        print(f"[+] Resolving twitch.tv/{channel} (attempt {attempt})")
        streams = resolve_streams(channel, ua)

        if not streams:
            print(f"[~] {channel} offline / no streams.")
            if not FOREVER:
                print("[~] FOREVER = False, exiting cleanly.")
                return
            print(f"[~] Waiting {RETRY_WAIT}s before retry...")
            try:
                time.sleep(RETRY_WAIT)
            except KeyboardInterrupt:
                print("\n[+] Stopped.")
                return
            continue

        stream = pick_quality(streams, QUALITY)

        # Pick a player that exists
        candidates = [PLAYER, "mpv", "vlc", "ffplay", "mplayer"]
        player = next((p for p in candidates if which(p)), None)
        if not player:
            sys.exit("No video player found. Install mpv, vlc, or ffmpeg/ffplay.")

        cmd = build_player_cmd(player, stream.url)

        if DETACH:
            print(f"[+] Launching {player} (headless, detached)")
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            print(f"[+] Detached. Stop with: pkill -f '{player}.*{channel}'")
            return

        mode = "headless" if HEADLESS else "GUI"
        print(f"[+] Launching {player} ({mode})")

        started = time.monotonic()
        try:
            rc = subprocess.run(cmd).returncode
        except FileNotFoundError:
            sys.exit(f"Player '{player}' not found in PATH.")
        except KeyboardInterrupt:
            print("\n[+] Stopped.")
            return
        elapsed = time.monotonic() - started
        print(f"[~] Player exited rc={rc} after {elapsed:.1f}s.")

        if not FOREVER:
            print("[~] FOREVER = False, exiting cleanly.")
            return

        print(f"[~] Restarting in {RETRY_WAIT}s "
              f"(attempt {attempt + 1}, Ctrl+C to stop)...")
        try:
            time.sleep(RETRY_WAIT)
        except KeyboardInterrupt:
            print("\n[+] Stopped.")
            return


if __name__ == "__main__":
    main()