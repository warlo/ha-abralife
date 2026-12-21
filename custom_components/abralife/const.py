"""Constants for the Abra integration."""

from __future__ import annotations

import logging
from typing import Final

DOMAIN: Final = "abralife"
LOGGER = logging.getLogger(__package__)

MANUFACTURER: Final = "Abra"

CONF_REFRESH_TOKEN: Final = "refresh_token"
CONF_ALLOW_CONTROL: Final = "allow_control"
CONF_CODE: Final = "code"

DEFAULT_SCAN_INTERVAL: Final = 60  # seconds
MIN_SCAN_INTERVAL: Final = 30
MAX_SCAN_INTERVAL: Final = 3600
DEFAULT_ALLOW_CONTROL: Final = False

# After a command, poll again after these delays (seconds) so Home Assistant
# picks up the device's confirmed state.
COMMAND_REFRESH_DELAYS: Final = (5, 20, 60)
# Show a commanded value for up to this long (seconds) while waiting for the
# device to confirm it. Battery devices can take a while to wake up.
COMMAND_PENDING_TIMEOUT: Final = 120
