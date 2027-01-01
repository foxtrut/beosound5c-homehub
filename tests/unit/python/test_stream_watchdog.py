"""A live stream that dies on its own is put back on.

ffmpeg's reconnect options cover a broken request, not a playlist that
cannot be reloaded: when the link goes away entirely the HLS demuxer
reaches EOF and mpv exits. Measured on the device, mpv ended after 68 s
on a bad wifi link and nothing brought it back, so the room stayed quiet
long after the network returned.

The watchdog lives in _watch_process(). An explicit stop or a new play
goes through _kill_mpv(), which cancels that task first, so anything the
watchdog sees is mpv ending by itself.
"""

import asyncio
import time

import pytest

from players import local as local_mod
from players.local import LocalPlayer

LIVE = "https://drliveradio2.akamaized.net/hls/live/2118698/p3/masterab.m3u8"


class FakeProc:
    """An mpv that is already gone by the time it is polled."""

    def __init__(self):
        self.stderr = None

    def poll(self):
        return 0


def make_player(url, cmd=("mpv", "x")):
    p = LocalPlayer.__new__(LocalPlayer)
    p._process = FakeProc()
    p._current_playback_state = "playing"
    p._current_url = url
    p._mpv_cmd = list(cmd) if cmd else None
    p._mpv_env = {}
    p._playing_url = url
    p._variants = []          # no ladder: these tests are about restarting
    p._upgrading = False
    p._working_rung = 0
    return p


def run_watchdog(player, delays, monkeypatch):
    """Run the watcher to completion, counting restarts."""
    monkeypatch.setattr(local_mod, "RESTART_DELAYS", delays)
    restarts = []

    def relaunch():
        restarts.append(True)
        player._process = FakeProc()
        return True

    player._relaunch_mpv = relaunch
    asyncio.run(asyncio.wait_for(player._watch_process(), 5))
    return len(restarts)


def test_live_stream_is_restarted(monkeypatch):
    p = make_player(LIVE)
    assert run_watchdog(p, (0, 0, 0), monkeypatch) == 3


def test_it_gives_up_rather_than_hammering_a_dead_station(monkeypatch):
    """Two delays configured means two attempts, then silence admitted."""
    p = make_player(LIVE)
    assert run_watchdog(p, (0, 0), monkeypatch) == 2
    assert p._current_playback_state == "stopped"


@pytest.mark.parametrize("url", ["/media/usb/track.flac",
                                 "file:///media/usb/track.flac"])
def test_a_finished_file_stays_finished(url, monkeypatch):
    p = make_player(url)
    assert run_watchdog(p, (0, 0), monkeypatch) == 0
    assert p._current_playback_state == "stopped"


def test_nothing_is_restarted_without_an_argv(monkeypatch):
    p = make_player(LIVE, cmd=None)
    assert run_watchdog(p, (0, 0), monkeypatch) == 0


def test_a_stopped_player_is_left_alone(monkeypatch):
    """mpv exiting after the listener stopped is not a fault to repair."""
    p = make_player(LIVE)
    p._current_playback_state = "stopped"
    assert run_watchdog(p, (0, 0), monkeypatch) == 0


def test_restartable_only_for_network_urls():
    assert make_player(LIVE)._restartable()
    assert make_player("http://live-icy.dr.dk/A/A05H.mp3")._restartable()
    assert not make_player("/media/usb/track.flac")._restartable()
    assert not make_player(LIVE, cmd=None)._restartable()


class LiveProc:
    """An mpv that stays up -- the stall case, not the crash case."""

    def __init__(self):
        self.stderr = None
        self.terminated = False

    def poll(self):
        return None if not self.terminated else 0

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0


def make_stalled_player(silent, url=LIVE, state="playing"):
    p = LocalPlayer.__new__(LocalPlayer)
    p._process = LiveProc()
    p._current_playback_state = state
    p._current_url = url
    p._mpv_cmd = ["mpv", "x"]
    p._mpv_env = {}
    p._playing_url = url
    p._variants = []
    p._upgrading = False
    p._working_rung = 0

    async def is_silent():
        return silent
    p._mpv_is_silent = is_silent
    return p


def run_until_restart(player, monkeypatch, timeout=5):
    """Run the watcher, allowing exactly one restart, then stop."""
    monkeypatch.setattr(local_mod, "STALL_POLL_SECS", 0)
    monkeypatch.setattr(local_mod, "STALL_SECS", 0)
    monkeypatch.setattr(local_mod, "STARTUP_SECS", 0)
    monkeypatch.setattr(local_mod, "RESTART_DELAYS", ())
    restarts = []

    def relaunch():
        restarts.append(True)
        return True

    player._relaunch_mpv = relaunch
    asyncio.run(asyncio.wait_for(player._watch_process(), timeout))
    return restarts


def test_a_silent_but_living_mpv_is_restarted(monkeypatch):
    """The failure the crash watchdog misses: alive, playing, no sound.

    Both windows are zero here, so this covers the restart path itself.
    Which window applies is the business of the slow-start tests below.
    """
    p = make_stalled_player(silent=True)
    proc = p._process          # the watcher clears the attribute as it goes
    run_until_restart(p, monkeypatch)
    assert proc.terminated, "mpv should have been stopped"
    assert p._current_playback_state == "stopped"


def test_a_playing_stream_is_left_alone(monkeypatch):
    """Not silent means working; the watcher must not interfere."""
    p = make_stalled_player(silent=False)
    monkeypatch.setattr(local_mod, "STALL_POLL_SECS", 0)
    monkeypatch.setattr(local_mod, "STALL_SECS", 0)
    task = asyncio.run(_run_briefly(p))
    assert not p._process.terminated
    assert task is None


async def _run_briefly(player):
    t = asyncio.ensure_future(player._watch_process())
    await asyncio.sleep(0.4)
    t.cancel()
    try:
        await t
    except asyncio.CancelledError:
        pass
    return None


def test_a_paused_stream_is_not_treated_as_stalled(monkeypatch):
    """Pause makes mpv idle too; silence the listener chose is not a fault."""
    p = make_stalled_player(silent=True, state="paused")
    monkeypatch.setattr(local_mod, "STALL_POLL_SECS", 0)
    monkeypatch.setattr(local_mod, "STALL_SECS", 0)
    asyncio.run(_run_briefly(p))
    assert not p._process.terminated


def test_a_local_file_is_not_treated_as_stalled(monkeypatch):
    p = make_stalled_player(silent=True, url="/media/usb/track.flac")
    monkeypatch.setattr(local_mod, "STALL_POLL_SECS", 0)
    monkeypatch.setattr(local_mod, "STALL_SECS", 0)
    asyncio.run(_run_briefly(p))
    assert not p._process.terminated


def make_slow_starter(monkeypatch, silent_polls):
    """An mpv that says nothing for a while, then starts playing."""
    p = make_stalled_player(silent=True)
    calls = {"n": 0}

    async def is_silent():
        calls["n"] += 1
        return calls["n"] <= silent_polls
    p._mpv_is_silent = is_silent
    monkeypatch.setattr(local_mod, "STALL_POLL_SECS", 0)
    return p, calls


def test_a_slow_start_is_not_a_stall(monkeypatch):
    """The regression this cost us: mpv killed before it ever made a sound.

    On the device every mpv was being stopped at exactly the stall window,
    because core-idle is true while a stream is still connecting and
    filling its buffer. A link that takes 17 s to produce its first note
    never got past a 20 s window, so the radio never played at all.
    """
    p, _ = make_slow_starter(monkeypatch, silent_polls=40)
    proc = p._process
    # Short stall window, generous startup window: the stream is quiet for
    # a good while and must still be left alone to get going.
    monkeypatch.setattr(local_mod, "STALL_SECS", 0)
    monkeypatch.setattr(local_mod, "STARTUP_SECS", 3600)
    asyncio.run(_run_briefly(p))
    assert not proc.terminated, "a stream still starting must be left alone"


def test_a_stream_that_never_starts_is_restarted(monkeypatch):
    """Patience has a limit: silence that never ends is still a fault."""
    p, _ = make_slow_starter(monkeypatch, silent_polls=10 ** 6)
    proc = p._process
    monkeypatch.setattr(local_mod, "STARTUP_SECS", 0)
    monkeypatch.setattr(local_mod, "RESTART_DELAYS", ())
    p._relaunch_mpv = lambda: True
    asyncio.run(asyncio.wait_for(p._watch_process(), 5))
    assert proc.terminated


def test_silence_after_sound_uses_the_short_window(monkeypatch):
    """Once a stream has played, 20 s of nothing is a stall, not a start."""
    p = make_stalled_player(silent=True)
    proc = p._process
    calls = {"n": 0}

    async def is_silent():
        calls["n"] += 1
        return calls["n"] != 1      # plays once, then silent for good
    p._mpv_is_silent = is_silent
    monkeypatch.setattr(local_mod, "STALL_POLL_SECS", 0)
    monkeypatch.setattr(local_mod, "STALL_SECS", 0)
    monkeypatch.setattr(local_mod, "STARTUP_SECS", 3600)
    monkeypatch.setattr(local_mod, "RESTART_DELAYS", ())
    p._relaunch_mpv = lambda: True
    asyncio.run(asyncio.wait_for(p._watch_process(), 5))
    assert proc.terminated, "a stream that played and went quiet is stalled"


# --- the bitrate ladder -------------------------------------------------

MASTER = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=324857,CODECS="mp4a.40.2"
playlist-320000.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=324857,CODECS="mp4a.40.2"
https://dr.example/hls/2118698-b/p3/playlist-320000.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=106058,CODECS="mp4a.40.2"
playlist-96000.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=106058,CODECS="mp4a.40.2"
https://dr.example/hls/2118698-b/p3/playlist-96000.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=262343,CODECS="mp4a.40.2"
playlist-256000.m3u8
"""

MEDIA = """#EXTM3U
#EXT-X-TARGETDURATION:6
#EXTINF:6.0,
segment1.aac
"""


class FakeResponse:
    def __init__(self, text):
        self._text = text.encode()

    def read(self, n=None):
        return self._text

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def serve(text):
    return lambda url, timeout=None: FakeResponse(text)


def test_variants_are_highest_first_and_one_per_bitrate(monkeypatch):
    monkeypatch.setattr(local_mod.urllib.request, "urlopen", serve(MASTER))
    got = local_mod.hls_variants("https://dr.example/hls/2118698/p3/master.m3u8")
    assert got == [
        "https://dr.example/hls/2118698/p3/playlist-320000.m3u8",
        "https://dr.example/hls/2118698/p3/playlist-256000.m3u8",
        "https://dr.example/hls/2118698/p3/playlist-96000.m3u8",
    ], "highest first, relative URLs resolved, the backup origin dropped"

    # DR lists the primary origin first and the backup second for each
    # bitrate, which is why keeping the first of each is the right rule.
    assert not any("-b/" in u for u in got)


def test_a_plain_stream_has_no_ladder(monkeypatch):
    monkeypatch.setattr(local_mod.urllib.request, "urlopen", serve(MEDIA))
    assert local_mod.hls_variants("https://dr.example/p3/playlist.m3u8") == []


def test_an_unreachable_playlist_has_no_ladder(monkeypatch):
    def boom(url, timeout=None):
        raise OSError("no route to host")
    monkeypatch.setattr(local_mod.urllib.request, "urlopen", boom)
    assert local_mod.hls_variants("https://dr.example/p3/master.m3u8") == []


def ladder_player(variants, playing):
    p = LocalPlayer.__new__(LocalPlayer)
    p._current_url = "https://dr.example/master.m3u8"
    p._mpv_cmd = ["mpv", "--ao=pulse", playing, "--no-video"]
    p._playing_url = playing
    p._variants = variants
    p._upgrading = False
    p._working_rung = 0
    return p


def test_the_first_step_down_skips_the_rung_mpv_was_already_on():
    """The master playlist is the top rung, not a rung above it.

    Left to itself the demuxer takes the highest variant, so stepping
    from the master to that same variant changes the URL and nothing
    else. On the device that wasted a full minute of silence.
    """
    rungs = ["https://dr.example/320.m3u8", "https://dr.example/256.m3u8",
             "https://dr.example/96.m3u8"]
    p = ladder_player(rungs, "https://dr.example/master.m3u8")
    assert asyncio.run(p._step_down()) == rungs[1], "should skip 320k"
    assert "https://dr.example/master.m3u8" not in p._mpv_cmd


def test_each_step_goes_one_rung_lower():
    rungs = ["https://dr.example/320.m3u8", "https://dr.example/256.m3u8",
             "https://dr.example/96.m3u8"]
    p = ladder_player(rungs, rungs[0])
    assert asyncio.run(p._step_down()) == rungs[1]
    assert asyncio.run(p._step_down()) == rungs[2]


def test_the_bottom_rung_is_the_end_of_it():
    """Nothing lower to try means the watchdog just keeps retrying."""
    rungs = ["https://dr.example/320.m3u8", "https://dr.example/96.m3u8"]
    p = ladder_player(rungs, rungs[-1])
    assert asyncio.run(p._step_down()) is None
    assert rungs[-1] in p._mpv_cmd, "the argv must be left as it was"


def test_a_stream_without_variants_cannot_step_down():
    p = ladder_player([], "http://live-icy.dr.dk/A/A05H.mp3")
    assert asyncio.run(p._step_down()) is None


def test_silence_is_not_counted_as_recovery(monkeypatch):
    """The bug that made the step down unreachable.

    Failing to start takes STARTUP_SECS, which is long enough to look
    like a stream that played and then broke. Resetting the attempt count
    on that made every restart "attempt 1 of 5" forever, so the player
    never concluded anything was wrong with the bitrate -- and never gave
    up either.
    """
    p = make_player(LIVE)
    calls = {"n": 0}

    async def never_plays():
        calls["n"] += 1
        return True
    p._mpv_is_silent = never_plays
    monkeypatch.setattr(local_mod, "STALL_POLL_SECS", 0)
    monkeypatch.setattr(local_mod, "STARTUP_SECS", 0)
    # Any elapsed time at all now counts as recovery -- and must still not,
    # because this stream has never made a sound.
    monkeypatch.setattr(local_mod, "RESTART_RESET_SECS", 0)
    assert run_watchdog(p, (0, 0), monkeypatch) == 2, \
        "a stream that never plays must run out of attempts, not loop"


# --- climbing back up ---------------------------------------------------

VARIANT = """#EXTM3U
#EXT-X-TARGETDURATION:6
#EXTINF:6.0,
segment-1.aac
#EXTINF:6.0,
segment-2.aac
"""


class FakeSegment:
    """A segment that takes `seconds` of wall time to hand over."""

    def __init__(self, seconds, chunks=4):
        self._seconds, self._chunks = seconds, chunks
        self._left = chunks

    def read(self, n=None):
        if self._left <= 0:
            return b""
        self._left -= 1
        time.sleep(self._seconds / self._chunks)
        return b"x" * 1024

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def serve_probe(download_seconds):
    def opener(url, timeout=None):
        if url.endswith(".m3u8"):
            return FakeResponse(VARIANT)
        return FakeSegment(download_seconds)
    return opener


def test_a_fast_segment_measures_above_real_time(monkeypatch):
    """Six seconds of audio fetched in about one means six times over."""
    monkeypatch.setattr(local_mod.urllib.request, "urlopen", serve_probe(0.2))
    rate = local_mod.probe_variant("https://dr.example/p3/playlist-320000.m3u8")
    assert rate is not None and rate > 4, rate


def test_a_segment_slower_than_its_audio_is_abandoned(monkeypatch):
    """The probe must not drag on competing with what is playing."""
    monkeypatch.setattr(local_mod.urllib.request, "urlopen", serve_probe(0.4))
    monkeypatch.setattr(local_mod.time, "monotonic",
                        _clock([0.0, 9.0, 9.0, 9.0]))
    assert local_mod.probe_variant("https://dr.example/p3/p.m3u8") == 0.0


def test_an_unreadable_playlist_is_not_evidence(monkeypatch):
    def boom(url, timeout=None):
        raise OSError("down")
    monkeypatch.setattr(local_mod.urllib.request, "urlopen", boom)
    assert local_mod.probe_variant("https://dr.example/p3/p.m3u8") is None


def _clock(values):
    it = iter(values)
    last = [0.0]

    def now():
        try:
            last[0] = next(it)
        except StopIteration:
            pass
        return last[0]
    return now


def test_step_up_goes_one_rung_higher():
    rungs = ["https://dr.example/320.m3u8", "https://dr.example/256.m3u8",
             "https://dr.example/96.m3u8"]
    p = ladder_player(rungs, rungs[2])
    assert asyncio.run(p._step_up()) == rungs[1]
    assert asyncio.run(p._step_up()) == rungs[0]
    assert asyncio.run(p._step_up()) is None, "nothing above the top rung"


def probing_player(rungs, playing):
    p = ladder_player(rungs, playing)
    p._current_playback_state = "playing"
    p._process = LiveProc()
    p._mpv_is_silent = _never_silent
    return p


async def _never_silent():
    return False


def run_prober(player, monkeypatch, probe_results):
    """Feed the prober a fixed run of results, then stop it.

    The prober loops forever by design, so the test cancels it once the
    results are used up. It must not be stopped by raising out of the
    probe itself: that call goes through a worker thread, where a
    BaseException does not come back cleanly and the loop just hangs.
    """
    monkeypatch.setattr(local_mod, "PROBE_INTERVAL", 0)
    monkeypatch.setattr(local_mod, "PROBE_MARGIN", 2.0)
    monkeypatch.setattr(local_mod, "PROBE_GOOD_NEEDED", 4)
    seen = {"n": 0}

    def probe(url):
        seen["n"] += 1
        i = seen["n"] - 1
        # Past the end, report nothing readable: that is the one answer the
        # prober ignores, so the wind-down cannot change the outcome.
        return probe_results[i] if i < len(probe_results) else None
    monkeypatch.setattr(local_mod, "probe_variant", probe)

    async def go():
        task = asyncio.ensure_future(player._probe_upward())
        # Generous, and costs nothing: each turn is a bare event-loop yield.
        for _ in range(4000):
            if task.done() or seen["n"] >= len(probe_results):
                break
            await asyncio.sleep(0)
        # The last result still has to be acted on -- the step up happens
        # after the probe returns, not during it.
        for _ in range(200):
            if task.done():
                break
            await asyncio.sleep(0)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(asyncio.wait_for(go(), 10))


def test_four_good_probes_earn_the_step_up(monkeypatch):
    rungs = ["https://dr.example/320.m3u8", "https://dr.example/96.m3u8"]
    p = probing_player(rungs, rungs[1])
    run_prober(p, monkeypatch, [5.0, 5.0, 5.0, 5.0])
    assert p._playing_url == rungs[0], "should have moved up"
    assert p._upgrading, "the watcher must be told this exit was ours"
    assert p._process.terminated


def test_one_bad_probe_starts_the_count_again(monkeypatch):
    """Sustained headroom, not a lucky moment."""
    rungs = ["https://dr.example/320.m3u8", "https://dr.example/96.m3u8"]
    p = probing_player(rungs, rungs[1])
    run_prober(p, monkeypatch, [5.0, 5.0, 5.0, 0.5, 5.0, 5.0, 5.0])
    assert p._playing_url == rungs[1], "three good, one bad, three good"
    assert not p._upgrading


def test_an_unreadable_probe_neither_counts_nor_clears(monkeypatch):
    rungs = ["https://dr.example/320.m3u8", "https://dr.example/96.m3u8"]
    p = probing_player(rungs, rungs[1])
    run_prober(p, monkeypatch, [5.0, 5.0, None, 5.0, 5.0])
    assert p._playing_url == rungs[0], "the unreadable one is simply skipped"


def test_the_working_rung_is_remembered_and_saved(monkeypatch, tmp_path):
    """Saved as a position, and to disk, so nothing starts the search over.

    A position rather than the station's URL because bandwidth belongs to
    the link: every station then opens where the link last worked, instead
    of each one paying the ladder's cost separately.
    """
    store = tmp_path / "stream-rung"
    monkeypatch.setattr(local_mod, "WORKING_RUNG_FILE", str(store))
    rungs = ["https://dr.example/320.m3u8", "https://dr.example/96.m3u8"]
    p = probing_player(rungs, rungs[1])
    run_prober(p, monkeypatch, [0.5])
    assert p._working_rung == 1
    assert store.read_text().strip() == "1", "must survive a restart"


def test_a_saved_rung_is_read_back(monkeypatch, tmp_path):
    store = tmp_path / "stream-rung"
    monkeypatch.setattr(local_mod, "WORKING_RUNG_FILE", str(store))
    local_mod.save_working_rung(2)
    assert local_mod.load_working_rung() == 2


@pytest.mark.parametrize("content", ["", "  ", "nonsense", "-3"])
def test_an_unusable_store_means_the_top_rung(monkeypatch, tmp_path, content):
    """Starting too high costs a minute; too low costs quality for nothing."""
    store = tmp_path / "stream-rung"
    store.write_text(content)
    monkeypatch.setattr(local_mod, "WORKING_RUNG_FILE", str(store))
    assert local_mod.load_working_rung() == 0


def test_a_missing_store_means_the_top_rung(monkeypatch, tmp_path):
    monkeypatch.setattr(local_mod, "WORKING_RUNG_FILE",
                        str(tmp_path / "nothing-here"))
    assert local_mod.load_working_rung() == 0


def test_a_station_opens_on_the_rung_the_link_manages(monkeypatch):
    rungs = ["https://dr.example/320.m3u8", "https://dr.example/256.m3u8",
             "https://dr.example/96.m3u8"]
    p = ladder_player(rungs, "https://dr.example/master.m3u8")
    monkeypatch.setattr(local_mod, "hls_variants", lambda url: rungs)
    p._working_rung = 2
    got = asyncio.run(p._variant_for_rung("https://dr.example/master.m3u8"))
    assert got == rungs[2]


def test_a_shorter_ladder_opens_at_its_lowest(monkeypatch):
    """Too cautious rather than too hopeful; the prober climbs back up."""
    short = ["https://other.example/hi.m3u8", "https://other.example/lo.m3u8"]
    p = ladder_player(short, "https://other.example/master.m3u8")
    monkeypatch.setattr(local_mod, "hls_variants", lambda url: short)
    p._working_rung = 5
    got = asyncio.run(p._variant_for_rung("https://other.example/master.m3u8"))
    assert got == short[-1]


def test_the_top_rung_opens_the_station_itself(monkeypatch):
    """Nothing to substitute: the station's own URL is what should play."""
    p = ladder_player([], "https://dr.example/master.m3u8")
    p._working_rung = 0
    assert asyncio.run(p._variant_for_rung("https://dr.example/master.m3u8")) is None


def test_nothing_is_probed_at_the_top_rung(monkeypatch):
    rungs = ["https://dr.example/320.m3u8", "https://dr.example/96.m3u8"]
    p = probing_player(rungs, rungs[0])
    run_prober(p, monkeypatch, [5.0, 5.0, 5.0, 5.0, 5.0])
    assert p._playing_url == rungs[0]
    assert not p._upgrading, "there is nothing above the top to move to"
