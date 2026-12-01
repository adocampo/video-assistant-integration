"""Cliente HTTP asíncrono de la API de Video Assistant.

Todos los /api/* van con el token de API (`Authorization: Bearer vat_...`);
/health es el único que no pide nada. Los errores se traducen a tres tipos
para que llamador y config flow distingan «caído» de «token malo».
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

import aiohttp

TIMEOUT_DEFAULT = 30
TIMEOUT_SEARCH = 45   # Plex en frío tarda (el script viejo usaba 45 s)


class VAError(Exception):
    """El servidor respondió mal; el mensaje es legible para el usuario."""


class VAUnavailable(VAError):
    """El servidor no respondió (red caída, VA parado)."""


class VAAuthError(VAError):
    """Token ausente o rechazado (401/403)."""


class VAClient:
    def __init__(self, session: aiohttp.ClientSession, url: str, token: str) -> None:
        self._session = session
        self._url = url.rstrip("/")
        self._token = token.strip()

    # --- transporte ---

    async def _request(self, method: str, path: str, *, params: dict | None = None,
                       json_body: dict | None = None,
                       timeout: int = TIMEOUT_DEFAULT) -> Any:
        headers = {"Authorization": f"Bearer {self._token}"}
        try:
            async with self._session.request(
                method,
                f"{self._url}{path}",
                params=params,
                json=json_body,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                if resp.status in (401, 403):
                    raise VAAuthError("el token de API fue rechazado")
                if resp.status >= 400:
                    detail = ""
                    try:
                        body = await resp.json()
                        if isinstance(body, dict):
                            detail = str(body.get("detail") or body)
                    except (aiohttp.ClientError, ValueError):
                        detail = (await resp.text())[:200]
                    raise VAError(detail or f"HTTP {resp.status}")
                return await resp.json()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise VAUnavailable(f"Video Assistant no responde en {self._url}") from err

    # --- salud y catálogo ---

    async def health(self) -> dict:
        """GET /health sin auth: sirve para validar la URL en el config flow."""
        try:
            async with self._session.get(
                f"{self._url}/health",
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status >= 400:
                    raise VAError(f"HTTP {resp.status}")
                data = await resp.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise VAUnavailable(f"Video Assistant no responde en {self._url}") from err
        if not isinstance(data, dict) or "ok" not in data:
            raise VAError("la URL no es un servidor Video Assistant")
        return data

    async def players(self) -> list[dict]:
        return await self._request("GET", "/api/players")

    async def now(self) -> list[dict]:
        """Reproductores + estado vivo (título, posición, volumen…)."""
        return await self._request("GET", "/api/play/now")

    async def search(self, query: str) -> list[dict]:
        data = await self._request("GET", "/api/search", params={"q": query},
                                   timeout=TIMEOUT_SEARCH)
        return data.get("items", []) if isinstance(data, dict) else []

    async def watch_list(self) -> list[dict]:
        """Entradas de «Seguir viendo» (lo quedado a medias, por usuario)."""
        data = await self._request("GET", "/api/watch/resume")
        return data.get("items", []) if isinstance(data, dict) else []

    async def tv_channels(self, query: str = "") -> list[dict]:
        """Canales IPTV que casan con el nombre dicho por el usuario."""
        data = await self._request("GET", "/api/tv/channels",
                                   params={"q": query})
        return data.get("items", []) if isinstance(data, dict) else []

    async def tv_channels_full(self, query: str = "") -> dict:
        """Lo mismo, pero con la ficha completa: los items y las categorías
        (`groups`) que hay en las fuentes, para poder decir «no hay tal
        categoría; las que hay son estas»."""
        data = await self._request("GET", "/api/tv/channels",
                                   params={"q": query})
        return data if isinstance(data, dict) else {"items": [], "groups": []}

    async def image(self, lib_id: int, path: str) -> tuple[bytes, str]:
        """Póster vía el proxy de VA (el token Plex nunca sale de aquí)."""
        try:
            async with self._session.get(
                f"{self._url}/api/plex/image/{lib_id}",
                params={"path": path},
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=aiohttp.ClientTimeout(total=TIMEOUT_DEFAULT),
            ) as resp:
                if resp.status >= 400:
                    raise VAError(f"imagen: HTTP {resp.status}")
                return await resp.read(), resp.content_type or "image/jpeg"
        except (aiohttp.ClientError, TimeoutError) as err:
            raise VAUnavailable(f"Video Assistant no responde en {self._url}") from err

    # --- reproducción ---

    async def play(self, player_id: int, target: dict, *, audio: str = "",
                   subs: str = "", start: int = 0) -> dict:
        return await self._request("POST", "/api/play", json_body={
            "player_id": player_id, "target": target,
            "audio": audio, "subs": subs, "start": start,
        })

    async def stop(self, player_id: int) -> dict:
        return await self._request("POST", "/api/play/stop",
                                   json_body={"player_id": player_id})

    async def pause(self, player_id: int) -> dict:
        return await self._request("POST", "/api/play/pause",
                                   json_body={"player_id": player_id})

    async def resume(self, player_id: int) -> dict:
        return await self._request("POST", "/api/play/resume",
                                   json_body={"player_id": player_id})

    async def seek(self, player_id: int, position: int) -> dict:
        return await self._request("POST", "/api/play/seek",
                                   json_body={"player_id": player_id,
                                              "position": int(position)})

    async def volume(self, player_id: int, level: float) -> dict:
        return await self._request("POST", "/api/play/volume",
                                   json_body={"player_id": player_id,
                                              "level": float(level)})
