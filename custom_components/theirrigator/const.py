"""Constants for TheIrrigator."""

from homeassistant.const import Platform

DOMAIN = "theirrigator"
PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CALENDAR,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.VALVE,
]

CONF_ZONES = "zones"
CONF_PROGRAMS = "programs"
CONF_MASTERS = "masters"
CONF_SETTINGS = "settings"

CONF_GROUP_LIMITS = "group_limits"
CONF_MAX_PARALLEL = "max_parallel"
CONF_STATION_DELAY = "station_delay"
CONF_COMMAND_SPACING = "command_spacing"
CONF_CONFIRM_TIMEOUT = "confirm_timeout"

DEFAULT_COMMAND_SPACING = 300  # ms between two output commands (radio load)
DEFAULT_CONFIRM_TIMEOUT = 5  # s until an output must report its new state

EVENT_ZONE_STARTED = f"{DOMAIN}_zone_started"
EVENT_ZONE_FINISHED = f"{DOMAIN}_zone_finished"
EVENT_PROGRAM_STARTED = f"{DOMAIN}_program_started"
EVENT_OUTPUT_ERROR = f"{DOMAIN}_output_error"

SIGNAL_UPDATE = f"{DOMAIN}_update_{{}}"
STORAGE_VERSION = 1
