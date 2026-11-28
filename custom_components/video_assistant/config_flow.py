"""Config flow: URL del servidor VA + token de API (vat_...)."""
from __future__ import annotations

import hashlib
import logging

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .client import VAClient, VAAuthError, VAError
from .const import CONF_TOKEN, CONF_URL, DOMAIN

_LOGGER = logging.getLogger(__name__)

DEFAULT_URL = "http://192.168.1.100:8099"


async def validate_connection(hass, url: str, token: str) -> None:
    """Levanta VAError/VAAuthError/VAUnavailable con mensajes legibles."""
    client = VAClient(async_create_clientsession(hass), url, token)
    await client.health()      # ¿es VA? ¿está vivo?
    await client.players()     # ¿el token vale?


class VAConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = user_input[CONF_URL].strip().rstrip("/")
            token = user_input[CONF_TOKEN].strip()
            try:
                await validate_connection(self.hass, url, token)
            except VAAuthError:
                errors["base"] = "invalid_auth"
            except VAError as err:
                # «no es VA» merece su propio mensaje en el formulario
                errors["base"] = (
                    "not_va" if "no es un servidor" in str(err) else "cannot_connect"
                )
            else:
                await self.async_set_unique_id(
                    hashlib.sha256(url.encode()).hexdigest()
                )
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Video Assistant",
                    data={CONF_URL: url, CONF_TOKEN: token},
                )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_URL,
                        default=(user_input or {}).get(CONF_URL, DEFAULT_URL),
                    ): str,
                    vol.Required(
                        CONF_TOKEN,
                        default=(user_input or {}).get(CONF_TOKEN, ""),
                    ): str,
                }
            ),
            errors=errors or None,
        )
