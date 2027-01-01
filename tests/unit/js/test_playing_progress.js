/**
 * Tests for the PLAYING progress bar (web/js/playing-progress.js).
 *
 * The bar is drawn by CSS, not by a timer: the fill is parked where the
 * player says we are and then handed a transition long enough to reach the
 * end. Two things can go quietly wrong there and neither would throw.
 *
 * The first is the pair of width writes. Without a reflow between them the
 * browser collapses them and the bar leaps to the end immediately, which
 * looks like a finished track rather than a starting one. The order of the
 * writes is pinned here.
 *
 * The second is seekability. mpv reports a duration for a live stream too —
 * the HLS sliding window — so a bar drawn from duration alone moves and
 * means nothing. Absent and false are different answers: a player that
 * keeps quiet must keep its bar.
 *
 * Run with: node --test tests/unit/js/test_playing_progress.js
 */

const { describe, it, beforeEach } = require('node:test');
const assert = require('node:assert/strict');

let reflows = 0;

function fakeFill() {
    const writes = [];
    const props = {};
    return {
        writes,
        props,
        get offsetWidth() { reflows++; writes.push(['reflow', null]); return 1; },
        style: {
            setProperty: (k, v) => { props[k] = v; writes.push([k, v]); },
            set width(v) { writes.push(['width', v]); },
            get width() { return writes.filter(w => w[0] === 'width').pop()?.[1] ?? ''; },
        },
    };
}

let fill = fakeFill();
const row = {
    _classes: new Set(),
    querySelector: () => fill,
};
row.classList = {
    add: (c) => row._classes.add(c),
    remove: (c) => row._classes.delete(c),
    contains: (c) => row._classes.has(c),
    toggle: (c, on) => on ? row._classes.add(c) : row._classes.delete(c),
};

global.document = { getElementById: () => row };
global.window = {};
global.getServiceUrl = () => 'http://localhost:8766';

const progress = require('../../../web/js/playing-progress.js');

beforeEach(() => {
    reflows = 0;
    fill = fakeFill();
    row._classes.clear();
});

describe('what the bar is shown for', () => {
    it('reserves its row for any player that can report a position', () => {
        progress._paint({ supported: true, position_ms: 0, duration_ms: 0 });
        assert.ok(row.classList.contains('progress-reserved'));
        assert.ok(!row.classList.contains('progress-visible'));
    });

    it('leaves no row at all for a player that cannot', () => {
        progress._paint({ supported: false });
        assert.ok(!row.classList.contains('progress-reserved'));
    });

    it('draws nothing for a live stream', () => {
        progress._paint({ supported: true, position_ms: 125_000,
                          duration_ms: 129_000, state: 'playing',
                          seekable: false });
        assert.ok(row.classList.contains('progress-reserved'));
        assert.ok(!row.classList.contains('progress-visible'));
    });

    it('draws for a player that says nothing about seeking', () => {
        progress._paint({ supported: true, position_ms: 12_000,
                          duration_ms: 240_000, state: 'playing' });
        assert.ok(row.classList.contains('progress-visible'));
    });

    it('draws nothing when the player is unreachable', () => {
        progress._paint({ supported: true, position_ms: 1, duration_ms: 2,
                          state: 'playing', seekable: true });
        progress._paint(null);
        assert.ok(!row.classList.contains('progress-visible'));
        assert.equal(fill.style.width, '0');
    });
});

describe('the sweep', () => {
    it('parks at the reported position, then runs to the end', () => {
        progress._anchor(fill, 60_000, 240_000, true);
        assert.deepEqual(fill.writes, [
            ['--bs5c-progress-ms', '0ms'],
            ['width', '25.00%'],
            ['reflow', null],
            ['--bs5c-progress-ms', '180000ms'],
            ['width', '100%'],
        ]);
    });

    it('forces a reflow between the two widths', () => {
        progress._anchor(fill, 1_000, 10_000, true);
        assert.equal(reflows, 1);
    });

    it('stands still while paused', () => {
        progress._anchor(fill, 60_000, 240_000, false);
        assert.deepEqual(fill.writes, [
            ['--bs5c-progress-ms', '0ms'],
            ['width', '25.00%'],
        ]);
        assert.equal(reflows, 0);
    });

    it('never runs past the end of the track', () => {
        progress._anchor(fill, 250_000, 240_000, true);
        assert.equal(fill.writes[1][1], '100.00%');
        assert.equal(fill.props['--bs5c-progress-ms'], '0ms');
    });
});
