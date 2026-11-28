"""Una entidad media_player por reproductor de VA.

La magia para Assist está en SEARCH_MEDIA: la intent nativa
HassMediaSearchAndPlay («pon X en el panel») busca en async_search_media
(nuestro puente a /api/search de VA) y reproduce el primer resultado con
play_media. El media_id es un cómpacto propio (`va:plex:lib:key`) que
play_media traduce al target que espera VA; el `#fragmento` guarda el path
del póster para poder servirlo sin re-consultar nada.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import unicodedata
from urllib.parse import quote, unquote

from homeassistant.components.media_player import (
    BrowseMedia,
    MediaClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import VAError
from .const import DOMAIN, MAX_SEARCH_RESULTS
from .coordinator import VACoordinator
from . import VAConfigEntry

_LOGGER = logging.getLogger(__name__)

# el estado que reporta VA (sensores del aparato) → el de HA
_STATE_MAP = {
    "playing": MediaPlayerState.PLAYING,
    "paused": MediaPlayerState.PAUSED,
    "buffering": MediaPlayerState.BUFFERING,
    "loading": MediaPlayerState.BUFFERING,
    "asking": MediaPlayerState.BUFFERING,
    "idle": MediaPlayerState.IDLE,
    "off": MediaPlayerState.OFF,
    "error": MediaPlayerState.IDLE,
}

_KIND_CLASS = {
    "movie": MediaClass.MOVIE,
    "episode": MediaClass.EPISODE,
    "season": MediaClass.SEASON,
    "series": MediaClass.TV_SHOW,
    "show": MediaClass.TV_SHOW,
}
_KIND_TYPE = {
    "movie": MediaType.MOVIE,
    "episode": MediaType.EPISODE,
    "season": MediaType.SEASON,
    "series": MediaType.TVSHOW,
    "show": MediaType.TVSHOW,
}


# --- media_id: cómpacto estable entre búsqueda y reproducción ---

def build_media_id(target: dict, thumb: str = "") -> str:
    kind = target.get("kind")
    if kind == "plex":
        base = f"va:plex:{target['lib_id']}:{target['rating_key']}"
    elif kind == "file":
        base = f"va:file:{target['src_id']}:{target['path']}"
    elif kind == "darr":
        base = f"va:darr:{target['src_id']}:{target['channel_id']}"
    elif kind == "darrvod":
        base = f"va:darrvod:{target['src_id']}:{target['ctype']}:{target['uuid']}"
    else:
        raise ValueError(f"target desconocido: {kind}")
    return f"{base}#{quote(thumb, safe='')}" if thumb else base


def parse_media_id(media_id: str) -> dict:
    """media_id → target para VA /api/play. Acepta también un target JSON
    crudo, por si un autómata prefiere hablar en claro."""
    media_id = (media_id or "").strip()
    if media_id.startswith("{"):
        try:
            target = json.loads(media_id)
        except ValueError as err:
            raise ValueError("JSON de target inválido") from err
        if not isinstance(target, dict) or "kind" not in target:
            raise ValueError("el JSON debe ser un target con su «kind»")
        return target
    if not media_id.startswith("va:"):
        raise ValueError(f"media_id desconocido: {media_id[:60]}")
    rest = media_id[3:].partition("#")[0]
    parts = rest.split(":", 2)
    if len(parts) < 3:
        raise ValueError(f"media_id incompleto: {media_id[:60]}")
    kind, a, b = parts
    if kind == "plex":
        return {"kind": "plex", "lib_id": int(a), "rating_key": b}
    if kind == "file":
        return {"kind": "file", "src_id": int(a), "path": b}
    if kind == "darr":
        return {"kind": "darr", "src_id": int(a), "channel_id": b}
    if kind == "darrvod":
        ctype, _, uuid = b.partition(":")
        return {"kind": "darrvod", "src_id": int(a), "ctype": ctype, "uuid": uuid}
    raise ValueError(f"kind desconocido: {kind}")


def _thumb_of(media_id: str) -> tuple[str, str]:
    """(media_id sin fragmento, path del póster o '')."""
    head, _, frag = media_id.partition("#")
    return head, (unquote(frag) if frag else "")


# --- búsqueda: ítems de VA → BrowseMedia ---

def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9 ]+", " ", s.casefold())
    return " ".join(s.split())


def _score(query: str, title: str) -> int:
    """Ránking basto pero honesto: Assist reproduce el primer resultado, así
    que «Doce Monos» tiene que ganarles a «Doce Monos y Medio»."""
    t = _norm(title)
    if not query:
        return 0
    if t == query:
        return 100
    if t.startswith(query):
        return 80
    if query in t:
        return 60
    if t and t in query:
        return 50
    if all(w in t for w in query.split()):
        return 40
    return 10


def _display_title(item: dict) -> str:
    title = item.get("title") or "(sin título)"
    if item.get("kind") == "episode":
        gp = item.get("grandparentTitle") or item.get("parentTitle") or ""
        pi, idx = item.get("parentIndex"), item.get("index")
        if pi is not None and idx is not None:
            return f"{gp} · T{int(pi):02d}E{int(idx):02d} · {title}"
        return f"{gp} · {title}" if gp else title
    if item.get("year"):
        return f"{title} ({item['year']})"
    return title


def _target_of(item: dict) -> dict | None:
    """El target jugable de un ítem de /api/search, disfrazado igual que en
    la SPA: _darr y _fs mandan antes que el disfraz plex."""
    if item.get("_darr"):
        d = item["_darr"]
        return {"kind": "darrvod", "src_id": d["src"], "ctype": d["ctype"],
                "uuid": d["uuid"]}
    if item.get("_fs"):
        f = item["_fs"]
        return {"kind": "file", "src_id": f["src"], "path": f["path"]}
    lib, key = item.get("library_id"), item.get("ratingKey")
    if lib is None or not key:
        return None
    return {"kind": "plex", "lib_id": lib, "rating_key": key}


def _browse_for(item: dict) -> BrowseMedia | None:
    target = _target_of(item)
    if target is None:
        return None
    kind = item.get("kind") or "video"
    try:
        media_id = build_media_id(target, item.get("thumb") or "")
    except ValueError:
        return None
    return BrowseMedia(
        media_class=_KIND_CLASS.get(kind, MediaClass.VIDEO),
        media_content_id=media_id,
        media_content_type=_KIND_TYPE.get(kind, MediaType.VIDEO),
        title=_display_title(item),
        can_play=True,
        can_expand=False,
    )


class VideoAssistantPlayer(CoordinatorEntity[VACoordinator], MediaPlayerEntity):
    """Un reproductor VA: pantalla TECHO5, media_player descubierto o grupo."""

    _attr_has_entity_name = True
    _attr_name = None          # la entidad se llama como el aparato: «Panel»
    _attr_media_content_types = [
        "movie", "episode", "tvshow", "video",
        "video/mp4", "video/mpeg", "video/x-matroska",
    ]

    def __init__(self, entry: VAConfigEntry, coordinator: VACoordinator,
                 player: dict) -> None:
        super().__init__(coordinator)
        self._client = coordinator.client
        self._pid = player["id"]
        self._attr_unique_id = f"{entry.entry_id}-player-{self._pid}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"player-{self._pid}")},
            name=player.get("name") or f"VA {self._pid}",
            manufacturer="Video Assistant",
            model=player.get("profile") or player.get("kind"),
        )

    # --- estado ---

    @property
    def _data(self) -> dict:
        for e in self.coordinator.data or []:
            if e.get("id") == self._pid:
                return e
        return {}

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success and bool(self._data)

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        d = self._data
        feats = (MediaPlayerEntityFeature.PLAY_MEDIA
                 | MediaPlayerEntityFeature.SEARCH_MEDIA
                 | MediaPlayerEntityFeature.STOP)
        if d.get("supports_pause"):
            # en los Show, pausa y reanudar van siempre en pareja
            feats |= MediaPlayerEntityFeature.PAUSE | MediaPlayerEntityFeature.PLAY
        if d.get("supports_seek"):
            feats |= MediaPlayerEntityFeature.SEEK
        if d.get("supports_volume"):
            feats |= MediaPlayerEntityFeature.VOLUME_SET
        return feats

    @property
    def state(self) -> MediaPlayerState:
        return _STATE_MAP.get(self._data.get("state") or "", MediaPlayerState.OFF)

    @property
    def media_title(self) -> str | None:
        return self._data.get("title") or None

    @property
    def media_content_type(self) -> str | None:
        k = self._data.get("watch_kind")
        return MediaType.MOVIE if k == "movie" else \
            MediaType.EPISODE if k == "episode" else None

    @property
    def media_series_title(self) -> str | None:
        return self._data.get("show") or None

    @property
    def media_season(self) -> int | None:
        return self._data.get("season")

    @property
    def media_episode(self) -> int | None:
        return self._data.get("ep")

    async def async_get_media_image(self) -> tuple[bytes, str] | None:
        """Carátula de lo que suena, vía el proxy de imágenes de VA (el
        token Plex nunca sale del servidor)."""
        d = self._data
        thumb, lib = d.get("thumb"), d.get("lib_id")
        if not thumb or not lib:
            return None
        try:
            return await self._client.image(int(lib), thumb)
        except (VAError, ValueError):
            return None

    @property
    def media_position(self) -> int | None:
        return self._data.get("position")

    @property
    def media_duration(self) -> int | None:
        return self._data.get("duration") or None

    @property
    def volume_level(self) -> float | None:
        return self._data.get("volume")

    @property
    def extra_state_attributes(self) -> dict:
        d = self._data
        attrs = {"va_player_id": self._pid, "va_kind": d.get("kind")}
        if d.get("error"):
            attrs["va_error"] = d["error"]
        if d.get("members"):
            attrs["va_members"] = d["members"]
        return attrs

    # --- reproducción ---

    async def async_play_media(self, media_type: str, media_id: str,
                               **kwargs) -> None:
        try:
            target = parse_media_id(media_id)
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        try:
            await self._client.play(self._pid, target)
        except VAError as err:
            raise HomeAssistantError(f"Video Assistant: {err}") from err
        await self.coordinator.async_request_refresh()

    async def async_media_stop(self) -> None:
        await self._call(self._client.stop, settle=MediaPlayerState.IDLE)

    async def async_media_pause(self) -> None:
        await self._call(self._client.pause, settle=MediaPlayerState.PAUSED)

    async def async_media_play(self) -> None:
        await self._call(self._client.resume, settle=MediaPlayerState.PLAYING)

    async def async_media_seek(self, position: float) -> None:
        await self._call(self._client.seek, int(position))

    async def async_set_volume_level(self, volume: float) -> None:
        await self._call(self._client.volume, float(volume))

    async def _call(self, fn, *args, settle: MediaPlayerState | None = None) -> None:
        try:
            await fn(self._pid, *args)
        except VAError as err:
            raise HomeAssistantError(f"Video Assistant: {err}") from err
        await self.coordinator.async_request_refresh()
        if settle:
            # el aparato tarda un momento en reportar por su sensor: esperar
            # a que el estado asiente (máx. 4 s) para que el agente de voz lea
            # la verdad en su siguiente llamada — si no, «pausa» contesta
            # «ya está pausada» sobre un estado viejo y hace de todo un lío
            for _ in range(4):
                await asyncio.sleep(1)
                await self.coordinator.async_request_refresh()
                if self.state == settle:
                    break

    # --- búsqueda para Assist (HassMediaSearchAndPlay) ---

    async def async_search_media(self, query: SearchMediaQuery) -> SearchMedia:
        try:
            items = await self._client.search(query.search_query)
        except VAError as err:
            raise HomeAssistantError(f"Video Assistant: {err}") from err
        results = [(r, i) for r, i in
                   ((_browse_for(it), it) for it in items) if r is not None]
        # «pon la película X» llega con media_class=movie: si hay coincidencias
        # de esa clase, lo demás se queda fuera; si no, mejor tocar algo que nada
        if query.media_filter_classes:
            wanted = set(query.media_filter_classes)
            kept = [(r, i) for r, i in results if r.media_class in wanted]
            if kept:
                results = kept
        q = _norm(query.search_query)
        results.sort(key=lambda ri: (-_score(q, ri[1].get("title") or ""),
                                     ri[0].title))
        return SearchMedia(result=[r for r, _ in results[:MAX_SEARCH_RESULTS]])

    # --- pósters en el Media browser (sin token Plex en el navegador) ---

    async def async_get_browse_image(self, media_content_type: str,
                                     media_content_id: str,
                                     media_image_id: str | None = None
                                     ) -> tuple[bytes | None, str | None]:
        head, thumb = _thumb_of(media_content_id)
        if not thumb or not head.startswith("va:plex:"):
            return None, None
        try:
            lib_id = int(head.split(":")[2])
            data, ctype = await self._client.image(lib_id, thumb)
        except (VAError, ValueError, IndexError):
            return None, None
        return data, ctype


async def async_setup_entry(hass: HomeAssistant, entry: VAConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data.coordinator
    seen: set[int] = set()

    def _prune(alive: set[int]) -> None:
        """Borra entidades/dispositivos de players que ya no existen en VA
        (p. ej. un duplicado DLNA dismiss'd): sin esto el fantasma queda
        como «Despacho» unavailable para siempre en Ajustes."""
        reg = er.async_get(hass)
        entries = er.async_entries_for_config_entry(reg, entry.entry_id)
        dead = [e for e in entries
                if (m := re.fullmatch(rf"{entry.entry_id}-player-(\d+)",
                                      e.unique_id or ""))
                and int(m.group(1)) not in alive]
        for ent in dead:
            seen.discard(int(re.fullmatch(
                rf"{entry.entry_id}-player-(\d+)", ent.unique_id).group(1)))
            dev_id = ent.device_id
            reg.async_remove(ent.entity_id)
            dev_reg = dr.async_get(hass)
            if dev_id and not any(
                    o.device_id == dev_id
                    for o in er.async_entries_for_config_entry(reg,
                                                               entry.entry_id)
                    if o.entity_id != ent.entity_id):
                dev_reg.async_remove_device(dev_id)
            _LOGGER.warning("VA: entidad huérfana %s eliminada", ent.entity_id)

    def _pending() -> list[VideoAssistantPlayer]:
        ents = []
        if not coordinator.data:      # VA caído: no tocar nada, no sea que
            return ents               # borremos todo por un corte de red
        alive = set()
        for e in coordinator.data or []:
            pid = e.get("id")
            if pid is None:
                continue
            alive.add(pid)
            # el reproductor «Web» es la propia SPA: no es un aparato de la casa
            if pid in seen or e.get("kind") == "browser":
                continue
            seen.add(pid)
            ents.append(VideoAssistantPlayer(entry, coordinator, e))
        _prune(alive)
        return ents

    async_add_entities(_pending())

    @callback
    def _new_players() -> None:
        # VA descubre aparatos de HA cada 2 min: aquí aparecen solos
        # (ojo: los listeners del coordinator no reciben argumento alguno)
        if ents := _pending():
            async_add_entities(ents)

    entry.async_on_unload(coordinator.async_add_listener(_new_players))
