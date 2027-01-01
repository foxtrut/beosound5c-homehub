/**
 * The progress bar on the PLAYING view.
 *
 * A thin bar under the elapsed-time row. The digits are elapsed.js's job and
 * this file deliberately does not touch them: a bar is read at a glance from
 * across the room, the digits say how much is left, and together they are one
 * row of information rather than two competing ones.
 *
 * It reads the same `/player/position` the clock does, with its own poll
 * rather than a hook into elapsed.js. One extra request every five seconds to
 * a service on this machine costs nothing, and the alternative — reaching
 * into another module's state — would mean carrying a patch to it through
 * every upstream release.
 *
 * Nothing ticks once a second. The bar is anchored on the position the
 * player reported and then handed a `width <remaining>ms linear` transition,
 * so the sweep itself runs in CSS and the next poll only corrects it. That
 * also survives the device's clock jumping when NTP lands, which a
 * wall-clock calculation would not.
 *
 * The bar is shown only where the position means something. Live radio has a
 * duration — mpv reports the HLS sliding window, 129 s on DR P4, with the
 * position tracking the live edge — so duration alone would draw a bar that
 * moves and means nothing. Seekability is the honest test, and the player
 * reports it alongside the position.
 *
 * Not in the immersive view: that one is for looking at the cover.
 *
 * Nothing here runs unless PLAYING is mounted. See media-manager.js.
 */
(function () {
    'use strict';

    const POLL_MS = 5000;

    let timer = null;

    function row() {
        return document.getElementById('media-progress');
    }

    function playerUrl(path) {
        return getServiceUrl('playerUrl', 8766) + path;
    }

    /** Park the fill where the player says we are, then sweep to the end.
     *
     *  Two writes with a reflow between them: without it the browser
     *  collapses them into one and the bar jumps to the end at once. The
     *  duration travels as a custom property rather than an inline
     *  transition because hardware-input.js strips inline transitions to
     *  keep the laser pointer snappy.
     */
    function anchor(fill, positionMs, durationMs, playing) {
        const pct = Math.max(0, Math.min(100, (positionMs / durationMs) * 100));
        fill.style.setProperty('--bs5c-progress-ms', '0ms');
        fill.style.width = pct.toFixed(2) + '%';
        if (!playing) return;
        void fill.offsetWidth;
        fill.style.setProperty('--bs5c-progress-ms',
                               Math.max(0, Math.round(durationMs - positionMs)) + 'ms');
        fill.style.width = '100%';
    }

    function clear(el) {
        const fill = el.querySelector('.bs5c-progress-fill');
        if (fill) {
            fill.style.setProperty('--bs5c-progress-ms', '0ms');
            fill.style.width = '0';
        }
        el.classList.remove('progress-visible');
    }

    function paint(d) {
        const el = row();
        if (!el) return;
        // The row reserves its height for any player that can report a
        // position, exactly as the clock's row does, so a stream with no
        // duration does not shuffle the panel.
        el.classList.toggle('progress-reserved', !!(d && d.supported));
        if (!d || !d.supported || !d.duration_ms || d.seekable === false) {
            clear(el);
            return;
        }
        el.classList.add('progress-visible');
        anchor(el.querySelector('.bs5c-progress-fill'),
               d.position_ms, d.duration_ms, d.state === 'playing');
    }

    async function poll() {
        try {
            const r = await fetch(playerUrl('/player/position'), { cache: 'no-store' });
            if (!r.ok) throw new Error(`HTTP ${r.status}`);
            const d = await r.json();
            // Stopped while this was in flight: don't bring the bar back.
            if (!timer) return;
            paint(d);
            // The player is also the only one that knows this playback is
            // paused — the source's "paused" registration never reaches the
            // UI as media (see MediaManager.applyPlaybackState). Only where
            // it actually answered: an unsupported player says nothing about
            // a state it does not track.
            if (d && d.supported && typeof d.state === 'string') {
                window.uiStore?.media?.applyPlaybackState?.(d.state === 'playing');
            }
        } catch (e) {
            // A player that is down leaves no bar rather than a frozen one.
            paint(null);
        }
    }

    function start() {
        if (timer) return;
        timer = setInterval(poll, POLL_MS);
        poll();
    }

    function stop() {
        clearInterval(timer);
        timer = null;
        const el = row();
        if (el) {
            clear(el);
            el.classList.remove('progress-reserved');
        }
    }

    /** A track change restarts the sweep without waiting for the next poll. */
    function reset() {
        if (timer) poll();
    }

    const api = { start, stop, reset, _paint: paint, _anchor: anchor };

    if (typeof module !== 'undefined' && module.exports) {
        module.exports = api;          // Node.js environment (unit tests)
    } else {
        window.PlayingProgress = api;
    }
})();
