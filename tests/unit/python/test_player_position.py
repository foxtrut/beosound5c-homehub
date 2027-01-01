"""Tests for the seekability the position endpoint reports.

``/player/position`` tells the PLAYING view where the track is. The clock
(web/js/elapsed.js) only needs a duration, but the progress bar
(web/js/playing-progress.js) needs to know whether that duration means
anything: mpv reports one for a live stream too — on DR's HLS radio it is
the sliding window, with the position tracking the live edge — so a bar
drawn from duration alone moves and means nothing.

The distinction that matters here is **absent** versus **false**. A player
that cannot answer leaves the key out, and a caller must treat that as
"go ahead"; only an explicit false hides the bar. Getting those two
confused would either hide the bar on every player that keeps quiet, or
draw one across a live radio stream.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest

from lib.player_base import PlayerBase


class _PositionPlayer(PlayerBase):
    id = "fake"
    name = "Fake"
    port = 8766

    def __init__(self, reading=None, seekable=None):
        super().__init__()
        self._reading = reading
        self._seekable = seekable

    async def play(self, uri=None, url=None, track_uri=None, meta=None,
                   radio=False, track_uris=None):
        return True

    async def pause(self):
        return True

    async def stop(self):
        return True

    async def get_position(self):
        return self._reading

    async def get_seekable(self):
        return self._seekable


def _position(player):
    resp = asyncio.run(player._handle_position(MagicMock()))
    return json.loads(resp.body)


def test_unsupported_player_reports_only_that():
    assert _position(_PositionPlayer()) == {"supported": False}


def test_silent_player_leaves_seekability_out():
    """The base class answers None, and None is not an answer. The key has to
    be absent rather than false, or every player that cannot say would lose
    its bar."""
    body = _position(_PositionPlayer(reading=(12_000, 240_000)))
    assert body["supported"] is True
    assert body["position_ms"] == 12_000
    assert body["duration_ms"] == 240_000
    assert "seekable" not in body


def test_live_stream_says_so_explicitly():
    body = _position(_PositionPlayer(reading=(125_000, 129_000), seekable=False))
    assert body["seekable"] is False


def test_a_real_track_is_seekable():
    body = _position(_PositionPlayer(reading=(12_000, 240_000), seekable=True))
    assert body["seekable"] is True


class TestLocalSeekable:
    """local.py is the one player that can actually ask."""

    def _player(self, backend, value):
        from players.local import LocalPlayer
        player = LocalPlayer.__new__(LocalPlayer)
        player._active_backend = backend

        async def fake_get(prop):
            assert prop == "seekable"
            return value

        player._mpv_ipc_get = fake_get
        return player

    def test_mpv_answer_is_passed_through(self):
        assert asyncio.run(self._player("mpv", True).get_seekable()) is True
        assert asyncio.run(self._player("mpv", False).get_seekable()) is False

    def test_mpv_still_opening_the_stream_is_not_an_answer(self):
        """mpv has no opinion until it has opened the stream. Reporting False
        there would blink the bar away at the start of every track."""
        assert asyncio.run(self._player("mpv", None).get_seekable()) is None

    def test_librespot_is_not_asked(self):
        """go-librespot plays whole tracks and has no such property; None
        leaves the bar alone rather than hiding it on every Spotify track."""
        from players.local import LocalPlayer
        player = LocalPlayer.__new__(LocalPlayer)
        player._active_backend = "librespot"

        async def boom(prop):
            raise AssertionError("librespot has no mpv socket to ask")

        player._mpv_ipc_get = boom
        assert asyncio.run(player.get_seekable()) is None
