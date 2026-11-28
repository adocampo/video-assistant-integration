"""Herramientas LLM de Video Assistant: seek y stop.

HA no tiene intent nativa de seek dentro de un vídeo (lo suyo son pause,
unpause, next, previous y volumen — HassMediaSeek no existe) y el stop
tampoco llega a los agentes: por eso «avanza 30 minutos» moría en «no tengo
forma de avanzar». Music Assistant hace lo mismo con herramientas propias:
aquí se cubre el hueco, calculando el salto contra el estado de la entidad
y delegando en media_player.seek / media_stop (el componente los resuelve
por su cuenta contra VA: el seek real lo da el proxy con start=).
"""
from __future__ import annotations

import logging
import unicodedata
from typing import Any, override

import probatio

from homeassistant.components.homeassistant import async_should_expose
from homeassistant.components.llm import LLMTools
from homeassistant.components.media_player import (
    ATTR_MEDIA_DURATION,
    ATTR_MEDIA_POSITION,
    ATTR_MEDIA_TITLE,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    ATTR_SUPPORTED_FEATURES,
)
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# «avanza 3 minutos» sin decir dónde: estos estados son «hay algo de vídeo
# aquí, este es el sitio obvio»
_LIVE = (MediaPlayerState.PLAYING, MediaPlayerState.PAUSED,
         MediaPlayerState.BUFFERING)

# palabras que no definen un aparato: «la pantalla del panel» sigue
# casando con «Pantalla Panel»
_STOPWORDS = {"el", "la", "los", "las", "del", "de", "en", "el", "un", "una",
              "pantalla", "video", "vídeo", "videoassistant"}


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text).lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def _matches(name: str, query: str) -> bool:
    """«panel» casa con «Pantalla Panel»; «pantalla del despacho» con
    «Pantalla Despacho». Tokens de la consulta (sin vacíos de relleno)
    contenidos en el nombre, o el nombre contenido en la consulta."""
    n_tokens = set(_norm(name).split())
    q_tokens = {t for t in _norm(query).split() if t not in _STOPWORDS}
    if not q_tokens:
        return False
    if q_tokens <= n_tokens:
        return True
    return _norm(name) in _norm(query)


def _va_players(hass: HomeAssistant, llm_context: LLMContext) -> list[State]:
    """media_player de VA (llevan `va_player_id` en sus atributos) expuestas
    al asistente: son las únicas que saben de streams y posiciones de VA."""
    return [s for s in hass.states.async_all("media_player")
            if "va_player_id" in s.attributes
            and async_should_expose(hass, llm_context.assistant, s.entity_id)]


def _pick_player(hass: HomeAssistant, llm_context: LLMContext,
                 args: dict[str, Any]) -> tuple[State | None, str | None]:
    """(estado, error): la entidad que pide la consulta, o un mensaje con las
    candidatas para que el agente pregunte. Sin nombre elegido gana el único
    que tiene vídeo vivo; si nada arde y solo hay un aparato, ese."""
    players = _va_players(hass, llm_context)
    if not players:
        return None, "no hay reproductores de Video Assistant expuestos"
    name = (args.get("player_name") or "").strip()
    if name:
        hits = [s for s in players if _matches(
            s.attributes.get(ATTR_FRIENDLY_NAME, s.entity_id), name)]
        if not hits:
            return None, ("ningún reproductor de Video Assistant se llama "
                          f"{name!r}; opciones: "
                          + ", ".join(str(s.attributes.get(ATTR_FRIENDLY_NAME))
                                      for s in players))
        if len(hits) > 1:
            return None, ("varios reproductores casan con " + name + ": "
                          + ", ".join(str(s.attributes.get(ATTR_FRIENDLY_NAME))
                                      for s in hits))
        return hits[0], None
    live = [s for s in players if s.state in _LIVE]
    if len(live) == 1:
        return live[0], None
    if not live and len(players) == 1:
        return players[0], None
    named = ", ".join(f"{s.attributes.get(ATTR_FRIENDLY_NAME)} ({s.state})"
                      for s in (live or players))
    return None, f"no está claro en qué pantalla; activas: {named}"


def _mmss(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class SeekTool(Tool):
    """Salto dentro del vídeo en curso: relativo o absoluto."""

    name = "video_assistant__seek"
    title = "Seek in video"
    description = (
        "Moves the playback position within the video currently playing on "
        "a Video Assistant screen. Pass advance_seconds to shift from where "
        "it is (negative to rewind — «avanza 30 minutos» is advance_seconds "
        "1800, «retrocede 2 minutos» is -120) or position_seconds to jump to "
        "an absolute offset («ve al minuto 10» is position_seconds 600). "
        "Only works while a video is playing; needs no media ids."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "advance_seconds",
                description="Seconds to jump forward (negative to rewind)",
            ): probatio.Coerce(int),
            probatio.Optional(
                "position_seconds",
                description="Absolute target position, in seconds",
            ): probatio.Coerce(int),
            probatio.Optional("player_name"): cv.string,
        }
    )
    annotations = ToolAnnotations(open_world=False)
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        args = {k: v for k, v in tool_input.tool_args.items()
                if v not in (None, "")}
        state, err = _pick_player(hass, llm_context, args)
        if state is None:
            return ToolResult(data={"success": False, "error": err})
        if not int(state.attributes.get(ATTR_SUPPORTED_FEATURES, 0)) \
                & MediaPlayerEntityFeature.SEEK:
            return ToolResult(data={
                "success": False,
                "error": f"{state.attributes.get(ATTR_FRIENDLY_NAME)} no "
                         "admite buscar posición en este vídeo"})
        pos = int(state.attributes.get(ATTR_MEDIA_POSITION) or 0)
        dur = int(state.attributes.get(ATTR_MEDIA_DURATION) or 0)
        if "position_seconds" in args:
            target = int(args["position_seconds"])
        elif "advance_seconds" in args:
            target = pos + int(args["advance_seconds"])
        else:
            return ToolResult(data={
                "success": False,
                "error": "pass advance_seconds or position_seconds"})
        target = max(0, target)
        if dur:
            target = min(target, max(dur - 5, 0))
        await hass.services.async_call(
            "media_player", "media_seek",
            {ATTR_ENTITY_ID: state.entity_id, "seek_position": target},
            context=llm_context.context, blocking=True)
        return ToolResult(data={
            "success": True,
            "player": state.attributes.get(ATTR_FRIENDLY_NAME),
            "media_title": state.attributes.get(ATTR_MEDIA_TITLE),
            "position_seconds": target,
            "position": _mmss(target),
            "duration": _mmss(dur) if dur else None,
        })


class StopTool(Tool):
    """Parar de verdad (los intent nativos no traen stop al agente)."""

    name = "video_assistant__stop"
    title = "Stop video"
    description = (
        "Stops the video playing on a Video Assistant screen (for «para la "
        "película», «para el vídeo», «detén la serie»). Prefer this over "
        "pausing when the user asks to stop/turn off the video."
    )
    parameters = probatio.Schema(
        {probatio.Optional("player_name"): cv.string}
    )
    annotations = ToolAnnotations(open_world=False)
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        args = {k: v for k, v in tool_input.tool_args.items()
                if v not in (None, "")}
        state, err = _pick_player(hass, llm_context, args)
        if state is None:
            return ToolResult(data={"success": False, "error": err})
        await hass.services.async_call(
            "media_player", "media_stop", {ATTR_ENTITY_ID: state.entity_id},
            context=llm_context.context, blocking=True)
        return ToolResult(data={
            "success": True,
            "player": state.attributes.get(ATTR_FRIENDLY_NAME),
            "stopped": state.attributes.get(ATTR_MEDIA_TITLE),
        })


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Seek and stop, only when there are Video Assistant players exposed."""
    players = _va_players(hass, llm_context)
    if api_id != LLM_API_ASSIST or not llm_context.assistant:
        return None
    if not players:
        return None
    tools: list[Tool] = [StopTool()]
    if any(int(s.attributes.get(ATTR_SUPPORTED_FEATURES, 0))
           & MediaPlayerEntityFeature.SEEK for s in players):
        tools.append(SeekTool())
    return LLMTools(tools=tools)
