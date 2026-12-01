"""Video Assistant: la capa de vídeo sobre Home Assistant, estilo Music Assistant.

Una entrada de config = un servidor VA. Cada reproductor que VA conoce (los
descubre de HA o se crearon a mano) recibe su entidad media_player con
búsqueda por voz: «pon la película X en el panel» → HassMediaSearchAndPlay →
async_search_media (VA /api/search) → play_media → VA /api/play, que decide
directo vs proxy y lanza en el aparato.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging

from homeassistant.config_entries import ConfigEntry, ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import VAClient, VAAuthError, VAError
from .const import CONF_TOKEN, CONF_URL, DOMAIN
from .coordinator import VACoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.MEDIA_PLAYER]

type VAConfigEntry = ConfigEntry[VAData]


@dataclass
class VAData:
    client: VAClient
    coordinator: VACoordinator


async def async_setup_entry(hass: HomeAssistant, entry: VAConfigEntry) -> bool:
    client = VAClient(async_get_clientsession(hass), entry.data[CONF_URL],
                      entry.data[CONF_TOKEN])
    try:
        await client.players()
    except VAAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except VAError as err:
        raise ConfigEntryNotReady(str(err)) from err

    coordinator = VACoordinator(hass, client)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = VAData(client=client, coordinator=coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: VAConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
