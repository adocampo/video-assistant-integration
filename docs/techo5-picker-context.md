# Contexto — picker techo5: el disparador desde HA

> Para el agente de este repo. Escrito 2026-11-28 desde el lado techo5, con el
> lado del aparato **ya implementado y testeado**. Plan original completo:
> techo5 `docs/video-search-pick-plan.md` (rama `video-search-pick`).

## El problema que resuelve

Hoy `async_search_media` (media_player.py) devuelve hasta
`MAX_SEARCH_RESULTS = 15` candidatos y el LLM (Mephisto) elige uno a ciegas y
lo lanza. Con varios candidatos plausibles («busca Dune en el panel» → Dune
(2021), Dune: Parte dos, Dune: Prophecy…) la elección es una moneda al aire.

La solución: una **tool nueva** que manda la lista a la pantalla del aparato;
el usuario **toca** una fila y el aparato se la devuelve a VA — HA no vuelve a
participar en la elección.

## Lo que aporta techo5 (hecho)

Rama `video-search-pick` del fork (sobre upstream v1.6.55, commit `195fd174`):
cada Show con la feature activada expone una acción ESPHome nueva:

- **`esphome.<dev>_show_pick`**, argumento `q` (string). Declara respuesta:
  hay que llamarla con `return_response=True` (HA la rechaza en acciones que
  no la declaran; esta sí). Responde `{"results": "N"}` con el número de
  candidatos puestos en pantalla.
- El aparato busca en VA, muestra la lista (póster + título + año/`SxxExx`) y
  espera: toque → `POST /api/play` a VA por su cuenta → VA lanza por el
  `play_video` de siempre. × la cierra; 75 s sin tocar también.
- **Errores de la acción** (para que la voz los diga): el picker está apagado
  en el aparato · los vídeos están apagados · VA no está configurado en el
  aparato · el servidor VA no responde · no se dijo nada que buscar.
- La acción **solo existe en los Show** (Show 5/8). Spot y Dot no la ofrecen:
  «servicio no encontrado» es señal de que esa pantalla no admite picker.
- Requisitos del lado aparato (página setup → Screen → Video → Video
  Assistant): URL de VA, token, `player_id`, y *Play videos* encendido.

## Lo que le toca hacer a la integración (la lista)

1. **Tool `video_assistant__pick`** en `llm.py`, junto a `StopTool` /
   `ContinueTool` / `SeekTool` (registro en la lista de `async_get_tools`,
   ~línea 400):
   - Args: `query` (obligatorio) y la pantalla igual que las demás tools
     (`_pick_player` ya resuelve la entidad por nombre del contexto o args; la
     entidad lleva `va_player_id` en attributes).
   - De la entidad al servicio: el player de VA correspondiente lleva en su
     config `play_service: esphome.panel_play_video`; el servicio del picker
     es el mismo prefijo con sufijo `_show_pick`. La rama VA de este proyecto
     está publicando **`pick_service`/`supports_pick`** en el JSON de players
     (ver `video-assistant/docs/techo5-picker-context.md`) — úsalo si está,
     deriva de `play_service` como fallback.
   - Llamada:

     ```python
     resp = await hass.services.async_call(
         "esphome", f"{obj_id}_show_pick", {"q": query},
         blocking=True, return_response=True,
     )
     ```

   - `ToolResult` de éxito con el número (`resp["results"]`) y una instrucción
     para la voz: «N resultados en la pantalla de «Panel», el usuario elegirá
     con el dedo». Con `success: False` + error cuando la acción falle (el
     modelo entonces puede elegir él como hoy, o decir por qué no).
2. **Cuándo usarla** — va en la `description` de la tool para que Mephisto la
   elija bien: cuando la búsqueda tiene **varios candidatos plausibles** y el
   usuario no ha concretado cuál. Con uno claro, `play_media` directo como
   siempre (el picker no debe aparecer nunca para un único resultado).
3. **No tocar `HassMediaSearchAndPlay` ni `async_search_media`**: el disparador
   del picker es la tool (decidido así en el plan; el intent nativo elige el
   primero y sigue sirviendo para el caso claro).
4. **e2e con Mephisto** (agente `conversation.mephisto_*` sobre HA
   192.168.1.100:8123, Panel = `media_player.techo5_panel_087f22`):
   - «busca Dune en el panel» → tool → lista en el Panel → toque → reproduce.
   - «pon una peli de monstruos en el salón» con varios candidatos → lo mismo.
   - Sin tocar nada, a los ~75 s la lista se cierra y no suena nada.
   - Probar también el camino de error: picker apagado en el aparato → la voz
     debe decirlo, no quedarse muda.

## Referencias

- Plan completo (lado techo5): techo5 `docs/video-search-pick-plan.md`.
- Doc de usuario: techo5 `docs/video.md` → «Choosing a search by touch».
- Implementación: techo5 rama `video-search-pick`, commit `195fd174`
  (`echod/internal/feature/vapick/`).
- Lado servidor VA: `video-assistant/docs/techo5-picker-context.md`.
