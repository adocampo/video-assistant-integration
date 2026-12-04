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

import json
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
from homeassistant.exceptions import HomeAssistantError, ServiceNotFound
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)

from .client import VAError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# «avanza 3 minutos» sin decir dónde: estos estados son «hay algo de vídeo
# aquí, este es el sitio obvio»
_LIVE = (MediaPlayerState.PLAYING, MediaPlayerState.PAUSED,
         MediaPlayerState.BUFFERING)

# el nombre de pantalla es opcional en todas las tools: sin él, la tool resola
# sola la pantalla a la que se está hablando (ver _pick_player)
_PLAYER_NAME = probatio.Optional(
    "player_name",
    description="Only when the user names a screen; omit to use the screen "
                "the user is talking to",
)

# palabras que no definen un aparato: «la pantalla del panel» sigue
# casando con «Pantalla Panel»
_STOPWORDS = {"el", "la", "los", "las", "del", "de", "en", "el", "un", "una",
              "pantalla", "video", "vídeo", "videoassistant"}


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text).lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    # «Érase una vez... El cuerpo humano» debe casar con como lo dice nadie:
    # la puntuación sobra («...», «:», «-») y los espacios se colapsan.
    return " ".join("".join(c if c.isalnum() else " " for c in text).split())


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


def _va_client(hass: HomeAssistant):
    """El VAClient de la entrada: el mismo del coordinator, sin re-crear."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if rd := getattr(entry, "runtime_data", None):
            return rd.client
    return None


def _name_score(q: str, q_tokens: set, name: str) -> int:
    if not name:
        return 0
    if q == name:
        return 4
    if q in name or name in q:
        return 3
    if q_tokens and q_tokens <= set(name.split()):
        return 2
    return 0


def _best_match(title: str, items: list[dict],
                kind: str = "") -> dict | None:
    """Título dicho por el usuario → entrada de «Seguir viendo».

    En series el `title` de la fila es el del EPISODIO («Y llegamos al
    final»), así que se puntúa también contra `show` («12 monos»), que es lo
    que la gente dice. `kind` ("movie"/"episode") inclina la balanza cuando
    el usuario especifica: «la serie 12 monos» no debe ganar la película.
    Exacto > contenido > palabras comunes; empate gana la más reciente
    (la lista ya viene ordenada)."""
    q = _norm(title)
    q_tokens = set(q.split())
    best, best_score = None, 0
    for it in items:
        score = max(
            _name_score(q, q_tokens, _norm(str(it.get("title") or ""))),
            _name_score(q, q_tokens, _norm(str(it.get("show") or ""))),
        )
        if kind:
            if it.get("kind") == kind:
                score += 1
            elif score:
                score -= 1
        if score > best_score:
            best, best_score = it, score
    return best if best_score >= 2 else None


def _row_label(entry: dict) -> str:
    """Fila legable de «Seguir viendo»: las series se nombran por la serie
    (su `title` es el del episodio, que a nadie le suena de nada)."""
    if entry.get("kind") == "episode" and entry.get("show"):
        return f"{entry['show']} ({entry.get('title')})"
    return str(entry.get("title") or "?")


def _resume_target(entry: dict) -> dict | None:
    """Target de VA para una entrada de «Seguir viendo» (la forma que ya
    usa play_media con los media_id `va:*`)."""
    if entry.get("lib_id") and entry.get("rating_key"):
        return {"kind": "plex", "lib_id": entry["lib_id"],
                "rating_key": str(entry["rating_key"])}
    if entry.get("src_id") and entry.get("path"):
        return {"kind": "file", "src_id": entry["src_id"],
                "path": entry["path"]}
    return None


def _players_at_speaker(hass: HomeAssistant, llm_context: LLMContext,
                        players: list[State]) -> list[State]:
    """Los VA players de la habitación del aparato al que se está hablando.

    Es el mismo truco que usa la música: «pon música» sin decir dónde suena
    en el altavoz de la sala del satellite que oyó la orden. El aparato que
    manda el audio llega como llm_context.device_id; su área (efectiva)
    filtra a los players cuya entidad —o el dispositivo de la entidad, que
    es el caso de VA, donde el área se pone en el aparato— vive en esa sala.
    Sin device_id (MCP, UI) o sin área en algún lado, vacío."""
    if not llm_context.device_id:
        return []
    dev_reg = dr.async_get(hass)
    speaker = dev_reg.async_get(llm_context.device_id)
    if speaker is None:
        return []
    area_id = dr.async_get_effective_area_id(hass, speaker)
    if not area_id:
        return []
    ent_reg = er.async_get(hass)
    out: list[State] = []
    for s in players:
        entry = ent_reg.async_get(s.entity_id)
        if entry is None:
            continue
        own = entry.area_id
        if own is None and entry.device_id:
            if (dev := dev_reg.async_get(entry.device_id)):
                own = dr.async_get_effective_area_id(hass, dev)
        if own == area_id:
            out.append(s)
    return out


def _pick_player(hass: HomeAssistant, llm_context: LLMContext,
                 args: dict[str, Any]) -> tuple[State | None, str | None]:
    """(estado, error): la entidad que pide la consulta, o un mensaje con las
    candidatas para que el agente pregunte. Sin nombre elegido gana la sala a
    la que se está hablando (como la música); si ahí no arde nada o no hay
    sala, gana el único que tiene vídeo vivo; si nada arde y solo hay un
    aparato, ese."""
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
    here = _players_at_speaker(hass, llm_context, players)
    if len(here) == 1:
        return here[0], None
    if len(here) > 1:
        # varias pantallas en la misma sala: la que tenga vídeo vivo, y si
        # ninguna, preguntar solo entre las de la sala
        live_here = [s for s in here if s.state in _LIVE]
        if len(live_here) == 1:
            return live_here[0], None
        players = here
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


def _player_json(hass: HomeAssistant, pid: int) -> dict | None:
    """La ficha del player tal como la sirve VA (coordinator data): de ahí
    salen pick_service/supports_pick."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        rd = getattr(entry, "runtime_data", None)
        if rd and rd.coordinator.data:
            for p in rd.coordinator.data:
                if p.get("id") == pid:
                    return p
    return None


# El picker como add-on: github.com/adocampo/techo5-vass. La acción de
# comandos de add-ons es hermana del picker nativo del firmware —
# esphome.<slug>_show_pick → esphome.<slug>_addon_command — y es el futuro:
# la feature nativa fue rechazada aguas arriba, el add-on es la vía viva.
_VASS_ADDON = "techo5-vass"


def _addon_service(player: dict) -> str | None:
    """La acción addon_command de la pantalla si es un TECHO5 de ESPHome."""
    svc = str(player.get("pick_service") or "")
    if svc.startswith("esphome.") and svc.endswith("_show_pick"):
        return svc[:-len("_show_pick")] + "_addon_command"
    return None


async def _vass_try(hass: HomeAssistant, llm_context: LLMContext,
                    player: dict | None, command: str,
                    args: dict | None = None):
    """Llama a techo5-vass en la pantalla. El addón contesta al momento (la
    lista se monta después, en su página) — holgado dentro de los 4 s que la
    acción le da.

    Devuelve None si la pantalla no habla add-ons o no tiene el addón
    instalado: la llamada anterior (el picker del firmware) sigue valiendo.
    Si no, (ok, texto): la respuesta del addón — ok dice si aceptó, y con
    ok falsa el texto es su motivo, que es noticia para el usuario, no
    motivo para probar la vía vieja."""
    service = _addon_service(player or {})
    if not service:
        return None
    domain, _, svc = service.partition(".")
    try:
        resp = await hass.services.async_call(
            domain, svc,
            {"addon": _VASS_ADDON, "command": command,
             "args": json.dumps(args) if args else ""},
            blocking=True, return_response=True,
            context=llm_context.context,
        )
        text = str((resp or {}).get("text")
                   or (resp or {}).get("response", {}).get("text") or "")
        return True, text
    except ServiceNotFound:
        return None      # pantalla sin sistema de add-ons: que hable el firmware
    except HomeAssistantError as err:
        if "not running" in str(err):
            return None  # el addón no está instalado en esta pantalla
        return False, str(err)


class TVTool(Tool):
    """«Pon la 1»: canal de televisión en directo (IPTV)."""

    name = "video_assistant__tv"
    title = "Play TV channel"
    description = (
        "Plays a LIVE TV channel (IPTV/TDT) on a Video Assistant screen — "
        "for «pon la 1», «pon antena 3 en el salón», «pon las noticias», "
        "«pon la tele», «pon el canal de fútbol». The channel name is "
        "matched loosely («la 1» finds «La 1»). This is the ONLY way to "
        "play live TV: never use the media search for channels. But when "
        "the user wants to BROWSE («ponme los canales», «¿qué dan?») use "
        "the channels-list tool, not this one. If the name is unknown the "
        "result lists the available channels — offer them to the user."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "channel",
                description="Channel as the user said it; empty = generic "
                            "«pon la tele» (plays a default)",
            ): cv.string,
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
        client = _va_client(hass)
        if client is None:
            return ToolResult(data={"success": False,
                                    "error": "Video Assistant no está listo"})
        name = str(args.get("channel") or "").strip()
        try:
            chans = await client.tv_channels(name)
        except VAError as va_err:
            return ToolResult(data={"success": False, "error": str(va_err)})
        if not chans:
            all_ch = await client.tv_channels("")
            return ToolResult(data={
                "success": False,
                "error": f"«{name}» no es ningún canal; hay: "
                         + ", ".join(str(c.get("title"))
                                     for c in all_ch[:20])})
        ch = chans[0]     # el servidor ya ordena por afinidad
        try:
            await client.play(int(state.attributes["va_player_id"]),
                              {"kind": "darr", "src_id": ch["src_id"],
                               "channel_id": ch["channel_id"]})
        except VAError as va_err:
            return ToolResult(data={"success": False, "error": str(va_err)})
        return ToolResult(data={
            "success": True,
            "player": state.attributes.get(ATTR_FRIENDLY_NAME),
            "channel": ch.get("title"),
            "number": ch.get("number"),
            "instruction": "Di que ponen el canal en la pantalla.",
        })


class PickTool(Tool):
    """«Busca X en el panel» con varios candidatos: la lista va a la pantalla
    y el usuario elige con el dedo (feature/vapick del aparato)."""

    name = "video_assistant__pick"
    title = "Pick video on screen"
    description = (
        "Shows a touchable list of search results ON the screen of a Video "
        "Assistant display, so the user picks one with a finger and the "
        "device plays it itself — for «busca Dune en el panel», «pon una peli "
        "de monstruos en el salón» when several candidates are plausible and "
        "the user did not say which one. Movies and series only: for live TV "
        "channels use the TV tool. With one clear match prefer playing "
        "directly. When the user does not name a screen, omit player_name: it "
        "automatically goes to the screen the user is talking to. Only "
        "screens that support it; if it fails, fall back to searching and "
        "playing the best candidate yourself."
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                "query",
                description="What to search, as the user said it",
            ): cv.string,
            _PLAYER_NAME: cv.string,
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
        pid = state.attributes.get("va_player_id")
        player = _player_json(hass, int(pid)) if pid is not None else None
        service = (player or {}).get("pick_service")
        if not service:
            return ToolResult(data={
                "success": False,
                "error": "esa pantalla no admite elegir con el dedo; busca "
                         "y reproduce tú el mejor candidato"})
        tried = await _vass_try(hass, llm_context, player, "pick",
                                {"query": str(args["query"])})
        if tried is not None:
            ok, text = tried
            if not ok:
                return ToolResult(data={"success": False, "error": text})
            return ToolResult(data={
                "success": True,
                "player": state.attributes.get(ATTR_FRIENDLY_NAME),
                "instruction": "Di que la lista está subiendo a la pantalla "
                               "y que el usuario toque la que quiera; no "
                               "elijas tú."})
        domain, _, svc = str(service).partition(".")
        try:
            resp = await hass.services.async_call(
                domain, svc, {"q": str(args["query"])},
                blocking=True, return_response=True,
                context=llm_context.context,
            )
        except ServiceNotFound:
            return ToolResult(data={
                "success": False,
                "error": "esa pantalla no admite elegir con el dedo; busca "
                         "y reproduce tú el mejor candidato"})
        except HomeAssistantError as ha_err:
            return ToolResult(data={"success": False, "error": str(ha_err)})
        results = (resp or {}).get("results") or \
            (resp or {}).get("response", {}).get("results")
        return ToolResult(data={
            "success": True,
            "player": state.attributes.get(ATTR_FRIENDLY_NAME),
            "results": results,
            "instruction": "Di que hay N resultados en la pantalla y que "
                           "el usuario toque el que quiera; no elijas tú.",
        })


class ChannelsTool(Tool):
    """«Ponme los canales de TV»: la lista de canales con lo que dan ahora,
    a la pantalla, para elegir con el dedo (el picker del aparato en modo
    tv:)."""

    name = "video_assistant__channels"
    title = "List TV channels on screen"
    description = (
        "Shows the list of live TV channels ON the screen of a Video "
        "Assistant display so the user browses and taps one. Two faces: "
        "plain for «ponme los canales» (a wall of channel logos), and "
        "now=true for «¿qué están dando?», «qué echan ahora en los de "
        "cine?» (each channel with the program it is airing and its "
        "hours). This is for BROWSING channels; to play one the user "
        "named, use the TV tool instead. An optional word filters the "
        "list («los de deportes» -> deportes). When the user does not "
        "name a screen, omit player_name: it automatically goes to the "
        "screen the user is talking to."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "word",
                description="ONLY a category or name the user gave "
                            "(«deportes», «niños», «antena»); empty for a "
                            "plain «los canales» / «la tele». Categories "
                            "match too: «los de noticias» finds the news "
                            "group",
            ): cv.string,
            probatio.Optional(
                "now",
                description="true when the user asks what is ON right now "
                            "(«¿qué están dando?», «qué echan ahora?»): the "
                            "screen shows each channel with its current "
                            "program and hours instead of a wall of logos",
            ): cv.boolean,
            _PLAYER_NAME: cv.string,
        }
    )
    annotations = ToolAnnotations(open_world=False)
    integration = DOMAIN

    # words that mean «TV» without filtering anything: «los canales de
    # televisión» is every channel, not the ones called «televisión»
    _GENERIC = {"tele", "televisin", "television", "tv", "canal", "canales",
                "televisiones", "canalitos"}

    @classmethod
    def _filter(cls, raw: str) -> str:
        """The word minus its TV-shaped noise: «deportes» stays, «de la
        televisión» becomes nothing."""
        import unicodedata
        out = []
        for w in raw.lower().split():
            w = "".join(c for c in unicodedata.normalize("NFKD", w)
                        if not unicodedata.combining(c))
            if w.strip(".,;:") in cls._GENERIC:
                continue
            out.append(w)
        return " ".join(out)

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        args = {k: v for k, v in tool_input.tool_args.items()
                if v not in (None, "")}
        word = self._filter(str(args.get("word", "")))
        state, err = _pick_player(hass, llm_context, args)
        if state is None:
            return ToolResult(data={"success": False, "error": err})
        pid = state.attributes.get("va_player_id")
        player = _player_json(hass, int(pid)) if pid is not None else None
        service = (player or {}).get("pick_service")
        if not service:
            return ToolResult(data={
                "success": False,
                "error": "esa pantalla no admite listas táctiles; di al "
                         "usuario que nombre un canal y reprodúcelo con la "
                         "tool de TV"})
        # Primero se pregunta a VA si la palabra casa algo (canal o
        # categoría): si no casa nada no se monta una pantalla vacía, se
        # responde con las categorías que sí existen.
        client = next((rd.client for e in hass.config_entries.async_entries(DOMAIN)
                       if (rd := getattr(e, "runtime_data", None))), None)
        if client is not None and word:
            try:
                data = await client.tv_channels_full(word)
                if not data.get("items"):
                    cats = ", ".join(data.get("groups") or []) or "ninguna"
                    return ToolResult(data={
                        "success": False,
                        "error": f"ningún canal casa con {word!r}; las "
                                 f"categorías que hay son: {cats}. Ofrecédselas "
                                 "al usuario, y la lista completa si prefiere."})
            except VAError:
                pass  # si VA no contesta, se intenta la pantalla de todas formas

        now = args.get("now") in (True, "true", "True")
        cargs = {}
        if word:
            cargs["word"] = word
        if now:
            cargs["now"] = True
        tried = await _vass_try(hass, llm_context, player, "channels",
                                cargs or None)
        if tried is not None:
            ok, text = tried
            if not ok:
                return ToolResult(data={"success": False, "error": text})
            return ToolResult(data={
                "success": True,
                "player": state.attributes.get(ATTR_FRIENDLY_NAME),
                "instruction": "Di que la lista de canales está en la pantalla "
                               "y que toque el que quiera (deslizando se ven "
                               "más); no elijas tú."})
        domain, _, svc = str(service).partition(".")
        q = ("tvnow:" if now else "tv:") + word
        try:
            resp = await hass.services.async_call(
                domain, svc, {"q": q},
                blocking=True, return_response=True,
                context=llm_context.context,
            )
        except ServiceNotFound:
            return ToolResult(data={
                "success": False,
                "error": "esa pantalla no admite listas táctiles; di al "
                         "usuario que nombre un canal y reprodúcelo con la "
                         "tool de TV"})
        except HomeAssistantError as ha_err:
            return ToolResult(data={"success": False, "error": str(ha_err)})
        results = (resp or {}).get("results") or \
            (resp or {}).get("response", {}).get("results")
        return ToolResult(data={
            "success": True,
            "player": state.attributes.get(ATTR_FRIENDLY_NAME),
            "results": results,
            "instruction": "Di que la lista de canales está en la pantalla "
                           "y que toque el que quiera (deslizando se ven "
                           "más); no elijas tú.",
        })


class ContinueTool(Tool):
    """«Continúa viendo X»: reanuda una entrada de «Seguir viendo»."""

    name = "video_assistant__continue_watching"
    title = "Continue watching"
    description = (
        "Resumes something already started, from Video Assistant's "
        "«Seguir viendo» (continue-watching) list, at the saved position — "
        "for «continúa viendo Dune», «sigue con la peli de antes», "
        "«continuemos viendo la serie X». Pass title as the user said it "
        "(for a series, the SERIES name) and kind when they specify "
        "(película/serie/episodio); with no title the whole continue-watching "
        "list goes ON SCREEN (on touch displays) for the user to tap, and "
        "continues the most recent entry elsewhere. NOT for starting fresh "
        "(use the media search) and NOT for un-pausing a paused video (use "
        "the resume media tool)."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "title",
                description="What to continue, as the user said it. For a "
                            "series pass the SERIES name, not the episode",
            ): cv.string,
            probatio.Optional(
                "kind",
                description="'movie' or 'episode' — only when the user "
                            "specifies («la serie X», «la peli Y»)",
            ): cv.string,
            _PLAYER_NAME: cv.string,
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
        client = _va_client(hass)
        if client is None:
            return ToolResult(data={"success": False,
                                    "error": "Video Assistant no está listo"})
        try:
            items = await client.watch_list()
        except VAError as va_err:
            return ToolResult(data={"success": False, "error": str(va_err)})
        if not items:
            return ToolResult(data={
                "success": False,
                "error": "no hay nada empezado en «Seguir viendo»"})
        if not args.get("title"):
            # «sigue con lo de antes» sin decir qué: si la pantalla admite
            # listas táctiles, la fila entera va a la pantalla y el dedo
            # elige; cada fila arranca donde estaba, no desde el principio
            pid = state.attributes.get("va_player_id")
            player = _player_json(hass, int(pid)) if pid is not None else None
            service = (player or {}).get("pick_service")
            if service:
                tried = await _vass_try(hass, llm_context, player, "cont")
                if tried is not None:
                    ok, text = tried
                    if not ok:
                        return ToolResult(data={"success": False,
                                                "error": text})
                    return ToolResult(data={
                        "success": True,
                        "player": state.attributes.get(ATTR_FRIENDLY_NAME),
                        "instruction": "Di que «Seguir viendo» está en la "
                                       "pantalla y que toque lo que quiera; "
                                       "cada cosa sigue donde la dejó. No "
                                       "elijas tú."})
                domain, _, svc = str(service).partition(".")
                try:
                    resp = await hass.services.async_call(
                        domain, svc, {"q": "cont:"},
                        blocking=True, return_response=True,
                        context=llm_context.context,
                    )
                    results = (resp or {}).get("results") or \
                        (resp or {}).get("response", {}).get("results")
                    if str(results) not in ("0", "None", ""):
                        return ToolResult(data={
                            "success": True,
                            "player": state.attributes.get(ATTR_FRIENDLY_NAME),
                            "results": results,
                            "instruction": "Di que «Seguir viendo» está en la "
                                           "pantalla y que toque lo que quiera; "
                                           "cada cosa sigue donde la dejó. No "
                                           "elijas tú."})
                except (ServiceNotFound, HomeAssistantError):
                    pass  # sin pantalla táctil (o falló), se continúa la más reciente
            entry = items[0]          # la lista ya viene por más reciente
        else:
            title = args["title"]
            kind = str(args.get("kind") or "").lower()
            entry = _best_match(title, items,
                                kind if kind in ("movie", "episode") else "")
            if entry is None:
                return ToolResult(data={
                    "success": False,
                    "error": f"«{title}» no está en «Seguir viendo»; en la "
                             "fila hay: " + ", ".join(
                                 _row_label(i) for i in items[:15])})
        target = _resume_target(entry)
        if target is None:
            return ToolResult(data={
                "success": False,
                "error": "esa entrada de «Seguir viendo» no es reanudable por voz"})
        start = int(entry.get("position") or 0)
        try:
            await client.play(int(state.attributes["va_player_id"]), target,
                              start=start)
        except VAError as va_err:
            return ToolResult(data={"success": False, "error": str(va_err)})
        dur = int(entry.get("duration") or 0)
        return ToolResult(data={
            "success": True,
            "player": state.attributes.get(ATTR_FRIENDLY_NAME),
            "title": _row_label(entry),
            "kind": entry.get("kind"),
            "resumed_at": _mmss(start),
            "duration": _mmss(dur) if dur else None,
            "instruction": "Di que sigues desde donde lo dejó, con el minuto.",
        })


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
            _PLAYER_NAME: cv.string,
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
        {_PLAYER_NAME: cv.string}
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
    tools: list[Tool] = [StopTool(), ContinueTool(), TVTool(), PickTool(),
                         ChannelsTool()]
    if any(int(s.attributes.get(ATTR_SUPPORTED_FEATURES, 0))
           & MediaPlayerEntityFeature.SEEK for s in players):
        tools.append(SeekTool())
    return LLMTools(tools=tools)
