"""A broken live stream must be reconnected, not abandoned.

The radio kept going quiet for seconds at a time. The cause is the wifi
link, but mpv made the worst of it: every one of ffmpeg's reconnect
options is off by default, and `reconnect_streamed` is the one that
decides whether a non-seekable stream -- which is what live radio is --
may be picked up again at all. Without it a dropped connection simply
ended playback.

Buffer size is deliberately not touched, and one test pins that. Measured
on the device against DR's HLS, mpv already holds about 20 s by default;
raising --cache-secs and --demuxer-readahead-secs added no buffer and cost
roughly 5 s before the first sound.
"""

import pytest

from players.local import STREAM_RECONNECT, stream_options

# What the two kinds of station actually are: DR plays HLS from its own
# origin (STATION_STREAM in the radio source), the directory's other
# stations are mostly plain Icecast. Neither is seekable.
DR_HLS = "https://drliveradio2.akamaized.net/hls/live/2118698/p3/masterab.m3u8"
ICECAST = "http://live-icy.dr.dk/A/A05H.mp3"


@pytest.mark.parametrize("url", [DR_HLS, ICECAST])
def test_reconnect_is_enabled_for_live_streams(url):
    lavf = dict(
        o.removeprefix("--stream-lavf-o-append=").split("=", 1)
        for o in stream_options(url)
    )
    assert lavf["reconnect"] == "1"
    assert lavf["reconnect_streamed"] == "1"
    assert lavf["reconnect_on_network_error"] == "1"
    assert int(lavf["reconnect_delay_max"]) > 0


def test_every_reconnect_option_is_passed():
    opts = stream_options(DR_HLS)
    assert len(opts) == len(STREAM_RECONNECT)


def test_each_option_is_its_own_append():
    """The list form of --stream-lavf-o splits on commas.

    Same trap as --http-header-fields: one option per -append, never a
    comma-separated value.
    """
    opts = stream_options(DR_HLS)
    assert opts
    for opt in opts:
        assert opt.startswith("--stream-lavf-o-append=")
        assert "," not in opt


def test_buffer_size_is_left_to_mpv():
    """Pins the measurement: tuning the cache bought nothing and cost 5 s."""
    opts = stream_options(DR_HLS)
    assert not any(o.startswith(("--cache", "--demuxer")) for o in opts)


@pytest.mark.parametrize("url", [
    "/media/usb/track.flac",
    "file:///media/usb/track.flac",
])
def test_local_files_get_nothing(url):
    assert stream_options(url) == []
