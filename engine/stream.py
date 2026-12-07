#!/usr/bin/env python3
"""
engine/stream.py

Twitch monitor — spawns N independent workers, each pulling the stream
with its own User-Agent. One worker failing does not affect the others.

Edit the CONFIG block below. Then just run:

    python engine/stream.py
"""

from __future__ import annotations

# =========================================================================
# CONFIG — edit these
# =========================================================================

WORKER_URL   = "https://my-twitch-app.qringgreen.workers.dev"
CHANNEL      = "sushidog"          # fallback if WORKER_URL is None

# ---- Multi-worker settings ---------------------------------------------

NUM_WORKERS     = 10               # how many parallel pullers
WORKER_STAGGER  = 5                # seconds between starting each worker

# ---- Per-worker behavior -----------------------------------------------

HEADLESS     = True
DETACH       = False
FOREVER      = True
RETRY_WAIT   = 15
QUALITY      = "best"
PLAYER       = "mpv"
VERBOSE      = False
UA_FILE      = "../user_agents.txt"

# =========================================================================
# Implementation — no need to touch below
# =========================================================================

import random
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from shutil import which
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:
    import streamlink
except ImportError:
    sys.exit("Missing dependency: pip install streamlink")

HERE       = Path(__file__).resolve().parent
UA_PATH    = (HERE / UA_FILE).resolve()
CHANNEL_RE = re.compile(r"player\.twitch\.tv/\?channel=([A-Za-z0-9_]{1,25})")

# Shared stop flag — Ctrl+C sets this and every worker exits its loop.
STOP = threading.Event()

# Thread-safe-ish printing so log lines from different workers don't interleave.
PRINT_LOCK = threading.Lock()


def log(tag: str, msg: str) -> None:
    with PRINT_LOCK:
        print(f"[{tag}] {msg}", flush=True)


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
    with urlopen(req, timeout=20) as resp:
        return resp.read().decode("utf-8", errors="replace")


def extract_channel(html: str) -> str:
    m = CHANNEL_RE.search(html)
    if not m:
        raise ValueError("channel name not found in HTML")
    return m.group(1)


def resolve_streams(channel: str, user_agent: str) -> dict:
    url = f"https://www.twitch.tv/{channel}"
    options = {"http-headers": {"User-Agent": user_agent}}
    return streamlink.streams(url, options=options)


def build_player_cmd(player: str, stream_url: str) -> list[str]:
    if not HEADLESS:
        return [player, stream_url]
    if player == "mpv":
        cmd = [
            player, "--vo=null", "--ao=null", "--no-terminal",
            "--keep-open=yes", "--idle=yes",
            "--cache=yes", "--cache-secs=15",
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
        return streams["best"]
    return next(iter(streams.values()))


def pick_player() -> str | None:
    for p in [PLAYER, "mpv", "vlc", "ffplay", "mplayer"]:
        if which(p):
            return p
    return None


def sleep_or_stop(seconds: float) -> bool:
    """Sleep in small slices so STOP can interrupt quickly. Returns True if
    stop was requested during the sleep."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if STOP.is_set():
            return True
        time.sleep(min(0.5, end - time.monotonic()))
    return STOP.is_set()


# ---- One worker ---------------------------------------------------------

def worker(idx: int, channel: str, user_agents: list[str], player: str) -> None:
    """Runs its own retry loop forever (or until STOP). Never raises out."""
    tag = f"W{idx:02d}"
    attempt = 0

    while not STOP.is_set():
        attempt += 1
        ua = random.choice(user_agents)
        log(tag, f"attempt {attempt} | UA: {ua[:60]}...")

        try:
            streams = resolve_streams(channel, ua)
        except Exception as e:
            log(tag, f"resolve failed: {e}")
            streams = {}

        if STOP.is_set():
            break

        if not streams:
            log(tag, f"offline / no streams")
            if not FOREVER:
                return
            if sleep_or_stop(RETRY_WAIT):
                return
            continue

        stream = pick_quality(streams, QUALITY)
        cmd = build_player_cmd(player, stream.url)

        log(tag, f"launching {player}")
        started = time.monotonic()

        try:
            # subprocess.run blocks; we can't easily interrupt it.
            # On Ctrl+C the parent gets SIGINT and will exit main; children
            # get cleaned up on process teardown in most environments.
            rc = subprocess.run(cmd).returncode
        except FileNotFoundError:
            log(tag, f"player '{player}' missing")
            return
        except Exception as e:
            log(tag, f"player crashed: {e}")
            rc = -1

        if STOP.is_set():
            return

        elapsed = time.monotonic() - started
        log(tag, f"player exited rc={rc} after {elapsed:.1f}s")

        if not FOREVER:
            return

        if sleep_or_stop(RETRY_WAIT):
            return


# ---- Main ---------------------------------------------------------------

def main() -> None:
    if DETACH and not HEADLESS:
        sys.exit("DETACH requires HEADLESS = True.")

    if NUM_WORKERS < 1:
        sys.exit("NUM_WORKERS must be >= 1.")

    user_agents = load_user_agents(UA_PATH)
    log("MAIN", f"loaded {len(user_agents)} user-agents")

    # One-shot resolve to discover the channel (from the Worker page)
    if WORKER_URL:
        log("MAIN", f"fetching {WORKER_URL}")
        try:
            channel = extract_channel(
                fetch_page(WORKER_URL, random.choice(user_agents))
            )
        except Exception as e:
            sys.exit(f"Could not determine channel: {e}")
    else:
        channel = CHANNEL
    log("MAIN", f"channel: {channel}")

    player = pick_player()
    if not player:
        sys.exit("No video player found. Install mpv, vlc, or ffmpeg/ffplay.")
    log("MAIN", f"player: {player}")

    if DETACH:
        # Detached mode: launch each worker's mpv directly, no threads.
        # (Simpler and survives terminal close.)
        for i in range(1, NUM_WORKERS + 1):
            ua = random.choice(user_agents)
            log(f"W{i:02d}", f"detached | UA: {ua[:60]}...")
            try:
                streams = resolve_streams(channel, ua)
            except Exception as e:
                log(f"W{i:02d}", f"resolve failed: {e}")
                continue
            if not streams:
                log(f"W{i:02d}", "offline, skipping")
                continue
            cmd = build_player_cmd(player, pick_quality(streams, QUALITY).url)
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            log(f"W{i:02d}", "detached")
            if i < NUM_WORKERS and sleep_or_stop(WORKER_STAGGER):
                break
        log("MAIN", "all workers detached. Stop with: pkill -f 'mpv.*twitch'")
        return

    # Threaded mode: workers run in-process, Ctrl+C stops all.
    threads: list[threading.Thread] = []
    for i in range(1, NUM_WORKERS + 1):
        t = threading.Thread(
            target=worker,
            args=(i, channel, user_agents, player),
            name=f"worker-{i}",
            daemon=True,
        )
        t.start()
        threads.append(t)
        log("MAIN", f"started W{i:02d} ({i}/{NUM_WORKERS})")
        # Stagger startup so they don't all hit Twitch at once
        if i < NUM_WORKERS:
            if sleep_or_stop(WORKER_STAGGER):
                break

    log("MAIN", f"{len(threads)} workers running. Ctrl+C to stop.")
    try:
        while any(t.is_alive() for t in threads):
            time.sleep(0.5)
    except KeyboardInterrupt:
        log("MAIN", "Ctrl+C — stopping all workers...")
        STOP.set()

    # Give threads a moment to notice STOP
    for t in threads:
        t.join(timeout=2)
    log("MAIN", "done.")


if __name__ == "__main__":
    main()