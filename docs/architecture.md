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
3. **Instalar el componente**: copiar `custom_components/video_assistant/` en
   el config de HA (o repo Marketplace cuando exista). Reiniciar HA.
4. **Settings → Dispositivos y servicios → Añadir integración → Video
   Assistant**: URL (`http://192.168.1.100:8099`) + token.
5. **Nombres para la voz** — importante:
   - La entidad se llama como el aparato («Panel», «Despacho»…). Para «en el
     panel» funcione, la entidad del componente debe ser LA que responde a ese
     nombre: desexponer a Assist los media_player crudos del ESPHome
     (`media_player.techo5_panel_087f22`, `media_player.despacho`, el speaker
     del Echo…) con websocket `config/entity_registry/update` +
     `options_domain:"conversation"` `{"should_expose": false}`.
   - Si dos entidades casan con el nombre, la intent falla por ambigüedad.
6. **Probar por voz sin hablar** (contra Mephisto):
   `conversation/process` con `text: "pon la película 12 monos en el panel"`
   y el `agent_id` de la subentrada.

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

## Rarezas verificadas (2026-11-27, HA 2026.11)

- **`search_media` es un servicio `return_response`**: por websocket responde
  en `result.response[entity_id].result`; por REST no lo pruebes (no devuelve
  la respuesta del servicio).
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
- Repo Marketplace + OAuth2 con HA (hoy: PAT).
- Ajustes por entidad (audio/subs por defecto al reproducir por voz).
