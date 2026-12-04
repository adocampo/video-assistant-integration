# Changelog

All notable changes to the Video Assistant Home Assistant integration are
documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html):

- **MAJOR** — breaking changes (configuration flow, entity behavior or
  anything an existing setup depends on).
- **MINOR** — new user-facing features or LLM tools, backward compatible.
- **PATCH** — bug fixes and small corrections only.

Every release bumps `manifest.json`, gets an entry here, and is tagged on
GitHub (`vX.Y.Z`) — the tag is what the HA Marketplace downloads.

## [0.6.0] - 2026-12-04

### Added
- The touch lists now go through the **techo5-vass** add-on when the screen
  has it: `video_assistant__pick`, `video_assistant__channels` and
  `video_assistant__continue_watching` (without a title) call
  `esphome.<slug>_addon_command` with `addon: techo5-vass`, the add-on draws
  the list on its own page, and a tap plays through the ordinary
  `/api/play` path. Screens without the add-on keep the firmware's native
  picker (`show_pick`) exactly as before; when the add-on is there but
  says no (not configured yet, say), its reason reaches the assistant
  instead of vanishing into a fallback.

## [0.5.5] - 2026-12-01

### Added
- `video_assistant__channels` tool: browse live TV channels **on the screen
  itself**. Two faces: a wall of channel logos for "put the channels on",
  and an EPG view for "what are they showing?" / "what's on the movie
  channels now?" (each channel with its current program and hours). An
  optional word filters by category or name ("the sports ones"); generic
  words ("TV", "the channels") never filter anything. Tapping a channel
  plays it.

### Changed
- "Continue watching" with **no title** now shows the whole continue-watching
  list on the screen so the user picks one, instead of silently resuming the
  most recent entry.
- The TV tool routes channel *browsing* to the channels tool; naming a
  channel ("put La 1") still plays it directly.
- README: full voice-command reference.

*Note: 0.5.1–0.5.4 were intermediate development builds folded into this
entry.*

## [0.5.0] - 2026-11-30

### Added
- `video_assistant__tv` tool: live TV channels (IPTV via Dispatcharr).
  "Put La 1", "put Antena 3 in the living room" — channel names are matched
  loosely ("la 1" finds "La 1"). "Put the TV on" with no channel plays the
  first one. An unknown channel name returns the list of real channels so
  the assistant can offer them.
- Live TV never goes through the media search or the touch picker: the TV
  tool is the only path for channels.

## [0.4.1] - 2026-11-30

### Added
- Screen resolution by room: when a voice command doesn't name a screen,
  the tools pick the screen of the room the command was spoken in.

## [0.4.0] - 2026-11-29

### Added
- `video_assistant__pick` touch picker: when a search has several plausible
  candidates ("search Dune on the panel"), the candidate list opens on the
  screen and the user taps one — the device plays it by itself, HA is not
  involved in the choice. One clear match still plays directly; the picker
  never shows for a single result.
- Picker failures are spoken out loud (screen without the feature, picker
  disabled, VA unreachable) and the assistant falls back to playing the
  best candidate itself.

## [0.3.3] - 2026-11-28

### Added
- The entity now shows what is playing: item type, series/episode and
  poster artwork.

## [0.3.2] - 2026-11-28

### Fixed
- Players deleted on the VA server are pruned from Home Assistant — no more
  ghost entities left in Settings.

## [0.3.1] - 2026-11-28

### Fixed
- "Continue watching series X" now matches the continue-watching row by
  **series name**, not only by episode title.

### Added
- Brand icon: the Video Assistant logo in the HA UI.

## [0.3.0] - 2026-11-28

### Added
- `video_assistant__continue_watching` tool: resumes an entry from VA's
  "continue watching" list at its saved position ("continue watching
  Dune"); with no title it continues the most recent entry.

## [0.2.0] - 2026-11-28

### Added
- `video_assistant__seek` and `video_assistant__stop` tools: full voice
  playback control (HA has no native intents for these on video players).

## [0.1.0] - 2026-11-28

### Added
- Initial release: one `media_player` entity per Video Assistant player,
  auto-discovered from the VA server (new devices appear without a
  restart).
- Native `HassMediaSearchAndPlay` intent wired to VA search: "play the
  movie X on the panel".
- Standard playback (play/pause/volume) through the VA API.
