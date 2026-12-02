"""Buttons: run a program, stop everything."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SprinklerConfigEntry
from .core.models import QueueMode
from .entity import SprinklerEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: SprinklerConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    m = entry.runtime_data
    add([StopButton(m), *(RunProgramButton(m, p) for p in m.programs)])


class StopButton(SprinklerEntity, ButtonEntity):
    _attr_translation_key = "stop_all"

    def __init__(self, manager) -> None:
        super().__init__(manager, "stop_all")

    async def async_press(self) -> None:
        await self.manager.async_stop_runs()


class RunProgramButton(SprinklerEntity, ButtonEntity):
    _attr_translation_key = "run_program"

    def __init__(self, manager, program_id: str) -> None:
        super().__init__(manager, f"program_{program_id}_run")
        self.program_id = program_id
        self._attr_translation_placeholders = {"name": manager.programs[program_id].name}

    async def async_press(self) -> None:
        await self.manager.async_run_program(self.program_id, QueueMode.APPEND)
