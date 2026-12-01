# Home Assistant custom component (`custom_components/video_assistant/`)

The MA-style dream as an entity: you say **"play the movie 12 monkeys on the
panel"** through Assist and the video lands on the screen without opening
VA's web UI. What Music Assistant is to music.

## How it fits (the HA 2026.x piece)

Since 2026.x HA ships the native intent **`HassMediaSearchAndPlay`** ("search
and play media", also exposed to LLM agents):

```
"play the movie X on the panel"
  └─ LLM agent → intent HassMediaSearchAndPlay {search_query: X, name: Panel}
       └─ finds media_players with SEARCH_MEDIA|PLAY_MEDIA whose name matches
            └─ entity.async_search_media() ──► VA GET /api/search?q=X
                 └─ first result → entity.play_media(media_content_id)
                      └─ VA POST /api/play ─► resolves direct vs proxy
                           └─ VA calls esphome.panel_play_video over websocket
```

The entity knows of VA everything `player_json`/`/api/play/now` report:
state (playing/paused/buffering/idle), title, estimated position, volume, and
what each device supports (pause, seek, volume) → the HA features come from there.

## The `media_content_id`

Its own compact format, parseable without network:

| Format | VA target |
|---|---|
| `va:plex:{lib_id}:{rating_key}` | `{kind: plex, lib_id, rating_key}` |
| `va:file:{src_id}:{path}` | `{kind: file, src_id, path}` |
| `va:darr:{src_id}:{channel_id}` | `{kind: darr, src_id, channel_id}` |
| `va:darrvod:{src_id}:{ctype}:{uuid}` | `{kind: darrvod, ...}` |

A trailing `#fragment` (URL-encoded) carries the Plex poster path: that way
`async_get_browse_image` serves it through VA's image proxy without
re-querying anything, and `play_media` ignores it. `play_media` also accepts
a raw JSON target if an automation prefers to speak in the clear.

## Players: HA is the source of truth, VA reflects

Devices are registered **in HA** (TECHO5 as ESPHome, TVs, satellites with a
screen…). VA discovers them (`va/hadiscover.py`) and the component creates one
entity per VA player — no forms, no lists. The "Web" player (the SPA) is
excluded: it isn't a device of the house. New VA players appear as entities
without a restart (coordinator listener).

**Anti-loop**: `hadiscover` ignores `media_player`s whose entity-registry
`platform` is `video_assistant` — otherwise VA's entity would rediscover
itself as a new player (entity→player→entity loop).

## Getting it running (a real deployment)

1. **VA deployed** (docker compose from its repo, `:8098`) with
   `VA_HA_URL`/`VA_HA_TOKEN` pointing at HA — that's the road VA uses to
   launch on devices.
2. **API token**: VA → Settings → API tokens → create (`vat_...`). Used as
   the `Bearer` on every `/api/*`.
3. **Install the integration**: custom repository in HACS/Marketplace with
   this repo's URL, or copy `custom_components/video_assistant/` into HA's
   config by hand. Restart HA.
4. **Settings → Devices & services → Add integration → Video Assistant**:
   the VA server URL + token.
5. **Names for voice** — important:
   - The entity is named after the device ("Panel", "Kitchen"…). For "on the
     panel" to work, the component's entity must be THE one answering that
     name: rename the **device** (quirk: the entity's `friendly_name` comes
     from the device) and un-expose the raw ESPHome media_players (speakers,
     DLNA) from Assist via websocket `config/entity_registry/update` +
     `options_domain:"conversation"` `{"should_expose": false}`.
   - If two entities match the name, the intent fails as ambiguous.
6. **Test by voice without speaking**: `conversation/process` with
   `text: "play the movie 12 monkeys on the panel"` and the subentry's
   `agent_id`.

## Real E2E verified (2026-11-28, HA 2026.11)

REST flow → 4 entities (`Pantalla Panel`, `Pantalla Kitchen`, …);
`search_media` "12 monkeys" → movie+tv_show with `va:plex:…`; `play_media` →
the Panel playing with title/duration/position/volume; and the whole voice
chain: `conversation/process` → *"Putting 12 monkeys on the panel"* → the
Show playing.

## Recommended naming (for users, including you)

A device with a screen is two things at once: speaker (MA) and screen (VA).
The native intent resolves "on the X" **by name**, and if two valid entities
share a name it fails as ambiguous — for LLM agents too (the LLM picks the
skill by context, but the device travels as a name and the matcher resolves
it). Canonical recommendation: name by **role**, not by gadget:

- VA entities → "Screen Kitchen", "Screen Bedroom"…
- MA entities → "Speaker Kitchen", "Speaker Bedroom"…

That way "play the movie X on the kitchen screen" resolves deterministically,
without depending on the LLM guessing. The entity name comes from the player
name in VA (rename there **before** adding; afterwards, rename the HA entity
too). The raw ESPHome media_players (speakers) are best un-exposed from
Assist so they don't add candidates.

## Voice control: the `llm.py` tools

HA 2026.x gives LLM agents the `media_player` intents as tools: pause,
resume, volume, mute, next/previous and the search/play pair. **There is no
native seek intent**, and stop doesn't reach the agent either — "advance 30
minutes" died in a "I have no way to advance". The integration adds the two
missing ones (`llm.py`, the same pattern Music Assistant uses):

- **`video_assistant__seek`** — `advance_seconds` (signed: +forward,
  −backward) or `position_seconds` (absolute). Resolves the screen by name
  (tokenized, tolerant of "the screen of the…"), and with no name given the
  only one with live video wins; jumps against the entity's
  `media_position` and delegates to `media_player.media_seek` (the component
  translates it to the proxy's `start=`).
- **`video_assistant__stop`** — actually stop; the native ones only pause.
- **`video_assistant__continue_watching`** — "continue watching Dune",
  "pick up where I left off": searches «Seguir viendo» (`/api/watch/resume`,
  fuzzy by title; with no title the most recent wins) and launches via
  `/api/play` with `start=` of the saved position. Careful: don't confuse
  with resuming a paused video (that's the native intent). For series the row
  stores the **episode** title in `title` and the series in `show` — both are
  scored, and the `kind` parameter ("the series X" → episode) breaks ties on
  homonyms (movie vs series with the same name). The not-found error lists the
  rows naming the series, which is how people search for them: if the exact
  phrase misses, seeing the series names lets the LLM retry on its own.
- **`video_assistant__pick`** — "search X on the panel" with several plausible
  candidates: sends the search to the Show's screen (ESPHome action
  `show_pick` of the techo5 firmware's `vapick` feature), the user **taps** a
  row and the device returns it to VA via `/api/play` — HA doesn't take part
  again. The service appears in VA's player JSON as `pick_service`
  (`supports_pick=True`); without it (Spot, DLNA, old firmware) the tool
  fails with "search and play the best candidate yourself" and the LLM falls
  back to asking. The ESPHome action declares a response (`{"results": "N"}`)
  → it must be called with `return_response=True`.

Both are only published when VA entities are exposed to the assistant.

After any transport command (pause/resume/stop) the component waits up to 4 s
for the device's sensor to settle: if the agent reads the state while it's
still in transit, it lies in its narration ("paused now" over a live video)
and the mess compounds over the following calls.

## Verified quirks (HA 2026.11)

- **`search_media` is a `return_response` service**: over websocket you must
  send `"return_response": true` in the `call_service` (otherwise "The action
  requires responses and must be called with return_response=True") and it
  answers in `result.response[entity_id].result`; don't try it over REST (it
  doesn't return the service response).
- **Renaming for voice goes through the DEVICE**: the entities carry no name
  of their own — `friendly_name` composes `device + entity` — so renaming the
  entity yields "Panel Screen Panel". The correct way:
  `config/device_registry/update` with **`name_by_user`** (the `name` field is
  rejected: "not a valid option at 'name'") and clear the entity name with
  `config/entity_registry/update` + `"name": null`.
- **`homeassistant.expose_entity` does not exist as a callable service**
  (2026.11): un-expose from Assist via `config/entity_registry/update` +
  `options_domain:"conversation"` + `{"should_expose": false}`.
- **No `turn_off`**: the entity doesn't declare it — stop with
  `media_player.media_stop`.
- **Seek is `media_player.media_seek` with field `seek_position`** (seconds).
  `media_player.seek` / `seek_time` don't exist in 2026.x and the validation
  error is only seen by the agent, which narrates it its own way.
- **The `ATTR_MEDIA_*` constants live in
  `homeassistant.components.media_player`**, not in `homeassistant.const`:
  importing them wrong blows up the import of the `llm.py` platform and the
  failure is silent (the agent simply "doesn't know how" to do the thing; the
  failed import doesn't show in the normal log — to debug,
  `docker exec homeassistant python -c "import sys; sys.path.insert(0,'/config');
  import custom_components.X.llm"`).
- **`DataUpdateCoordinator` listeners are called with no arguments** (2026.x):
  a `def _on_update(_event)` throws `TypeError` on every refresh and floods
  the log.
- **Custom component INFO logs don't show in `docker logs`** of a HAOS-like
  container: use `warning` for quick debugging.
- **Renaming an MA player in HA propagates to VA**: `hadiscover` follows HA
  renames unless `name ≠ ha_name` in the player's config. Renaming MA to
  "Speaker X" dragged the VA players' names along and DLNA freed the old name
  slot, appearing as a new player. Fix: pin the name in VA (leaves `ha_name`
  misaligned → untouchable) and dismiss the duplicate.
- **Plex's search is literal**: "Twelve monkeys" doesn't find "12 monkeys" —
  the intent plays the first result, so if Plex has no matches the intent
  answers "no results" and the agent narrates that. Possible improvement (VA):
  synonyms/aliases or fuzzy search in `/api/search`.
- **The REST POST of a config flow** validates against the step's probatio
  schema: extra keys are rejected with "not a valid option at 'X'" (and
  `step_id` does NOT slip through if the schema is strict).
- **Result ranking** is the component's (not Plex's): exact > starts-with >
  contains > loose words. With `media_class` (the LLM says "movie"), if there
  are results of that class the rest are discarded.
- **States**: VA reports `playing/paused/buffering/loading/asking/idle/""`;
  loading/asking render as `buffering` and `""` as `off`.

## What's missing (travels to the roadmap)

- A proper `media_source` ("Video Assistant" browsable in the Media browser
  with posters, navigable by libraries) — the image base is already done.
- OAuth2 with HA (today: PAT).
- Per-entity settings (default audio/subs when playing by voice).
