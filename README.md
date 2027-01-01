# BeoSound 5c

A modern recreation of the Bang & Olufsen BeoSound 5 experience using web technologies and a Raspberry Pi 5.

**Website: [beosound5c.com](https://beosound5c.com)**

This project replaces the original BeoSound 5 software with a circular arc-based touch UI that integrates with Sonos, Bluesound, and Denon HEOS players (plus experimental WiiM/LinkPlay and B&O Mozart/ASE), music services (Spotify, Apple Music, TIDAL, Plex, Jellyfin, AirPlay 2), and Home Assistant. It works with the original BS5 hardware (rotary encoder, laser pointer, display) and supports BeoRemote One for wireless control.

## About this fork

[foxtrut/beosound5c-homehub](https://github.com/foxtrut/beosound5c-homehub) turns the
BeoSound 5 into a **home hub**: besides music it shows the weather, the family calendar,
the news, a shared to-do list, the contacts and a dashboard — and the whole device speaks
Danish as well as English. Everything from "Quick Start" down is
[mkirsten's](https://github.com/mkirsten/beosound5c) original documentation and still
applies; this fork follows upstream releases (currently **v0.11.0**).

### Sources added

Each one is switched on from the config page like any other source and keeps to its own
port, so it never collides with an upstream source.

#### WEATHER — port 8790

The current temperature with today's range, cloud cover and wind, whether rain is expected
today and how much, an hour-by-hour strip, and below it a looping precipitation radar
(RainViewer tiles on an OpenStreetMap base) centred on your position.

- **Data:** DMI Open Data's Forecast EDR API, the HARMONIE DINI model. No API key.
- **When DMI says no:** it answers `429 Server is busy` for hours at a time — the same DMI
  model is then fetched through [Open-Meteo](https://open-meteo.com/en/docs/dmi-api) and the
  page credits whichever one served the forecast. A failed fetch is retried after 1, 2, 5,
  10, 20 and then 30 minutes rather than waiting out the full refresh interval.
- **Config:** `latitude`, `longitude`, and an optional `location_name` shown instead of the
  coordinates.
- Needs an internet connection. Danish and English.

#### CALENDAR — port 8791

An agenda of what is coming up, grouped by day with "Today" and "Tomorrow" spelled out,
times, location and which calendar an event came from.

- **Data:** a calendar's *secret iCal URL*, not the Google Calendar API — so there is no
  OAuth client to register, no consent screen to complete on a device with no keyboard, and
  no tokens to refresh. Recurring events, their exceptions and all-day events are expanded
  on the device; several calendars merge into one list.
- **Read-only by design:** the device never writes to your calendar.
- **Config:** `url` (Google Calendar → Settings for my calendars → Integrate calendar →
  "Secret address in iCal format"), optional `calendars` for more of them, `days_ahead`
  (1–365) and `timezone`. See [docs/google-calendar.md](docs/google-calendar.md).
- **Treat the URL as a password:** anyone holding it can read that calendar.
- Needs an internet connection. Danish and English.

#### DR NEWS — port 8792

Headlines from DR's public RSS sections, browsable on the arc and opened as full page views,
the same shape upstream's Guardian news source uses.

- **Data:** DR's feeds carry no body text, so each article page is fetched once and its text
  read out of the page's own embedded data, then cached per link — a refresh only fetches
  articles it has not seen. Four at a time, to stay gentle on both DR and the Pi.
- **Config:** optional `feeds` list (defaults to senestenyt, indland, udland, politik, penge,
  kultur, viden, sporten).
- **Limits:** video-only items are skipped since they have no text; sport items that point
  into a live blog show that post. Because the text is read out of dr.dk's own pages, a
  redesign there can break it — the service logs it when most articles come back empty.
- Needs an internet connection. The articles are Danish; the surrounding view is upstream's
  and stays in English.

#### TO-DO — port 8793

A shared list: add and edit the items from a phone, see them on the arc, where GO ticks an
item off and "Clear ticked" clears the done ones.

- **Home network only.** The phone page is at `http://<device-ip>:8793/` and, like every
  other page the device serves, it has no login — anyone on your network can open it.
  **Do not port-forward it.** It does guard against the attacks a home network is still open
  to from a browser: a request has to be addressed to the device itself (DNS-rebinding
  guard), may not come from another site (Origin check), changes need a JSON body, the page
  ships a strict CSP and list text is never rendered as HTML. Page and API share the one
  port on purpose, so access from outside can later be added by putting exactly that port
  behind an authenticating tunnel, without exposing anything else on the device.
- **Storage:** `~/.beosound5c_todo.json` on the device, mode 0600, rewritten atomically.
- Danish and English; on "auto" the phone page follows the phone's own language.

#### CONTACTS — port 8794

The household's contacts on the arc, each tile with a picture when one has been added, and
GO opens the details: phone, e-mail, address, birthday and a note. Edited from a phone page
at `http://<device-ip>:8794/`, linked from the config page.

- **Home network only**, with the same guards as the to-do list — and one more: contacts are
  personal data, so this service never answers another site's page with a CORS grant. Only
  the device's own UI and the phone page can read them.
- **Pictures** are re-encoded when uploaded, which also strips the phone's EXIF and GPS data.
- **Storage:** `~/.beosound5c_contacts.json` and `~/.beosound5c_contacts_photos/`, mode 0600.
- Danish and English.

#### DASHBOARD — port 8795

One screen to glance at rather than browse: clock and date, what is playing, how the device
itself is doing (uptime, CPU temperature, load, memory, disk, network address) and the
electricity price hour by hour for today and tomorrow.

- **Electricity prices** come from [Strømligning](https://stromligning.dk)'s public API (no
  key) as all-in prices per kWh — spot price plus your net company's tariffs, taxes and VAT.
  Tomorrow's are their forecast until the real prices are published around 13:00. **Denmark
  only.**
- **Config:** `electricity_supplier` (your net company's id on stromligning.dk, the
  `netselskab=` value in its links, e.g. `dinel_c`) and `electricity_area`, DK1 west of the
  Great Belt or DK2 east. Without a supplier the page simply leaves the prices out.
- **Costs nothing when idle:** prices are fetched when the page asks and at most every 15
  minutes, and the device data is read from `/proc` on request. Nothing polls in the
  background. Every field is optional — a part that cannot be read is left out rather than
  breaking the page.
- Danish and English.

### Other additions

#### Device language — Danish or English

One setting in the config UI. `auto` follows the browser or the phone; `da` and `en` force
it. It covers the arc menu labels and the views this fork added or translated — Weather,
Calendar, Dashboard, Radio, To-do and Contacts, including the two phone pages. The menu
labels include the entries upstream has added since: HOME, CAST and INPUT. Upstream's own
views have no translation table and stay in English.

#### Bluetooth speaker output

Pair a Bluetooth speaker from the config page and use it as the device's audio output. It
becomes a volume adapter like any other: the tone chain's output is pointed at the speaker
and the volume is set through the PipeWire sink, which reaches the speaker's own amplifier
over AVRCP when it supports that. A watch loop reconnects when the speaker has been switched
off or carried out of range, pairing uses bonding so it survives standby, and standby
disconnects so the speaker can sleep and other devices can borrow it.

The speaker can also be fetched back from the device itself, which is where you are when
you notice it is gone. SYSTEM -> SERVICES -> BLUETOOTH shows it first and on its own --
upstream's card lists every paired device as a "Remote", the speaker among them -- with
whether sound is actually reaching it, since being connected is not the same as being
routed. GO connects it, and lets go of it again when it is connected. Connecting a speaker
that is switched off takes up to twenty seconds, so GO answers at once and the card says
"Connecting" until the router reports otherwise. On a device that plays through anything
else the card is exactly what it was.

Most of the time you should not have to press anything: waking the screen fetches the
speaker back. Upstream powers the output on for volume, a source press or unmute, which
is fine for a BeoLab 5 and leaves a Bluetooth speaker a few seconds behind whatever you
just did. Any wake now tells the router the device is in use -- the short power press
included, which used to say nothing on the way up -- and the router starts connecting
then. Only for Bluetooth output, and only when standby had let the speaker go. A
consequence worth knowing: letting go of the speaker with GO lasts until the next wake or
volume turn, the same as it always did for standby.

### Good to know

- **The phone pages are for the home network.** To-do (8793) and Contacts (8794) have no
  login. Keep them on the LAN; do not forward those ports.
- **Personal data stays on the device**, in the service user's home directory with 0600
  permissions. Nothing is sent anywhere except the requests each source makes to its own
  source of data.
- **Internet is needed** for the weather, the calendar, the news and the electricity prices.
  Everything else works without it.
- **Some of it is Denmark-shaped:** DR's news feeds and Danish electricity prices. The rest
  works anywhere.
- **The iCal URL is a credential.** Anyone who gets hold of it can read that calendar.

### Fixes to the upstream code

Everything here is a change to mkirsten's own code, not to something this fork added.

A fix that upstream makes itself is dropped from here rather than carried: the arc menu
losing a renamed or retranslated title for PLAYING, SCENES, SYSTEM and SHOWING was fixed
upstream in v0.12.0, in the same file and the same line, and in a better way — it keeps the
menu item's other fields instead of rebuilding it — so this fork now uses upstream's.

**Jellyfin**

- **The access token travelled in the stream URL**, where every player, proxy and log on the
  way could keep it — and since Jellyfin 12.1 dropped `?api_key=` authentication it did not
  even work: every track died 1.5–2 seconds in with the source logging "failed stream, not
  advancing". Stream URLs are built without credentials now; the local player gets an
  `Authorization` header instead, a networked speaker fetches the URL itself and has nowhere
  to put a header, so it still gets `api_key` and the log says so at startup rather than
  leaving you with a playlist that dies three seconds into every track. The playlist cache
  that is served to the UI over the LAN no longer carries a token either.
- **The album never reached the PLAYING view** — it showed its em-dash placeholder on every
  Jellyfin track, because the track conversion never carried one. A cache written before the
  field existed is dropped rather than serving album-less tracks forever.

**The PLAYING view**

- **A progress bar under the elapsed time.** Upstream's v0.12 clock says how far into the
  track you are in digits; the bar adds a position you can read at a glance from across the
  room. It reads the same `/player/position` the clock does, with its own poll rather than a
  patch to upstream's module. Nothing ticks once a second: the fill is parked where the
  player says we are and handed a `width <remaining>ms linear` transition, so the sweep runs
  in CSS and the next poll only corrects it — which also survives the device booting with
  the previous shutdown's date and jumping when NTP lands. The row reserves its height
  wherever the clock's row does, so a stream with no duration does not shuffle the panel,
  and there is no bar in the immersive view, which is for looking at the cover.
- **No bar for live radio.** mpv reports a duration for a live HLS stream too — it is the
  sliding window, 129 s on DR P4, with the position tracking the live edge: a bar, moving,
  meaning nothing. Seekability is the honest test, and the player now reports it alongside
  the position. Absent and false are different answers there: a player that cannot say keeps
  its bar, and only an explicit false hides it.
- **The pause glyph and the dimmed artwork stayed off** for everything played locally
  (Jellyfin, Plex, TIDAL, Apple Music, USB, news, Spotify via librespot). A source registering
  "paused" with the router never becomes a media update, so the UI believed playback was
  still running; the state is taken from the player's own view of mpv instead.
- **A track picked on the device lands on PLAYING**, not in the immersive full-screen view.
  Immersive entry was built for a start that came from somewhere else — the Sonos app, a
  BeoRemote, Home Assistant — but every start was treated that way, so choosing a track in
  the JELLYFIN menu dropped straight out of the menu you were standing in.
- **The router's cached playback state could lie.** It said "paused" while mpv was 231 s into
  a track and playing, and the canvas panel gates the music video on exactly that state — so
  the video stayed off, including after a UI restart, which replays that cache. The state is
  taken off the player's own observation now, and the panel retries when it is corrected.

**Radio**

- **The Danish DR channels played the wrong region:** the list said Østjylland while P4
  København came out of the speakers.
- **The DR channels play from a working origin.** The Radio Browser database's "(AAC)"
  entries point at a DR origin that answers 404, which is what made them unplayable, and
  its other DR entries are the MP3 ones. The channels now stream DR's own AAC 325k HLS
  from `drliveradio2` instead, through `masterab.m3u8` so ffmpeg picks the variant it can
  actually fetch; each URL was played on the device before being added. DR Nyheder has no
  slug on that origin and stays MP3. The codec and bitrate travel with the URL, so the
  subtitle no longer claims MP3 128k while AAC is playing.
- **What is playing is read from the stream's own ICY metadata**, the poll wakes on a station
  change instead of waiting out its interval, and it is never started inside a play. The song
  title is kept out of the immersive view, and the track field is let through to the views
  that want it.
- **Station names that did not fit** the arc were shortened, and the Danish stations with no
  usable artwork got their own tiles instead of a favicon.
- **Favourites come first**, and the whole radio UI was translated into Danish.
- **The curated country menus ask for the stations they want.** Building the Danish and
  Swedish lists by fetching every station in the country and discarding nearly all of it
  cost 444 042 bytes to reach the same 12 stations that 13 237 bytes of `byuuid` returns.
  On a weak link that payload arrived truncated and the menus came up empty. The curated
  lists know their UUIDs, so those are what is asked for. A fetch that comes back with
  nothing is also no longer cached: `CACHE_TTL_CURATED` is 24 hours, so one bad moment on
  the network used to empty the menu until the next day or until the service was restarted.
- **The stream is fitted to the link it has to cross.** A watchdog cannot conjure
  bandwidth. Measured on the device against DR P3, 120 s per variant: 320k (mpv's default
  pick) produced sound 56% of the time and mpv died after 80 s, 256k managed 12% with the
  buffer never above 1.3 s, and 96k played 100% of the time holding 13–19 s. The link was
  not broken; it was narrower than the stream. So when a restart does not hold, the player
  steps down one rung of the stream's own HLS bitrate ladder, read from the master
  playlist, and keeps stepping until the stream fits or the rungs run out. Coming from the
  master playlist it steps straight to the *second* rung: left to itself the demuxer takes
  the first and highest variant, so the master is the top rung rather than one above it,
  and a step to that same bitrate would change the URL and nothing else. mpv's
  `--hls-bitrate=min` is ignored here, so the variant is played directly. Nothing is
  hardcoded about DR — a master playlist gives a ladder, anything else gives none. The
  The working rung is remembered and applied to *every* station, because bandwidth belongs
  to the link rather than to the channel: remembering it per station meant each new channel
  laddered down from the top all over again. It is written to an untracked `stream-rung`
  file in the repo root — the same trick `device_id` uses, since deploys reset the working
  tree hard and a file git does not know about survives that — so a restart does not start
  the search over. A station with fewer rungs than remembered opens at its lowest, too
  cautious rather than too hopeful; an absent or unreadable file means the top rung.
- **Climbing back up happens in the background, on proof.** Every 30 s a prober fetches a
  single segment of the next higher variant and times it. It never streams that variant
  alongside the one playing: that would compete for the very bandwidth being measured, and
  the listener would hear it. The download is abandoned once it has taken as long as the
  audio it carries, so a probe on a link that cannot manage it gives up quickly rather than
  dragging on against the stream. Four unbroken good results — two minutes of the link
  delivering the higher variant at twice real time — earn the step up; one bad result puts
  the count back to zero, because the point is sustained headroom, not a lucky moment.
  Twice real time, because a stream that arrives only just fast enough can never rebuild a
  buffer after a hiccup. The step up itself costs a few seconds of rebuffering: mpv has to
  be restarted on the new URL and there is no gapless way to change variant, which is what
  the two minutes of proof are paying for. An episode counts as recovery, and earns a fresh
  set of retries, only if the stream actually produced sound: failing to start takes 60 s,
  which measured as wall time looked exactly like a stream that had played and then broken,
  and made the step down unreachable in the very case it was built for.
- **A silent stream counts as a dead one.** With the reconnect options set, mpv stops
  exiting when a live stream is lost — it stays alive and keeps trying. Measured on the
  device, that left the process running and the player reporting "playing" through four
  minutes in which the demuxer cache emptied and the room was silent. Watching for the
  process to exit therefore missed the very failure it was written for. The watcher now
  also watches what mpv produces: `core-idle` for 20 s, while the player still thinks it
  is playing, stops mpv and restarts the stream down the same path as a crash. Pause makes
  mpv idle too, so the playback state is checked first — silence the listener chose is not
  a fault. Silence *before* the first note is a slow start, not a stall: a stream that has
  not yet produced sound gets 60 s rather than 20. Counting from the moment mpv was spawned
  killed it at 20.3 s every time on a link measured at a median 17.5 s to first sound, so
  the radio never played at all.
- **A live stream that dies is put back on.** ffmpeg's reconnect options cover a broken
  request, not a playlist that cannot be reloaded: when the link goes away entirely the
  HLS demuxer reaches EOF and mpv exits. On a bad wifi link mpv was measured ending after
  68 s, and nothing brought it back, so the room stayed quiet until someone pressed play.
  The process watcher now restarts it on exactly the argv it had, after 2, 5, 10, 20 and
  30 s; a stream that survived 60 s counts as recovered and the count starts over. Only
  network URLs — a file that reached its end has ended. An explicit stop or a new station
  cancels the watcher first, so it only ever sees mpv ending by itself.
- **A broken stream is reconnected instead of abandoned.** Every one of ffmpeg's reconnect
  options is off by default, and `reconnect_streamed` is the one that decides whether a
  non-seekable stream — which is what live radio is — may be picked up again at all. A
  dropped connection therefore ended playback rather than being retried. All four are now
  set for network URLs; local files get none of it. Buffer size is deliberately left
  alone: measured on the device against DR's HLS, mpv already holds about 20 s by default,
  and raising `--cache-secs`/`--demuxer-readahead-secs` added no buffer while costing some
  5 s before the first sound. This does not fix a bad wifi link.
- **A restart no longer leaves the room playing to an empty screen.** The player is a
  separate service, so restarting the radio source alone — a crash, a deploy of that one
  unit — left mpv streaming while the source came back up, loaded its last station and
  registered "available": audio in the room, nothing on PLAYING. It now asks the player
  what it is doing first and re-adopts the stream when the URL is one of its own, so a
  stream Jellyfin or Spotify started is never claimed.

**Arc lists and the menu**

- **Leaving a view and coming back lands on the level you left**, not back at the root.
- **The two arc list implementations disagree about what GO means**, which is now written
  down in [docs/arc-lists.md](docs/arc-lists.md) rather than rediscovered each time.

**Sources and audio**

- **The first track of a session was dropped.** A source that paints the view before the
  stream starts — Jellyfin, Plex, TIDAL and Apple Music all do — had that first post thrown
  away by the router as `inactive_source`, because the source was not registered as playing
  yet. Polling only re-posts on a track change, so the view showed "—" for the whole first
  track while audio played. The post is held and replayed when activation lands, which fixes
  every source at once. Such drops were also logged as a plain `HTTP 200`, so the source's
  own log looked healthy.
- **A Bluetooth speaker could pair but never get a sink.** WirePlumber 0.5 only starts its
  BlueZ monitor for a user with an active seat session, and the device's audio stack runs
  under a lingering `systemd --user` with nobody logged in at a seat — so `bluetoothd`
  listed no audio UUIDs at all. Seat monitoring is turned off in a WirePlumber drop-in that
  the installer lays down and `post-update.sh` keeps in sync, and the SD-card hardening no
  longer disables the monitor when a Bluetooth speaker is the configured output. The
  installer also brings the PipeWire Bluetooth plugin and `pactl`.

### How this fork is organised

| Branch | Contents |
| --- | --- |
| `main` | Untouched mirror of upstream. Fast-forward only, never any of my commits. |
| One branch per feature | `weather-source`, `calendar-source`, `dr-news`, `todo-list`, `contacts`, `dashboard`, `bluetooth-speakers`, `language-picker`, `radio`, `playing-progress`, `jellyfin-header-auth`, `jellyfin-album`, `first-track-media-drop` — each sits directly on `main`, so it can be read, rebased or dropped on its own. |
| `device` | `main` with every feature branch merged in. Rebuilt from scratch on each upstream release, never committed to by hand. **This is the branch to run.** |

To try it, install from the `device` branch instead of upstream's `main`:

```bash
git clone -b device https://github.com/foxtrut/beosound5c-homehub.git ~/beosound5c
cd ~/beosound5c
sudo ./install/install.sh
```

## Quick Start

Runs on a [Raspberry Pi 5 4GB](https://www.raspberrypi.com/products/raspberry-pi-5/). See [beosound5c.com](https://beosound5c.com) for full installation instructions.

### Fresh Install

New to the Raspberry Pi? The [step-by-step guide](https://beosound5c.com/#install) covers every screen and the common problems.

1. In [Raspberry Pi Imager](https://www.raspberrypi.com/software/), choose **Raspberry Pi OS (other) → Raspberry Pi OS (Legacy, 64-bit) Lite**. That is Bookworm; the version without "Legacy" is newer and not what the installer is written for. Set a hostname, username and password, and enable SSH.
2. SSH into the Pi (`ssh <user>@<hostname>.local`), then run these there, not on your own computer:

```bash
sudo apt update && sudo apt install -y git
git clone https://github.com/mkirsten/beosound5c.git ~/beosound5c
cd ~/beosound5c
sudo ./install/install.sh
```

The installer handles everything: packages, display config, service installation. No questions asked — it only prompts for a reboot when complete.

3. After rebooting, the device shows a QR code. Scan it with your phone (or open `http://<device-ip>/config` in any browser) to finish setup: device name, player, audio output, Home Assistant, and sources.

### Updating

```bash
git pull && sudo ./install/install.sh update
```

Updates service files, sudoers, and Python packages. No reboot needed unless system packages changed.

## Configuration

After install, open `http://<device-ip>/config` in a browser. The configuration UI lets you set the device name, player, volume adapter, Home Assistant connection, transport, and all sources. Changes are saved and services restart automatically.

Configuration lives in two files on the device:

- **`/etc/beosound5c/config.json`** — all settings (device name, player IP, menu, scenes, volume, transport)
- **`/etc/beosound5c/secrets.env`** — credentials only (HA token, MQTT password)

For the full list of fields and options, see the **[config schema](docs/config.schema.json)**.

To edit scenes (names, icons, HA scripts), edit `/etc/beosound5c/config.json` directly — the `"scenes"` array.

## Security model

A BeoSound 5c expects to live on a home network you trust, like the speakers it
talks to. Worth knowing before you install one:

- **The local HTTP API has no authentication.** Anything on your LAN can read
  device status and drive playback (`/router/*`, `/player/*`, the source
  services on ports 8766–8784). That's deliberate — it's how the kiosk, the
  phone setup page and Home Assistant all talk to it.
- **Config changes and updates reject cross-site browsers.** `POST /config` and
  `POST /update/run` accept requests from the device's own setup page, Home
  Assistant or `curl`, but refuse any web page served from somewhere else — so
  a site you happen to visit can't reconfigure your device or trigger an
  update behind your back.
- **Secrets stay out of the API.** `/etc/beosound5c/secrets.env` is `0600` and
  owned by the service user; the setup UI can write credentials but never reads
  them back.
- **Don't port-forward it.** None of these ports belong on the public internet.
  For access from outside, use a VPN.

## Telemetry

Honestly, I just find it delightful to see where BeoSound 5cs are showing up in the world. There are already installations in the US, across Europe, here in Stockholm, in Asia, and in Australia — and every time a new one appears on the map it makes my day.

To make that possible, each BS5c sends a small anonymous ping to `beosound5c.com` on startup. There's a toggle for it in the web config UI — turning it off is completely fine and changes nothing else. **Nothing is sent before you've seen that toggle**: the first ping waits until you save the setup screen, so a device you install and never configure never phones home. Your public IP is used to infer a country (via Cloudflare — never stored beyond the country name). Nothing that identifies you or your hardware is sent: no hostname, no device name, no MAC address, no account names, no credentials, and nothing about what you listen to. Feel free to read exactly what gets posted in [`services/lib/beacon.py`](services/lib/beacon.py).

| Field | Value |
|---|---|
| `device_id` | A random ID the device makes up for itself on first ping and keeps in a `device_id` file. It isn't derived from your MAC address or any other hardware identifier, so it says nothing about your machine — it exists only so two pings can be recognised as the same dot on the map. Re-image the SD card and you simply get a new one |
| `version` | Software version string |
| `sources` | Names of enabled sources (e.g. `spotify`, `cd`) — no credentials or config values |
| `player_type` | Player backend: `sonos`, `bluesound`, `heos`, `local`, or (experimental) `wiim`, `mozart`, `ase` |
| `volume_type` | Volume adapter type: `sonos`, `beolab5`, `powerlink`, etc. |

If you'd rather opt out, just create a `NO_TELEMETRY` file in the repo root:

```bash
touch ~/beosound5c/NO_TELEMETRY
```

## Documentation

- [Audio, players & sources](docs/audio-setup.md) — player types, source compatibility, Spotify setup, volume adapters
- [Home Assistant integration](docs/home-assistant.md) — MQTT, webhooks, automation examples
- [Google Calendar source](docs/google-calendar.md) — read-only agenda from a calendar's iCal URL
- [Remotes & IR](docs/remotes.md) — BeoRemote One pairing, IR source buttons, Beo6
- [Screen mirroring](docs/cast.md) — show the interface on a TV over Google Cast
- [Arc lists](docs/arc-lists.md) — the two wheel-list implementations, why GO means different things in them, and what survives a view change
- [Development & contributing](docs/CONTRIBUTING.md) — local dev setup, repo layout, deploy script

## Acknowledgments

`services/masterlink.py` is substantially a derivative work of [libpc2](https://github.com/toresbe/libpc2) by Tore Sinding Bekkedal (GPL-3.0). Arc geometry in `web/js/arcs.js` is derived from [Beolyd5](https://github.com/larsbaunwall/Beolyd5) by Lars Baunwall (Apache 2.0). See [THIRDPARTY.md](THIRDPARTY.md) for the full list.

This project is not affiliated with Bang & Olufsen. "Bang & Olufsen", "BeoSound", "BeoRemote", and "MasterLink" are trademarks of Bang & Olufsen A/S.
