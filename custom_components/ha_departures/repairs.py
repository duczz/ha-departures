"""Repairs for Public Transport Departures."""

from typing import Any

import voluptuous as vol
from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import CONF_API_ROUTE_ID, CONF_LINES


class RenamedLineRepairFlow(RepairsFlow):
    """Let the user confirm the new route ID of a renamed line.

    The stored route ID stays, the confirmed one is saved next to it. The
    sensors therefore keep their unique IDs, names and history.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of the fix flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Show the possible routes and save the chosen one."""
        data = self.data or {}
        entry = self.hass.config_entries.async_get_entry(str(data.get("entry_id")))

        if entry is None or entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="hub_not_loaded")

        def is_line(line: dict[str, Any]) -> bool:
            return line.get("route_id") == data.get("route_id") and line.get(
                "direction_id"
            ) == data.get("direction_id")

        lines = entry.options.get(CONF_LINES, [])
        line = next(filter(is_line, lines), None)
        coordinator = entry.runtime_data.coordinator
        candidates = coordinator.renamed_candidates.get(self.issue_id)

        if line is None or not candidates:
            return self.async_abort(reason="no_candidates")

        if user_input is not None and user_input[CONF_API_ROUTE_ID] in candidates:
            # The update listener reloads the hub
            self.hass.config_entries.async_update_entry(
                entry,
                options={
                    **entry.options,
                    CONF_LINES: [
                        {**x, CONF_API_ROUTE_ID: user_input[CONF_API_ROUTE_ID]}
                        if is_line(x)
                        else x
                        for x in lines
                    ],
                },
            )

            return self.async_create_entry(data={})

        name = line.get("route_short_name", "?")

        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_API_ROUTE_ID): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(
                                    value=route_id,
                                    label=f"{name} - {head_sign} ({route_id})",
                                )
                                for route_id, head_sign in candidates.items()
                            ],
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            description_placeholders={
                "hub": entry.title,
                "line": name,
                "destination": line.get("head_sign", "?"),
                "route_id": str(line.get("route_id")),
            },
        )


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create the flow to fix an issue."""
    return RenamedLineRepairFlow()
