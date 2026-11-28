# Video Assistant — integración de Home Assistant

> La integración de Home Assistant para [Video Assistant](https://github.com/adocampo/video-assistant):
> una entidad `media_player` por reproductor de VA, con la intent nativa de voz
> **`HassMediaSearchAndPlay`** — «pon la película 12 monos en el panel» — y el
> control completo (play/pausa/seek/volumen/parar/«continúa viendo X») sin
> abrir la web de VA.

Igual que Music Assistant con la música: VA decide qué se reproduce y cómo
(directo o transcode, audio por idioma, subtítulos), HA solo manda la orden al
aparato. Esta integración es un cliente de la API de VA — el servidor vive en
[adocampo/video-assistant](https://github.com/adocampo/video-assistant).

## Cómo encaja

```
«pon la película X en el panel»
  └─ Assist (Mephisto) → intent HassMediaSearchAndPlay {search_query: X, name: Panel}
       └─ entity.async_search_media() ──► VA GET /api/search?q=X
            └─ primer resultado → entity.play_media(media_content_id)
                 └─ VA POST /api/play ─► resuelve directo vs proxy
                      └─ VA llama por websocket a esphome.panel_play_video
```

Una entidad por reproductor de VA (se descubren solos: HA manda, VA refleja —
los aparatos nuevos de VA aparecen como entidades sin reiniciar). La entidad
sabe de su aparato todo lo que VA reporta: estado, título, posición, volumen y
qué soporta (pausa, seek, volumen) → las features de HA salen de ahí.

## Instalación

### Repo personalizado (recomendado)

En HA 2026.x, **Ajustes → Dispositivos y servicios → Añadir integración →
⋮ → Añadir repositorio personalizado** (o por websocket
`marketplace/repositories/add`) con la URL de este repo. Luego buscar
«Video Assistant» en la tienda e instalar.

### A mano

Copiar `custom_components/video_assistant/` dentro del `config/` de HA y
reiniciar HA.

## Configuración

**Ajustes → Dispositivos y servicios → Añadir integración → Video Assistant**:

| Campo | Qué poner |
|---|---|
| URL | La del servidor VA, p. ej. `http://192.168.1.100:8099` |
| Token | Un token de API de VA (`vat_...`): VA → Ajustes → Tokens de API |

## Nombres para la voz

Un aparato con pantalla es dos cosas a la vez: altavoz (MA) y pantalla (VA).
La intent resuelve «en el X» **por nombre**, y dos entidades válidas con el
mismo nombre hacen fallar la intent por ambigüedad. Recomendación canónica:
nombrar por **rol**:

- entidades de VA → «Pantalla Despacho», «Pantalla Comedor»…
- entidades de MA → «Altavoz Despacho», «Altavoz Habitación»…

Y desexponer a Assist los `media_player` crudos del ESPHome (los speakers):
para eso está esta integración.

## Documentación

- [`docs/architecture.md`](docs/architecture.md) — el `media_id` `va:*`, el
  anti-bucle del descubrimiento, rarezas verificadas de HA 2026.x y puesta en
  marcha completa.

## Licencia

MIT (por confirmar con el servidor).
