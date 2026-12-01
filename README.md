# Video Assistant — Home Assistant integration

> The Home Assistant integration for [Video Assistant](https://github.com/adocampo/video-assistant):
> one `media_player` entity per VA player, native voice control for **movies,
> series and live TV**, full playback control (play/pause/seek/volume/stop/
> "continue watching X") and a **touch picker** for ambiguous searches — all
> without opening the VA web UI.

**This integration is a client — it does nothing on its own.** It requires a
running [Video Assistant server](https://github.com/adocampo/video-assistant):
the server is what knows your libraries, resolves streams and talks to the
devices. No VA server, nothing here works.

Just like Music Assistant does for music: VA decides what plays and how
(direct play or transcode, audio language, subtitles), HA only relays the
command to the device.

## Contents

- [How it fits](#how-it-fits)
- [What you can say](#what-you-can-say)
- [Choosing with a finger (touch picker)](#choosing-with-a-finger-touch-picker)
- [End-to-end setup](#end-to-end-setup)
- [Installation](#installation)
- [Configuration](#configuration)
- [Naming for the voice](#naming-for-the-voice)
- [Requirements & tested hardware](#requirements--tested-hardware)
- [Documentation](#documentation)
- [Changelog](CHANGELOG.md)

## How it fits

```
"play the movie Dune on the panel"
  └─ Assist (your LLM agent) → intent HassMediaSearchAndPlay {search_query: Dune, name: Panel}
       └─ entity.async_search_media() ──► VA GET /api/search?q=Dune
            └─ first result → entity.play_media(media_content_id)
                 └─ VA POST /api/play ─► resolves direct vs proxy per player profile
                      └─ VA calls esphome.panel_play_video over the HA websocket
```

One entity per VA player (auto-discovered: HA polls, VA mirrors — new VA
devices show up as entities without a restart). The entity knows everything
VA reports about its device: state, title, artwork, position, volume and
capabilities (pause, seek, volume) → the HA supported features derive from
that.

Beyond the native intents, the integration ships **LLM tools** for what HA
has no native intent for: seek, stop, continue-watching, live TV and the
touch picker (see below).

## What you can say

Any phrasing your assistant's language supports — these are the shapes that
map to each capability. `{screen}` is the entity name ("the panel", "the
study screen"); leaving it out, the tools pick the screen you are talking to
(the room the wake word came from) or ask if it is ambiguous.

### Play something

| You say | What happens |
|---|---|
| "play the movie **Dune** on {screen}" | searches, plays the best match |
| "put the series **The Ark** on {screen}" | a series target resolves to the **next unwatched episode** (or the first if all are watched) |
| "put **La 1**" / "put Antena 3 on {screen}" | **live TV channel** (IPTV via Dispatcharr), matched loosely by name |
| "turn on the TV in {screen}" | live TV, first channel |
| "play **Dune** with Spanish audio and subtitles" | audio-language and burned-in subs handled server-side |

### Search and choose with a finger

| You say | What happens |
|---|---|
| "search **Dune** on {screen}" | if several candidates are plausible, the **list opens on the screen** — you tap one and the device plays it by itself |
| "put a monster movie on {screen}" | same: ambiguous → picker on screen |

### Continue watching

| You say | What happens |
|---|---|
| "continue watching **Dune**" | resumes from your saved position in the «continue watching» list |
| "continue the series **The Ark**" | series matched by **show name**, not episode title |
| "continue with what I left off" | the whole list opens **on the screen** to tap one (touch displays); elsewhere it resumes the most recent entry |

### Browse live TV

| You say | What happens |
|---|---|
| "put the channels on {screen}" | a wall of channel logos **on the screen** — tap one to play it |
| "what are they showing?" / "what's on the movie channels now?" | each channel with its **current program and hours** (EPG) |
| "the sports ones" | filters the list by category or name |

### Control playback

| You say | What happens |
|---|---|
| "skip forward 30 minutes" / "rewind 5 minutes" | relative seek |
| "jump to minute 10" | absolute seek |
| "pause" / "resume" / "unpause" | native intents |
| "stop the movie" | real stop (native assistants only pause) |
| "volume up" / "set volume to 40%" / "mute" | native intents |

Notes:

- **Live TV is its own tool** — channels never go through the picker or the
  movie search. If a name matches no channel, the assistant gets the list of
  real channels and offers them.
- Seek/stop/continue/TV/picker are **LLM tools**: they need an Assist setup
  with an LLM conversation agent (the plain intent-only "default agent"
  won't reach them). Pause, resume and volume work with anything.

## Choosing with a finger (touch picker)

"Search Dune on the panel" is ambiguous: Dune (2021), Dune: Part Two, Dune:
Prophecy… Instead of the LLM picking one at random, the integration exposes a
`video_assistant__pick` tool that sends the candidate list **to the screen
itself**: the user taps a row and the device plays it on its own — HA is not
involved in the choice.

- One clear match → plays directly, as always. The picker never shows for a
  single result.
- Several plausible candidates → list on screen (poster + title + year or
  `SxxExx`); tap to play, × to close, auto-closes after ~75 s with no touch.
- You don't name a screen → the tool resolves it from the room the voice
  command came from.
- Screen without the feature (or with it disabled, or VA unreachable) → the
  tool fails and the assistant says so out loud, then falls back to playing
  the best candidate itself.

## End-to-end setup

The whole voice-video setup is four steps:

**1. Video Assistant server.** Run the [VA
server](https://github.com/adocampo/video-assistant) (Docker or Python — see
its README). In its web UI: create the admin, add your **sources** — Plex
servers, local/NFS/CIFS file libraries, and/or a **Dispatcharr** IPTV source
for live TV — and create an **API token** (Settings → API tokens).

**2. Point VA at Home Assistant** (one env var pair on the server):
`VA_HA_URL` + `VA_HA_TOKEN` (a Home Assistant long-lived access token). This
is what lets VA launch playback and read device state.

**3. Install this integration** (below) and add it with the VA URL + the API
token. VA entities appear in HA immediately.

**4. Your screens.** A [techo5](https://github.com/adocampo/techo5)-flashed
Echo Show / ESP32 screen joins Home Assistant as an ESPHome device and
publishes video services and sensors. VA **auto-discovers** those devices
from HA every couple of minutes — no VA configuration — and each becomes a
`media_player` entity here. Expose the VA entities to Assist and **unexpose
the raw ESPHome speakers** (Music Assistant or the VA entities should be the
only audio/video surfaces the voice sees). Then name by role (next section)
and talk to it.

```
techo5 device ──ESPHome──► Home Assistant ──(discovery)──► VA ──► player + profile
                              ▲                              │
Assist voice ──► this integration ──REST──► VA resolves stream ┘
                                   └──► VA calls esphome.<dev>_play_video ──► screen
```

## Installation

### Custom repository (recommended)

Requires [HACS](https://hacs.xyz/). One click to add this repo to HACS:

[![Add this custom repository to Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=adocampo&repository=video-assistant-integration&source_type=repository)

Then search "Video Assistant" in the HACS store and install it.

Manually: **Settings → Devices & Services → Add Integration →
⋮ → Add custom repository**, with this repo's URL, then install from the store.

### Manual (no HACS)

Copy `custom_components/video_assistant/` into HA's `config/` folder and
restart HA.

### Add the integration

Once installed, one click to set it up (VA URL + API token):

[![Add the Video Assistant integration to Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start?domain=video_assistant)

Or: **Settings → Devices & Services → Add Integration → Video Assistant**.

## Configuration

When adding the integration, two fields:

| Field | What to put |
|---|---|
| URL | The VA server URL, e.g. `http://va.local:8098` |
| Token | A VA API token (`vat_...`): VA → Settings → API tokens |

## Naming for the voice

A device with a screen is two things at once: speaker (Music Assistant) and
screen (Video Assistant). The intent resolves "on the X" **by name**, and two
valid entities with the same name make the intent fail as ambiguous.
Canonical recommendation: name by **role**:

- VA entities → "Screen Study", "Screen Dining Room"…
- MA entities → "Speaker Study", "Speaker Bedroom"…

## Requirements & tested hardware

- **Home Assistant 2026.11+** (the LLM-tools platform and `media_seek` this
  integration builds on are 2026.x features).
- A **Video Assistant server** (required — see above).
- An **LLM conversation agent** in Assist for the extra tools (seek, stop,
  continue-watching, live TV, picker). Any local or cloud agent works.
- Tested end to end with [techo5](https://github.com/adocampo/techo5)
  firmware on **techo5 Panel** and **techo5 Show 5** (Echo Show 5 2nd gen).
  The touch picker requires the techo5 `video-search-pick` feature; other VA
  players still get the regular search-and-play flow. Other screen types —
  or displays compatible with Home Assistant — may be tested and supported
  in the future.

## Documentation

- [Changelog](CHANGELOG.md) — every version, with the semver policy this
  project follows.
- The [VA server README](https://github.com/adocampo/video-assistant#sources)
  covers sources (Plex / files / Dispatcharr), player profiles and
  transcoding.
- [`docs/architecture.md`](docs/architecture.md) — the `va:*` `media_id`, the
  anti-loop discovery, verified HA 2026.x quirks and full setup notes
  (currently in Spanish).

## License

MIT
