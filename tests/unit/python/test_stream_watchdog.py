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

    async def is_silent():
        return silent
    p._mpv_is_silent = is_silent
    return p


def run_until_restart(player, monkeypatch, timeout=5):
    """Run the watcher, allowing exactly one restart, then stop."""
    monkeypatch.setattr(local_mod, "STALL_POLL_SECS", 0)
    monkeypatch.setattr(local_mod, "STALL_SECS", 0)
    monkeypatch.setattr(local_mod, "RESTART_DELAYS", ())
    restarts = []

    def relaunch():
        restarts.append(True)
        return True

    player._relaunch_mpv = relaunch
    asyncio.run(asyncio.wait_for(player._watch_process(), timeout))
    return restarts


def test_a_silent_but_living_mpv_is_restarted(monkeypatch):
    """The failure the crash watchdog misses: alive, playing, no sound."""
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
