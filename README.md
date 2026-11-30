# Video Assistant — Home Assistant integration

> The Home Assistant integration for [Video Assistant](https://github.com/adocampo/video-assistant):
> one `media_player` entity per VA player, the native voice intent
> **`HassMediaSearchAndPlay`** — "play the movie 12 Monkeys on the panel" —
> full playback control (play/pause/seek/volume/stop/"continue watching X"),
> **live TV** ("put channel 1 on"), and a **touch picker** for ambiguous
> searches, all without opening the VA web UI.

**This integration is a client — it does nothing on its own.** It requires a
running [Video Assistant server](https://github.com/adocampo/video-assistant):
the server is what knows your libraries, resolves streams and talks to the
devices. No VA server, nothing here works.

Just like Music Assistant does for music: VA decides what plays and how
(direct play or transcode, audio language, subtitles), HA only relays the
command to the device.

## How it fits

```
"play the movie X on the panel"
  └─ Assist (Mephisto) → intent HassMediaSearchAndPlay {search_query: X, name: Panel}
       └─ entity.async_search_media() ──► VA GET /api/search?q=X
            └─ first result → entity.play_media(media_content_id)
                 └─ VA POST /api/play ─► resolves direct vs proxy
                      └─ VA calls esphome.panel_play_video over websocket
```

One entity per VA player (auto-discovered: HA polls, VA mirrors — new VA
devices show up as entities without a restart). The entity knows everything
VA reports about its device: state, title, position, volume and capabilities
(pause, seek, volume) → the HA supported features derive from that.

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

## Live TV

"Put channel 1 on" / "put Antena 3 on in the living room" goes through a
`video_assistant__tv` tool: the channel name is matched loosely against the
live TV channels configured on the VA server ("channel 1" finds "La 1") and
played directly. "Put the TV on" with no channel plays the first one; if the
name matches nothing, the assistant lists the channels it does have and
offers them. Live TV never goes through the media search or the picker —
those are for movies and series.

## Tested hardware

Tested end to end with [techo5](https://github.com/adocampo/techo5) firmware
on **techo5 Panel** and **techo5 Show 5** (Echo Show 5 2nd gen). The picker
requires the techo5 `video-search-pick` feature; other VA players still get
the regular search-and-play flow. Other screen types — or displays compatible
with Home Assistant — may be tested and supported in the future.

## Installation

### Custom repository (recommended)

In HA 2026.x: **Settings → Devices & Services → Add Integration →
⋮ → Add custom repository**, with this repo's URL. Then search
"Video Assistant" in the store and install.

### Manual

Copy `custom_components/video_assistant/` into HA's `config/` folder and
restart HA.

## Configuration

**Settings → Devices & Services → Add Integration → Video Assistant**:

| Field | What to put |
|---|---|
| URL | The VA server URL, e.g. `http://192.168.1.100:8099` |
| Token | A VA API token (`vat_...`): VA → Settings → API tokens |

## Names for the voice

A device with a screen is two things at once: speaker (Music Assistant) and
screen (Video Assistant). The intent resolves "on the X" **by name**, and two
valid entities with the same name make the intent fail as ambiguous.
Canonical recommendation: name by **role**:

- VA entities → "Screen Study", "Screen Dining Room"…
- MA entities → "Speaker Study", "Speaker Bedroom"…

And unexpose the raw ESPHome `media_player`s (the speakers) from Assist:
that is what this integration is for.

## Documentation

- [`docs/architecture.md`](docs/architecture.md) — the `va:*` `media_id`, the
  anti-loop discovery, verified HA 2026.x quirks and full setup notes
  (currently in Spanish).

## License

MIT
