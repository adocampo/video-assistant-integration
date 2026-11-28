# Custom component de Home Assistant (`custom_components/video_assistant/`)

El sueño MA-style hecho entidad: dices **«pon la película 12 monos en el panel»**
por Assist y el vídeo aterriza en la pantalla sin abrir la web de VA. Igual que
Music Assistant con la música.

## Cómo encaja (la pieza de HA 2026.x)

Desde 2026.x HA trae la intent nativa **`HassMediaSearchAndPlay`** (skill
«search and play media», expuesta también a los agentes LLM como Mephisto):

```
«pon la película X en el panel»
  └─ Mephisto → intent HassMediaSearchAndPlay {search_query: X, name: Panel}
       └─ busca media_player con SEARCH_MEDIA|PLAY_MEDIA cuyo nombre case
            └─ entity.async_search_media() ──► VA GET /api/search?q=X
                 └─ primer resultado → entity.play_media(media_content_id)
                      └─ VA POST /api/play ─► resuelve directo vs proxy
                           └─ VA llama por websocket a esphome.panel_play_video
```

La entidad sabe de VA todo lo que `player_json`/`/api/play/now` reportan:
estado (playing/paused/buffering/idle), título, posición estimada, volumen, y
qué soporta cada aparato (pausa, seek, volumen) → las features de HA salen de ahí.

## El `media_content_id`

Cómpacto propio, parseable sin red:

| Formato | Target de VA |
|---|---|
| `va:plex:{lib_id}:{rating_key}` | `{kind: plex, lib_id, rating_key}` |
| `va:file:{src_id}:{path}` | `{kind: file, src_id, path}` |
| `va:darr:{src_id}:{channel_id}` | `{kind: darr, src_id, channel_id}` |
| `va:darrvod:{src_id}:{ctype}:{uuid}` | `{kind: darrvod, ...}` |

Un `#fragmento` final (URL-encoded) guarda el path del póster Plex: así
`async_get_browse_image` lo sirve vía el proxy de imágenes de VA sin
re-consultar nada, y `play_media` lo ignora. `play_media` también acepta un
target JSON crudo si un autómata prefiere hablar en claro.

## Reproductores: HA manda, VA refleja

Los aparatos se dan de alta **en HA** (TECHO5 como ESPHome, TVs, satélites con
pantalla…). VA los descubre (`va/hadiscover.py`) y el componente crea una
entidad por cada uno de VA — sin formularios ni listas. El reproductor «Web»
(la SPA) se excluye: no es un aparato de la casa. Los aparatos nuevos de VA
aparecen como entidades sin reiniciar (listener del coordinator).

**Anti-bucle**: `hadiscover` ignora las `media_player` cuyo `platform` del
entity registry es `video_assistant` — si no, la entidad de VA se redescubriría
a sí misma como reproductor nuevo (bucle entidad→player→entidad).

## Puesta en marcha (despliegue real)

1. **VA v0.2 desplegado** (docker compose del repo en samael, `:8099`) con
   `VA_HA_URL`/`VA_HA_TOKEN` apuntando a HA — es la vía por la que VA lanza en
   los aparatos.
2. **Token de API**: VA → Ajustes → Tokens de API → crear (`vat_...`). Se usa
   como `Bearer` en todos los `/api/*`.
3. **Instalar la integración**: repo personalizado de Marketplace con la URL
   de este repo (el marketplace nativo de 2026.x lee `hacs.json`), o copiar
   `custom_components/video_assistant/` al config de HA a mano. Reiniciar HA.
4. **Settings → Dispositivos y servicios → Añadir integración → Video
   Assistant**: URL del servidor VA + token.
5. **Nombres para la voz** — importante:
   - La entidad se llama como el aparato («Panel», «Despacho»…). Para «en el
     panel» funcione, la entidad del componente debe ser LA que responde a ese
     nombre: renombrar el **dispositivo** (ver rarezas: el `friendly_name` de
     la entidad sale del dispositivo) y desexponer a Assist los media_player
     crudos del ESPHome (speakers, DLNA) con websocket
     `config/entity_registry/update` + `options_domain:"conversation"`
     `{"should_expose": false}`.
   - Si dos entidades casan con el nombre, la intent falla por ambigüedad.
6. **Probar por voz sin hablar** (contra Mephisto):
   `conversation/process` con `text: "pon la película 12 monos en el panel"`
   y el `agent_id` de la subentrada.

## E2E real verificado (2026-11-28, HA 2026.11 de casa)

Flow REST → 4 entidades (`Pantalla Panel`, `Pantalla Despacho`, `Pantalla
Salón`, `Pantalla Intercom`); `search_media` «12 monos» → movie+tv_show con
`va:plex:…`; `play_media` → el Panel reproduciendo con título/duración/
posición/volumen; y la cadena de voz entera: `conversation/process` con
Mephisto «pon la película 12 monos en la pantalla del despacho» →
*«Poniendo 12 monos en la pantalla del despacho»* → Show reproduciendo.

## Nomenclatura recomendada (para usuarios, incluido este)

Un aparato con pantalla es dos cosas a la vez: altavoz (MA) y pantalla (VA).
La intent nativa resuelve «en el X» **por nombre**, y si dos entidades válidas
se llaman igual falla por ambigüedad — también para agentes LLM (el LLM elige
el skill por contexto, pero el aparato viaja como nombre y lo resuelve el
matcher). Recomendación canónica: nombrar por **rol**, no por trasto:

- entidades de VA → «Pantalla Despacho», «Pantalla Comedor»…
- entidades de MA → «Altavoz Despacho», «Altavoz Habitación»…

Así «pon la película X en la pantalla del despacho» resuelve determinista,
sin depender de que el LLM adivine. El nombre de la entidad sale del nombre
del player en VA (renombrar allí **antes** del alta; después, renombrar
también la entidad en HA). Los media_player crudos del ESPHome (speakers)
conviene desexponerlos a Assist para no sumar candidatos.

## Control por voz: las tools de `llm.py`

HA 2026.x da a los agentes LLM (Mephisto mediante) las intents de `media_player`
como tools: pausa, reanudar, volumen, mute, siguiente/anterior y el par
search/play. **No hay intent nativa de seek** y el stop tampoco llega al agente
— «avanza 30 minutos» moría en un «no tengo forma de avanzar». La integración
aporta las dos que faltan (`llm.py`, el mismo patrón que usa Music Assistant):

- **`video_assistant__seek`** — `advance_seconds` (con signo: +avanza, −retrocede)
  o `position_seconds` (absoluto). Resuelve la pantalla por nombre (tokens,
  tolerante a «la pantalla del…»), y sin nombre elegida gana la única que tiene
  vídeo vivo; salta contra `media_position` de la entidad y delega en
  `media_player.media_seek` (el componente lo traduce al `start=` del proxy).
- **`video_assistant__stop`** — parar de verdad; los nativos solo pausan.
- **`video_assistant__continue_watching`** — «continúa viendo Dune», «sigue
  con lo último que dejé»: busca en «Seguir viendo» (`/api/watch/resume`,
  difuso por título; sin título gana la más reciente) y lanza por `/api/play`
  con `start=` de la posición guardada. Ojo: no confundir con reanudar un
  vídeo pausado (eso es la intent nativa). En series la fila guarda el
  título del **episodio** en `title` y la serie en `show` — se puntúan los
  dos, y el parámetro `kind` («la serie X» → episode) desempata cuando hay
  homónimos («12 monos» peli vs serie). El error de no-encontrado lista las
  filas nombrando las series, que es como la gente las busca: «El arca» no
  está, pero al ver «The Ark (Experimento fallido)» el LLM reintenta solo.
- **`video_assistant__pick`** — «busca X en el panel» con varios candidatos
  plausibles: manda la búsqueda a la pantalla del Show (acción ESPHome
  `show_pick` de la feature `vapick` del firmware techo5, rama
  `video-search-pick`), el usuario **toca** la fila y el aparato se la
  devuelve a VA por `/api/play` — HA no vuelve a participar. El servicio
  sale en el JSON del player de VA como `pick_service`
  (`supports_pick=True`); sin él (Spot, DLNA, firmware viejo) la tool falla
  con «busca y reproduce tú el mejor candidato» y el LLM retrocede a la
  pregunta. La acción ESPHome declara respuesta (`{"results": "N"}`) → hay
  que llamarla con `return_response=True`.

Ambas solo se publican si hay entidades de VA expuestas al asistente.

Tras cualquier orden de transporte (pausa/reanudar/parar) el componente espera
hasta 4 s a que el sensor del aparato asiente: si el agente lee el estado
mientras aún está transitando, narra mentira («ya está pausada» sobre un
vídeo vivo) y el lío se multiplica en las llamadas siguientes.

## Rarezas verificadas (2026-11-27/28, HA 2026.11)

- **`search_media` es un servicio `return_response`**: por websocket hay que
  mandar `"return_response": true` en el `call_service` (si no, «The action
  requires responses and must be called with return_response=True») y
  responde en `result.response[entity_id].result`; por REST no lo pruebes
  (no devuelve la respuesta del servicio).
- **Renombrar para la voz va por el DISPOSITIVO**: las entidades no traen
  nombre propio — el `friendly_name` compone `dispositivo + entidad`—, así
  que renombrar la entidad produce «Panel Pantalla Panel». Lo correcto:
  `config/device_registry/update` con **`name_by_user`** (el campo `name` lo
  rechaza: «not a valid option at 'name'») y limpiar el nombre de la entidad
  con `config/entity_registry/update` + `"name": null`.
- **`homeassistant.expose_entity` no existe como servicio llamable**
  (2026.11): desexponer a Assist por `config/entity_registry/update` +
  `options_domain:"conversation"` + `{"should_expose": false}`.
- **Sin `turn_off`**: la entidad no lo declara — parar con
  `media_player.media_stop`.
- **El seek se llama `media_player.media_seek` con campo `seek_position`**
  (segundos). `media_player.seek` / `seek_time` no existen en 2026.x y el
  error de validación solo lo ve el agente, que lo narra a su manera.
- **Las constantes `ATTR_MEDIA_*` viven en `homeassistant.components.media_player`**,
  no en `homeassistant.const`: importarlas mal revienta el import del platform
  `llm.py` y el fallo es silencioso (el agente simplemente «no sabe hacer» la
  cosa; el import fallido no aparece en el log normal — para depurar,
  `docker exec homeassistant python -c "import sys; sys.path.insert(0,'/config');
  import custom_components.X.llm"`).
- **Los listeners del `DataUpdateCoordinator` se llaman sin argumentos**
  (2026.x): un `def _on_update(_event)` lanza `TypeError` en cada refresco y
  lo inunda el log — el listener de jugadores nuevos lo pagó.
- **El log INFO de custom components no sale en `docker logs`** del container
  HAOS-like: para depuración rápida usa `warning`.
- **Renombrar un reproductor de MA en HA se propaga a VA**: `hadiscover` sigue
  los renombrados de HA salvo `name ≠ ha_name` en el config del player. Al
  renombrar MA a «Altavoz X», los players VA de esos aparatos arrastraban el
  nombre y el DLNA liberó el hueco «Despacho» y apareció como player nuevo.
  Arreglo: fijar nombre en VA (deja `ha_name` desalineado → intocable) y
  dismiss del duplicado.
- **El buscador de Plex es literal**: «Doce monos» no encuentra
  «12 monos» — la intent reproduce el primer resultado, así que si Plex no
  tiene coincidencias la intent responde «sin resultados» y Mephisto lo narra.
  Mejora posible (VA): sinónimos/alias o búsqueda difusa en `/api/search`.
- **El POST REST de un config flow** valida contra el schema de probatio del
  paso: las claves extra se rechazan con «not a valid option at 'X'» (y
  `step_id` NO se cuela si el schema es estricto).
- **El ranking de resultados** es del componente (no de Plex): exacto >
  empieza-por > contiene > palabras-sueltas. Con `media_class` (el LLM dice
  «película»), si hay resultados de esa clase los demás se descartan.
- **Estados**: VA reporta `playing/paused/buffering/loading/asking/idle/""`;
  loading/asking se pintan como `buffering` y `""` como `off`.

## Qué falta (viaja al roadmap)

- `media_source` propio (que «Video Assistant» salde en el Media browser con
  pósters, navegable por librerías) — la base de imágenes ya está hecha.
- OAuth2 con HA (hoy: PAT). El repo Marketplace ya es este repo.
- Ajustes por entidad (audio/subs por defecto al reproducir por voz).
