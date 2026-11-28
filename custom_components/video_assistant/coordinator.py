"""Coodinador de datos: la lista de reproductores con su estado vivo.

/api/play/now devuelve en una sola llamada los players de VA (incluidos los
descubiertos desde HA) con estado, título, posición y volumen: con eso la
entidad no necesita ningún otro sensor.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntryAuthFailed, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import VAClient, VAAuthError, VAError
from .const import DOMAIN, POLL_SECONDS

_LOGGER = logging.getLogger(__name__)


class VACoordinator(DataUpdateCoordinator[list[dict]]):
    def __init__(self, hass: HomeAssistant, client: VAClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=POLL_SECONDS),
        )
        self.client = client

    async def _async_update_data(self) -> list[dict]:
        try:
            return await self.client.now()
        except VAAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except VAError as err:
            raise UpdateFailed(str(err)) from err
