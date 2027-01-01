#!/usr/bin/env python3
"""
BeoSound 5c Local Player (beo-player-local)

Two backends:
  - mpv: plays URL streams (USB, CD, Plex, News)
  - go-librespot: plays Spotify URIs via the Spotify Connect protocol

Sources use the standard player HTTP API (POST /player/play, etc.) —
no source code changes needed. Dispatch is based on what's passed:
  - play(uri=...) → go-librespot (Spotify share URLs / URIs)
  - play(url=...) → mpv (stream URLs)

For mpv, sources pre-broadcast their own metadata. For go-librespot,
this player monitors the WebSocket event stream and broadcasts metadata
via the router (same pattern as the Sonos player).
"""

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urljoin

# Ensure services/ is on the path for sibling imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lib.background_tasks import BackgroundTaskSet
from lib.player_base import PlayerBase
from lib.librespot import LibrespotClient, share_url_to_uri
from lib.timings import USER_ACTION_HORIZON

IPC_SOCKET = '/tmp/beo-player-local.sock'

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger('beo-player-local')


# ffmpeg gives up the moment a live stream breaks: every one of these is
# off by default, so a dropped connection ends playback instead of being
# retried. reconnect_streamed is the one that decides it for radio -- a
# live stream is not seekable, and without it ffmpeg refuses to reconnect
# at all.
#
# Buffer size is deliberately left alone. Measured against DR's HLS on the
# device, mpv already holds ~20 s of a network stream by default, and
# raising --cache-secs/--demuxer-readahead-secs added no buffer at all
# while costing about 5 s before the first sound. The radio was not going
# quiet for want of buffer; it was going quiet because nothing reconnected.
STREAM_RECONNECT = {
    'reconnect': '1',
    'reconnect_streamed': '1',
    'reconnect_on_network_error': '1',
    'reconnect_delay_max': '5',
}


# When mpv dies on a live stream, how long to wait before each attempt to
# put it back on, and how long a stream must have survived before the count
# starts over. ffmpeg's reconnect options cover a broken request, not a
# playlist that cannot be reloaded: when the link goes away entirely the
# HLS demuxer reaches EOF and mpv exits. Measured on the device, that is
# exactly what happens -- mpv ended after 68 s on a bad wifi link -- and
# nothing brought it back, so the room stayed quiet long after the network
# returned. The first retry is quick because the gap is audible; the later
# ones back off so a station that is genuinely gone is not hammered.
# A stream that played for this long before breaking counts as having
# recovered, and the attempt count starts over. It sits below the ~68 s
# the device was measured managing between drops, so a radio that keeps
# being cut off keeps being brought back, while a station that dies
# almost at once is given five tries and then left alone.
RESTART_DELAYS = (2, 5, 10, 20, 30)
RESTART_RESET_SECS = 60

# mpv does not always die when a live stream is lost. With the reconnect
# options set it stays alive and keeps trying, and on the device that is
# what now happens: the process runs, the demuxer cache empties, and the
# room is silent for minutes on end while the player still reports
# "playing". Watching for the process to exit therefore misses the very
# failure it was written for. A stream that has produced nothing for this
# long, while nobody has paused it, is treated as dead and restarted.
STALL_SECS = 20
STALL_POLL_SECS = 5

# Silence before the first note is not a stall, it is a slow start, and
# this link is slow: measured on the device, a stream took a median 17.5 s
# to make its first sound. Counting silence from the moment mpv is spawned
# killed it at 20 s every time, over and over, so the radio never got to
# play at all. Until a stream has produced sound once, it gets this much
# longer to manage it -- after which a stream that has still said nothing
# is a stream worth restarting.
STARTUP_SECS = 60

# Climbing back up. A higher bitrate is tested by fetching one segment of
# it and timing the download -- never by streaming it alongside the one
# playing, which would compete for the very bandwidth being measured. A
# segment every PROBE_INTERVAL costs a fraction of a parallel stream, and
# the download is abandoned once it has taken as long as the audio it
# carries, so a probe on a link that cannot manage it gives up quickly
# instead of dragging on against the stream.
#
# PROBE_MARGIN is what counts as room to spare: the link must deliver the
# higher variant at twice real time, because a stream that arrives only
# just fast enough can never build a buffer back up after a hiccup.
PROBE_INTERVAL = 30
PROBE_GOOD_NEEDED = 4        # so: two unbroken minutes before switching up
PROBE_MARGIN = 2.0


# Where the link's last working rung is kept. An untracked file in the
# repo root, the same trick device_id uses: deploys reset the working tree
# hard, and a file git does not know about is left alone.
BS5C_BASE_PATH = os.getenv('BS5C_BASE_PATH', os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
WORKING_RUNG_FILE = os.path.join(BS5C_BASE_PATH, 'stream-rung')


def load_working_rung() -> int:
    """How far down the bitrate ladder this link last managed.

    A position, not a station's URL: bandwidth belongs to the link, not
    to the channel, so every station can start where the link last worked
    instead of each one paying the ladder's cost separately. 0 means the
    top, which is also what an unreadable or absent file means -- starting
    too high costs a minute, starting too low costs quality for nothing.
    """
    try:
        with open(WORKING_RUNG_FILE) as f:
            return max(0, int(f.read().strip()))
    except Exception:
        return 0


def save_working_rung(rung: int) -> None:
    """Record the rung, so a restart does not start the search over."""
    try:
        with open(WORKING_RUNG_FILE, 'w') as f:
            f.write('%d\n' % rung)
    except Exception as e:
        logger.warning("Could not save the working bitrate rung: %s", e)


def probe_variant(url: str) -> float | None:
    """Seconds of audio delivered per second of download, for one segment.

    Above 1 means the link carries this variant faster than it plays,
    which is the only way a stream ever builds a buffer. None means the
    playlist or the segment could not be read at all; 0.0 means the
    download was abandoned for taking longer than the audio it carries.

    One segment, not a parallel stream: the point is to measure the link
    without taking it away from what is already playing.
    """
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            text = r.read(262144).decode('utf-8', 'replace')
    except Exception:
        return None
    segment, seconds = None, None
    lines = text.splitlines()
    for i, line in enumerate(lines[:-1]):
        if line.startswith('#EXTINF:'):
            try:
                seconds = float(line[len('#EXTINF:'):].split(',')[0])
            except ValueError:
                continue
            nxt = lines[i + 1].strip()
            if nxt and not nxt.startswith('#'):
                segment = urljoin(url, nxt)      # the newest one wins
    if not segment or not seconds:
        return None
    started = time.monotonic()
    try:
        with urllib.request.urlopen(segment, timeout=seconds) as r:
            while True:
                if not r.read(16384):
                    break
                if time.monotonic() - started > seconds:
                    return 0.0                   # too slow to be worth it
    except Exception:
        return 0.0
    elapsed = max(time.monotonic() - started, 0.001)
    return seconds / elapsed


def hls_variants(url: str) -> list[str]:
    """The variant playlists of an HLS master, highest bitrate first.

    Empty for anything that is not a master playlist: a plain stream has
    no ladder to climb down.

    This is how a stream is made to fit a link that cannot carry it.
    Measured on the device against DR P3, 120 s per variant: 320k played
    56% of the time with mpv dying after 80 s, 256k played 12% with the
    buffer never above 1.3 s, and 96k played 100% of the time holding
    13-19 s. The link was not broken, it was simply narrower than the
    stream. mpv's own --hls-bitrate=min is ignored here, so the variant
    has to be picked and played directly.
    """
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            text = r.read(65536).decode('utf-8', 'replace')
    except Exception as e:
        logger.warning("Could not read the stream's variants: %s", e)
        return []
    if '#EXT-X-STREAM-INF' not in text:
        return []
    lines = text.splitlines()
    found = []
    for i, line in enumerate(lines[:-1]):
        if not line.startswith('#EXT-X-STREAM-INF'):
            continue
        m = re.search(r'BANDWIDTH=(\d+)', line)
        uri = lines[i + 1].strip()
        if m and uri and not uri.startswith('#'):
            found.append((int(m.group(1)), urljoin(url, uri)))
    # One rung per bitrate, keeping whichever came first: DR lists every
    # variant twice, once per origin, and the primary is listed first.
    seen, ladder = set(), []
    for bw, variant in found:
        if bw not in seen:
            seen.add(bw)
            ladder.append((bw, variant))
    ladder.sort(key=lambda pair: -pair[0])
    return [variant for _, variant in ladder]


def stream_options(url: str) -> list[str]:
    """Reconnect flags for a network stream.

    Local files get none of this: they cannot drop out.

    Each option goes in its own ``-append`` rather than one
    comma-separated ``--stream-lavf-o``, for the same reason the header
    fields do: the list form splits on commas.
    """
    if not url.startswith(('http://', 'https://')):
        return []
    return [f'--stream-lavf-o-append={k}={v}'
            for k, v in STREAM_RECONNECT.items()]

def _mpv_command(url, headers=None):
    """Build the mpv argv for *url*, carrying any auth headers.

    ``--http-header-fields`` is a comma-separated list option, and
    Jellyfin's ``Authorization: MediaBrowser Client="…", Token="…"``
    value is full of commas — passing it there splits it into garbage
    headers and the server answers 400. The ``-append`` form adds one
    entry verbatim, so each header goes in its own option.
    """
    cmd = ['mpv', '--ao=pulse', url, '--no-video', '--no-terminal',
           f'--input-ipc-server={IPC_SOCKET}']
    cmd += stream_options(url)
    for name, value in (headers or {}).items():
        cmd.append(f'--http-header-fields-append={name}: {value}')
    return cmd


class LocalPlayer(PlayerBase):
    """Local player service with mpv + go-librespot backends."""

    id = "local"
    name = "Local"
    port = 8766

    def __init__(self):
        super().__init__()
        # mpv backend
        self._process: subprocess.Popen | None = None
        self._watcher_task: asyncio.Task | None = None
        # go-librespot backend
        self._librespot = LibrespotClient(on_event=self._on_librespot_event,
                                          on_connect=self._reconcile_librespot)
        # Which backend is currently active: "mpv", "librespot", or None
        self._active_backend: str | None = None
        self._stop_time: float = 0  # monotonic time of last explicit stop
        # The argv and environment mpv was last started with, so the
        # watchdog can put an interrupted live stream back on unchanged.
        self._mpv_cmd: list[str] | None = None
        self._mpv_env: dict | None = None
        # The URL actually in that argv, which after a step down is a
        # lower-bitrate variant rather than the station's own URL, and the
        # ladder it came from. Both are forgotten on every new play, so a
        # station always starts again at full quality -- including the day
        # the link can carry it.
        self._playing_url: str | None = None
        self._variants: list[str] | None = None
        # How far down the ladder this link last managed, so a station
        # resumes where it worked instead of laddering down from the top
        # again -- which cost about two minutes of stop-start every time.
        self._working_rung: int = load_working_rung()
        # Set while mpv is being restarted to move up a rung, so the
        # watcher knows that exit was ours and not a failure.
        self._upgrading = False
        # The prober runs for as long as a station plays, so it goes
        # through the shared task set: an exception in it would otherwise
        # be swallowed and the radio would quietly stop climbing.
        self._tasks = BackgroundTaskSet(logger, label='local-player')
        self._probe_task: asyncio.Task | None = None
        self._reconcile_task: asyncio.Task | None = None
        self._current_url: str | None = None  # URL mpv was started with

    @property
    def _librespot_available(self) -> bool:
        return self._librespot.connected

    # ── PlayerBase abstract methods ──

    async def play(self, uri=None, url=None, track_uri=None, meta=None,
                   radio=False, track_uris=None, headers=None) -> bool:
        if uri:
            # Spotify share URL or native URI → go-librespot
            spotify_uri = share_url_to_uri(uri)
            if spotify_uri:
                if not self._librespot_available:
                    logger.warning("Spotify URI but go-librespot not available: %s", uri)
                    return False
                # Stop mpv if it was playing
                await self._kill_mpv()

                skip_to = track_uri if track_uri else None
                ok = await self._librespot.play(spotify_uri, skip_to_uri=skip_to)
                if ok:
                    self._active_backend = 'librespot'
                    self._current_playback_state = 'playing'
                    logger.info("Playing via go-librespot: %s", spotify_uri)
                    return True
                logger.error("go-librespot play failed for %s", spotify_uri)
                return False

            # Non-Spotify URI: local player has no DRM-capable client for
            # Tidal / Apple Music. Sonos / BlueSound handle those natively.
            service = "Tidal" if "tidal.com" in uri else \
                      "Apple Music" if "music.apple.com" in uri else \
                      "this service"
            logger.warning(
                "Local player cannot play %s (DRM-protected stream). "
                "Only Spotify is supported locally (via go-librespot); "
                "Tidal / Apple Music require a Sonos or BlueSound player. URI: %s",
                service, uri)
            return False

        if url:
            # Stop go-librespot playback if it was active
            if self._active_backend == 'librespot':
                await self._librespot.pause()

            # Kill existing mpv if running
            await self._kill_mpv()

            try:
                env = os.environ.copy()
                env.setdefault('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')
                # Start where the link last worked, whatever the station.
                # Starting at the top every time cost about two minutes of
                # stop-start before the ladder found its way down again,
                # and the listener heard every bit of it.
                self._variants = None
                stream_url = await self._variant_for_rung(url) or url
                if stream_url != url:
                    logger.info("Starting %d rung(s) down, where this link "
                                "last worked: %s", self._working_rung,
                                stream_url)
                self._mpv_cmd = _mpv_command(stream_url, headers)
                self._mpv_env = env
                self._playing_url = stream_url
                self._process = subprocess.Popen(
                    self._mpv_cmd, stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE, env=env)
                self._active_backend = 'mpv'
                self._current_playback_state = 'playing'
                self._current_url = url
                self._watcher_task = asyncio.create_task(self._watch_process())
                self._probe_task = self._tasks.spawn(
                    self._probe_upward(), name='variant-probe')
                logger.info("Playing URL via mpv: %s%s", stream_url,
                            f" (+{len(headers)} auth header)" if headers else "")
                return True
            except Exception as e:
                logger.error("mpv play failed: %s", e)
                self._current_playback_state = 'stopped'
                return False

        # No URI/URL — try resume on active backend
        return await self.resume()

    async def pause(self) -> bool:
        if self._active_backend == 'librespot':
            ok = await self._librespot.pause()
            if ok:
                self._current_playback_state = 'paused'
                logger.info("Paused (librespot)")
            return ok

        if self._process and self._process.poll() is None:
            ok = await self._mpv_ipc('set_property', 'pause', True)
            if ok:
                self._current_playback_state = 'paused'
                logger.info("Paused (mpv)")
            return ok
        return False

    async def resume(self) -> bool:
        if self._active_backend == 'librespot':
            ok = await self._librespot.resume()
            if ok:
                self._current_playback_state = 'playing'
                logger.info("Resumed (librespot)")
            return ok

        if self._process and self._process.poll() is None:
            ok = await self._mpv_ipc('set_property', 'pause', False)
            if ok:
                self._current_playback_state = 'playing'
                logger.info("Resumed (mpv)")
            return ok
        return False

    async def next_track(self) -> bool:
        if self._active_backend == 'librespot':
            return await self._librespot.next_track()
        # mpv: sources manage their own track lists
        return False

    async def prev_track(self) -> bool:
        if self._active_backend == 'librespot':
            return await self._librespot.prev_track()
        return False

    async def stop(self) -> bool:
        self._stop_time = time.monotonic()
        if self._active_backend == 'librespot':
            await self._librespot.stop_playback()
        await self._kill_mpv()
        self._current_playback_state = 'stopped'
        self._active_backend = None
        logger.info("Stopped")
        return True

    async def set_shuffle(self, enabled: bool) -> bool:
        if not self._librespot_available or self._active_backend != 'librespot':
            logger.info("set_shuffle: librespot not active")
            return False
        ok = await self._librespot.set_shuffle(enabled)
        if ok:
            logger.info("Shuffle %s", "on" if enabled else "off")
        return ok

    async def play_track_radio(self, track_uri) -> bool:
        """Start Spotify track radio seeded by *track_uri* via go-librespot.

        Passes the ``spotify:station:track:<id>`` context URI to librespot;
        go-librespot resolves it through Spotify's recommender just like
        any other context.
        """
        if not track_uri or "spotify:track:" not in track_uri:
            logger.warning("play_track_radio: invalid track_uri %r", track_uri)
            return False
        if not self._librespot_available:
            logger.warning("play_track_radio: go-librespot not available")
            return False
        track_id = track_uri.split(":")[-1]
        station_uri = f"spotify:station:track:{track_id}"
        await self._kill_mpv()
        ok = await self._librespot.play(station_uri)
        if ok:
            self._active_backend = 'librespot'
            self._current_playback_state = 'playing'
            logger.info("Playing Spotify track radio seeded by %s", track_id[:12])
            return True
        logger.error("go-librespot rejected station URI %s", station_uri)
        return False

    async def get_capabilities(self) -> list:
        caps = ["url_stream"]
        if self._librespot_available:
            caps.insert(0, "spotify")
            caps.append("spotify_track_radio")
        return caps

    async def get_track_uri(self) -> str:
        if self._active_backend == 'librespot':
            status = await self._librespot.status()
            if status and status.get('track'):
                return status['track'].get('uri', '')
        if (self._active_backend == 'mpv' and self._process
                and self._process.poll() is None):
            # The URL mpv was started with — lets sources verify that what
            # they believe is playing is actually what the player runs
            return self._current_url or ''
        return ''

    async def get_spotify_status(self) -> dict:
        authenticated = await self._librespot.is_authenticated() if self._librespot_available else False
        return {
            "available": self._librespot_available,
            "authenticated": authenticated,
        }

    async def get_status(self) -> dict:
        base = await super().get_status()
        base["state"] = self._current_playback_state or "stopped"
        base["active_backend"] = self._active_backend
        base["mpv_running"] = self._process is not None and self._process.poll() is None
        base["librespot_available"] = self._librespot_available
        return base

    # ── PlayerBase hooks ──

    async def on_start(self):
        # Kill any orphaned mpv from a previous crash/restart
        try:
            result = subprocess.run(
                ['pkill', '-f', f'--input-ipc-server={IPC_SOCKET}'],
                capture_output=True)
            if result.returncode == 0:
                logger.info("Killed orphaned mpv process(es)")
        except Exception:
            pass

        # Start librespot client — systemd ExecStartPost guarantees
        # go-librespot is listening before this service starts.
        # The event stream handles runtime reconnection if it restarts.
        await self._librespot.start()
        logger.info("Local player ready (mpv + go-librespot backends)")

    async def on_stop(self):
        await self._kill_mpv()
        await self._librespot.stop()

    # ── go-librespot event handling ──

    def _recently_stopped(self, cooldown=5.0) -> bool:
        """True if stop() was called within the last `cooldown` seconds."""
        return self._stop_time and time.monotonic() - self._stop_time < cooldown

    async def _on_librespot_event(self, event_type: str, data: dict):
        """Handle events from go-librespot's WebSocket stream."""

        if event_type == 'metadata':
            # Ignore track events after explicit stop (go-librespot only pauses,
            # so it may auto-advance and fire metadata for the next track) —
            # but accept them when NO backend is active: on an external
            # Spotify Connect start (phone → go-librespot) the 'metadata'
            # event arrives BEFORE 'playing' sets the backend, and dropping
            # it leaves the playing view empty until the next track.
            if self._active_backend not in (None, 'librespot'):
                return  # mpv owns audio — librespot events are advance noise
            if self._active_backend is None and self._recently_stopped():
                # Post-stop auto-advance noise, not an external start — but
                # reconcile after the cooldown: if playback was genuinely
                # restarted (e.g. from the Spotify app during the cooldown),
                # the gate would otherwise stay closed and drop metadata forever
                self._schedule_reconcile()
                return
            await self._broadcast_librespot_track(data)

        elif event_type == 'playing':
            # Ignore play events right after explicit stop — go-librespot
            # may briefly resume/advance before the pause takes effect.
            # Reconcile after the cooldown: if it is STILL playing then, it
            # was a real (re)start and reality wins over our 'stopped' belief.
            if self._recently_stopped():
                self._schedule_reconcile()
                return
            was_stopped = self._current_playback_state in ('stopped', None)
            self._current_playback_state = 'playing'
            self._active_backend = 'librespot'
            if was_stopped:
                await self.trigger_wake()
                await self.trigger_output_on()
            # Detect external control (someone started from Spotify app)
            play_origin = data.get('play_origin', '')
            if play_origin and play_origin != 'go-librespot':
                if self.seconds_since_command() > USER_ACTION_HORIZON:
                    logger.info("External Spotify control detected (origin=%s)",
                                play_origin)
                    await self.notify_router_playback_override(force=True)

        elif event_type == 'paused':
            # Only update state if librespot is the active backend —
            # avoids overwriting 'stopped' set by stop() with 'paused'
            # (go-librespot sends 'paused' because stop is implemented as pause)
            if self._active_backend == 'librespot':
                self._current_playback_state = 'paused'

        elif event_type == 'stopped':
            self._current_playback_state = 'stopped'

        elif event_type == 'inactive':
            # Playback transferred away from this device
            self._current_playback_state = 'stopped'
            self._active_backend = None
            logger.info("go-librespot became inactive (playback transferred away)")
            await self.notify_router_playback_override(force=True)

    async def _broadcast_librespot_track(self, data: dict):
        """Broadcast a librespot track (metadata-event or /status 'track' shape)."""
        artists = data.get('artist_names', [])
        media_data = {
            'title': data.get('name', ''),
            'artist': ', '.join(artists) if artists else '',
            'album': data.get('album_name', ''),
            'artwork': data.get('album_cover_url', ''),
            'duration': data.get('duration', 0),
            'position': data.get('position', 0),
            'state': 'playing',
        }
        # Fetch and embed artwork as base64 (same as Sonos player)
        artwork_url = data.get('album_cover_url')
        if artwork_url:
            art = await self.fetch_artwork(artwork_url)
            if art:
                media_data['artwork'] = f"data:image/jpeg;base64,{art['base64']}"
        await self.broadcast_media_update(media_data, reason='track_change')
        logger.info("Librespot track: %s — %s",
                    media_data['artist'], media_data['title'])

    # ── librespot state reconciliation ──
    #
    # Events are the fast path, but they can be dropped (stop cooldown,
    # backend gate) or missed entirely (WS outage). Reconciliation queries
    # /status — go-librespot's actual state is the truth and always wins.

    def _schedule_reconcile(self):
        if self._reconcile_task and not self._reconcile_task.done():
            return
        self._reconcile_task = self._spawn(self._delayed_reconcile(),
                                           name="librespot_reconcile")

    async def _delayed_reconcile(self):
        # Wait out the stop cooldown (plus settle margin) so we don't adopt
        # a 'playing' that the in-flight stop is about to turn into a pause
        while self._recently_stopped():
            await asyncio.sleep(1.0)
        await asyncio.sleep(0.5)
        await self._reconcile_librespot()

    async def _reconcile_librespot(self):
        """Adopt go-librespot's actual state when our belief may be stale."""
        if self._recently_stopped():
            self._schedule_reconcile()
            return
        if self._active_backend == 'mpv':
            return  # mpv owns audio; librespot is paused by design
        try:
            status = await self._librespot.status()
        except Exception as e:
            logger.debug("Reconcile: status fetch failed: %s", e)
            return
        if not status:
            return
        track = status.get('track') or {}
        playing = bool(track) and not status.get('stopped') and not status.get('paused')

        if playing:
            if (self._active_backend != 'librespot'
                    or self._current_playback_state != 'playing'):
                logger.info("Reconcile: go-librespot is playing (%s) — adopting",
                            track.get('name', ''))
                was_stopped = self._current_playback_state in ('stopped', None)
                self._active_backend = 'librespot'
                self._current_playback_state = 'playing'
                if was_stopped:
                    await self.trigger_wake()
                    await self.trigger_output_on()
                if self.seconds_since_command() > USER_ACTION_HORIZON:
                    await self.notify_router_playback_override(force=True)
                await self._broadcast_librespot_track(track)
        elif (self._active_backend == 'librespot'
                and self._current_playback_state == 'playing'):
            actual = 'paused' if status.get('paused') else 'stopped'
            logger.info("Reconcile: go-librespot is %s — correcting state", actual)
            self._current_playback_state = actual

    # ── mpv management ──

    async def _kill_mpv(self):
        """Terminate any running mpv process."""
        if self._probe_task:
            self._probe_task.cancel()
            try:
                await self._probe_task
            except (asyncio.CancelledError, Exception):
                pass
            self._probe_task = None

        if self._watcher_task:
            self._watcher_task.cancel()
            try:
                await self._watcher_task
            except (asyncio.CancelledError, Exception):
                pass
            self._watcher_task = None

        if self._process:
            self._process.terminate()
            try:
                await asyncio.get_running_loop().run_in_executor(
                    None, self._process.wait, 2)
            except subprocess.TimeoutExpired:
                self._process.kill()
            self._process = None
        self._current_url = None

    def _restartable(self) -> bool:
        """Whether what just died is worth putting back on.

        A live stream is; a file that reached its end is not, and neither
        is anything we have no argv for.
        """
        return bool(self._mpv_cmd) and bool(self._current_url) and \
            self._current_url.startswith(('http://', 'https://'))

    def _relaunch_mpv(self) -> bool:
        """Start mpv again on exactly the argv it had before."""
        try:
            self._process = subprocess.Popen(
                self._mpv_cmd, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, env=self._mpv_env)
            return True
        except Exception as e:
            logger.error("mpv restart failed: %s", e)
            self._process = None
            return False

    async def _mpv_is_silent(self) -> bool:
        """Whether mpv is alive but producing nothing.

        ``core-idle`` is mpv's own word for it. It is true while paused
        too, which is why the caller checks the playback state first, and
        briefly at the start of a stream, which the stall window rides
        out. No answer at all means the socket is gone, which is not the
        same as silence and must not trigger a restart.
        """
        try:
            return bool(await self._mpv_ipc_get('core-idle'))
        except Exception:
            return False

    async def _end_mpv_process(self):
        """Stop mpv without cancelling this watcher.

        _kill_mpv() cancels the watcher first, which is right for a stop
        or a new station but would kill the restart we are about to do.
        """
        proc = self._process
        if not proc:
            return
        try:
            proc.terminate()
            await asyncio.get_running_loop().run_in_executor(None, proc.wait, 2)
        except subprocess.TimeoutExpired:
            proc.kill()
        except Exception:
            pass

    async def _step_down(self) -> str | None:
        """Drop to the next lower bitrate, if the stream offers one.

        Returns the URL now being played, or None when there is no rung
        left -- a stream with no variants, or one already at the bottom.
        """
        if not self._mpv_cmd or not self._playing_url:
            return None
        variants = await self._ladder()
        try:
            rung = variants.index(self._playing_url)
        except ValueError:
            # Still on the master playlist. Left to itself the demuxer
            # takes the first and highest variant, which is the top rung,
            # so that is where we already are -- stepping to it would
            # change the URL and nothing else. Measured on the device, it
            # cost a whole minute of silence to learn that twice.
            rung = 0
        if rung + 1 >= len(variants):
            return None
        lower = variants[rung + 1]
        self._mpv_cmd = [lower if arg == self._playing_url else arg
                         for arg in self._mpv_cmd]
        self._playing_url = lower
        return lower

    async def _ladder(self) -> list[str]:
        """This station's variants, fetched once and kept."""
        if self._variants is None:
            self._variants = await asyncio.get_running_loop().run_in_executor(
                None, hls_variants, self._current_url)
        return self._variants

    async def _variant_for_rung(self, url: str) -> str | None:
        """The variant to open a station on, given what the link manages.

        None when the link is managing the top rung anyway, or when the
        station has no ladder -- in both cases the station's own URL is
        what should be played. A station with fewer rungs than remembered
        is opened at its lowest: too cautious rather than too hopeful, and
        the prober climbs back up within a couple of minutes.
        """
        if not self._working_rung:
            return None
        self._variants = await asyncio.get_running_loop().run_in_executor(
            None, hls_variants, url)
        if not self._variants:
            return None
        return self._variants[min(self._working_rung, len(self._variants) - 1)]

    async def _remember_rung(self) -> None:
        """Write down how far down the ladder this link is managing."""
        if not self._playing_url:
            return
        try:
            rung = (await self._ladder()).index(self._playing_url)
        except ValueError:
            rung = 0                    # still on the master: the top rung
        if rung != self._working_rung:
            self._working_rung = rung
            await asyncio.get_running_loop().run_in_executor(
                None, save_working_rung, rung)
            logger.info("This link is managing rung %d; remembered", rung)

    async def _step_up(self) -> str | None:
        """Move to the next higher bitrate, if there is one above us."""
        if not self._mpv_cmd or not self._playing_url:
            return None
        variants = await self._ladder()
        try:
            rung = variants.index(self._playing_url)
        except ValueError:
            return None                  # on the master: already at the top
        if rung == 0:
            return None
        higher = variants[rung - 1]
        self._mpv_cmd = [higher if arg == self._playing_url else arg
                         for arg in self._mpv_cmd]
        self._playing_url = higher
        return higher

    async def _higher_variant(self) -> str | None:
        """The rung above the one playing, without moving to it."""
        if not self._playing_url:
            return None
        variants = await self._ladder()
        try:
            rung = variants.index(self._playing_url)
        except ValueError:
            return None
        return variants[rung - 1] if rung > 0 else None

    async def _probe_upward(self):
        """Look for room to move up a rung, without disturbing the stream.

        Every PROBE_INTERVAL this fetches a single segment of the next
        higher variant and times it. It never streams that variant
        alongside the one playing: that would compete for the bandwidth it
        is trying to measure, and the listener would hear it.

        PROBE_GOOD_NEEDED unbroken good results -- two minutes of a link
        that delivers the higher variant at twice real time -- earn the
        step up. One bad result puts the count back to zero, because the
        point is sustained headroom, not a lucky moment.

        Moving up does cost a few seconds of rebuffering: mpv has to be
        restarted on the new URL, and there is no gapless way to change
        variant. Two minutes of proof is the price of not spending those
        seconds for nothing.
        """
        good = 0
        try:
            while True:
                await asyncio.sleep(PROBE_INTERVAL)
                if self._current_playback_state != 'playing':
                    good = 0
                    continue
                # What is playing now is worth remembering, whether or not
                # anything better turns out to be available.
                if not await self._mpv_is_silent():
                    await self._remember_rung()

                higher = await self._higher_variant()
                if not higher:
                    continue             # nothing above: nothing to look for

                rate = await asyncio.get_running_loop().run_in_executor(
                    None, probe_variant, higher)
                if rate is None:
                    continue             # could not read it; not evidence
                if rate >= PROBE_MARGIN:
                    good += 1
                    logger.debug("Higher bitrate delivered at %.1fx real time "
                                 "(%d of %d)", rate, good, PROBE_GOOD_NEEDED)
                else:
                    if good:
                        logger.debug("Higher bitrate only %.1fx real time; "
                                     "starting the count again", rate)
                    good = 0

                if good >= PROBE_GOOD_NEEDED:
                    good = 0
                    moved = await self._step_up()
                    if moved:
                        logger.info("Link has held %dx real time for %ds; "
                                    "moving up to %s", int(PROBE_MARGIN),
                                    PROBE_INTERVAL * PROBE_GOOD_NEEDED, moved)
                        self._upgrading = True
                        await self._end_mpv_process()
        except asyncio.CancelledError:
            pass

    async def _watch_process(self):
        """Watch mpv, and put a live stream back on if it dies.

        An explicit stop, or a new play, goes through _kill_mpv(), which
        cancels this task before touching the process -- so reaching the
        restart below means mpv ended on its own, which for a live stream
        means the network took it away rather than the listener.
        """
        attempt = 0
        try:
            while True:
                start = asyncio.get_event_loop().time()
                silent_since = None
                last_check = 0.0
                played = False
                while self._process and self._process.poll() is None:
                    await asyncio.sleep(0.25)
                    now = asyncio.get_event_loop().time()
                    if now - last_check < STALL_POLL_SECS:
                        continue
                    last_check = now
                    if (self._current_playback_state != 'playing'
                            or not self._restartable()):
                        silent_since = None
                        continue
                    if await self._mpv_is_silent():
                        silent_since = silent_since or now
                        limit = STALL_SECS if played else STARTUP_SECS
                        if now - silent_since >= limit:
                            logger.info(
                                "Live stream %s for %.0fs with mpv still "
                                "running; restarting it",
                                "silent" if played else "never started",
                                now - silent_since)
                            await self._end_mpv_process()
                            break
                    else:
                        played = True
                        silent_since = None
                if self._current_playback_state != 'playing':
                    return
                elapsed = asyncio.get_event_loop().time() - start
                # Log stderr if mpv died quickly (likely a playback error)
                if elapsed < 5.0 and self._process and self._process.stderr:
                    try:
                        err = self._process.stderr.read(2000)
                        if err:
                            logger.warning("mpv exited after %.1fs, stderr: %s",
                                           elapsed, err.decode(errors='replace').strip())
                    except Exception:
                        pass
                self._process = None
                logger.info("mpv process ended (after %.1fs)", elapsed)

                # A stream that played for a good while and then broke is a
                # fresh problem, not a continuing one. Time spent silent is
                # not time spent playing, though: counting it reset the
                # attempt on every failed start, because failing to start
                # takes STARTUP_SECS, which is long enough to look like
                # recovery. That left the step down below unreachable in
                # exactly the case it was written for, and every restart
                # logged as "attempt 1 of 5" forever.
                if played and elapsed >= RESTART_RESET_SECS:
                    attempt = 0
                # An exit we asked for, to move up a rung, is not a fault:
                # it must not count towards giving up, and must certainly
                # not provoke a step back down.
                if self._upgrading:
                    self._upgrading = False
                    attempt = 0
                if not self._restartable() or attempt >= len(RESTART_DELAYS):
                    self._current_playback_state = 'stopped'
                    return

                # One failed restart is enough to suspect the link cannot
                # carry this bitrate. Trying the same one five times over
                # would just be five more silences.
                if attempt >= 1:
                    lower = await self._step_down()
                    if lower:
                        logger.info("Restart did not hold; dropping to a "
                                    "lower bitrate: %s", lower)

                delay = RESTART_DELAYS[attempt]
                attempt += 1
                logger.info("Live stream ended by itself; restarting in %ss "
                            "(attempt %d of %d)", delay, attempt,
                            len(RESTART_DELAYS))
                await asyncio.sleep(delay)
                if not self._relaunch_mpv():
                    self._current_playback_state = 'stopped'
                    return
        except asyncio.CancelledError:
            pass

    async def _mpv_ipc(self, *args) -> bool:
        """Send a command to mpv via IPC socket."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._mpv_ipc_sync, *args)

    def _mpv_ipc_sync(self, *args) -> bool:
        import socket as sock
        s = sock.socket(sock.AF_UNIX, sock.SOCK_STREAM)
        s.settimeout(2)
        try:
            s.connect(IPC_SOCKET)
            cmd = json.dumps({'command': list(args)}) + '\n'
            s.sendall(cmd.encode())
            return True
        except Exception as e:
            logger.error("mpv IPC error: %s", e)
            return False
        finally:
            s.close()

    async def _mpv_ipc_get(self, prop):
        """Read one mpv property. None if mpv is not there or will not say.

        _mpv_ipc() above sends and forgets, which is all a set_property
        needs; a get has to read the reply back off the same socket.
        """
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._mpv_ipc_get_sync, prop)

    def _mpv_ipc_get_sync(self, prop):
        import socket as sock
        s = sock.socket(sock.AF_UNIX, sock.SOCK_STREAM)
        s.settimeout(2)
        try:
            s.connect(IPC_SOCKET)
            s.sendall((json.dumps({'command': ['get_property', prop]}) + '\n').encode())
            buf = b''
            # mpv pushes its own events down this socket, so the reply is
            # not necessarily the first line back. Only replies carry an
            # 'error' key, so read lines until one does, or until the
            # socket timeout gives up.
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    return None
                buf += chunk
                while b'\n' in buf:
                    line, buf = buf.split(b'\n', 1)
                    if not line.strip():
                        continue
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if 'error' in msg:
                        return msg.get('data') if msg['error'] == 'success' else None
        except Exception as e:
            logger.debug("mpv IPC get %s failed: %s", prop, e)
            return None
        finally:
            s.close()

    async def get_position(self):
        """Ask whichever backend currently owns the audio.

        Both of them know; neither of them volunteers it. go-librespot
        reports milliseconds in /status, mpv reports seconds over its IPC
        socket, and the media broadcast carries neither — its "position" is
        whatever the track-change event held, which is to say roughly zero,
        for the whole track.
        """
        if self._active_backend == 'mpv':
            pos = await self._mpv_ipc_get('time-pos')
            dur = await self._mpv_ipc_get('duration')
            if pos is None or not dur:
                return None
            return int(float(pos) * 1000), int(float(dur) * 1000)

        try:
            status = await self._librespot.status()
        except Exception as e:
            logger.debug("Position: librespot status failed: %s", e)
            return None
        track = (status or {}).get('track') or {}
        pos, dur = track.get('position'), track.get('duration')
        if pos is None or not dur:
            return None
        return int(pos), int(dur)

    async def get_seekable(self):
        """mpv knows; go-librespot plays whole tracks and always can seek."""
        if self._active_backend != 'mpv':
            return None
        value = await self._mpv_ipc_get('seekable')
        # None while mpv is still opening the stream — not an answer, and
        # reporting False there would blink the bar away on every track.
        return None if value is None else bool(value)

    async def fade_volume(self, target: float, duration: float = 0.5):
        """Smoothly fade mpv volume to target (0-100) over duration seconds."""
        if self._active_backend != 'mpv' or not self._process or self._process.poll() is not None:
            return
        steps = 10
        step_delay = duration / steps
        current = getattr(self, '_mpv_volume', 100.0)
        for i in range(1, steps + 1):
            vol = current + (target - current) * (i / steps)
            await self._mpv_ipc('set_property', 'volume', vol)
            await asyncio.sleep(step_delay)
        self._mpv_volume = target


async def main():
    player = LocalPlayer()
    await player.run()


if __name__ == "__main__":
    asyncio.run(main())
