"""Application settings. Override with environment variables if needed."""

import os
from pathlib import Path

APP_NAME = "PKFZ Network Monitor"

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("PKFZ_DATA_DIR", BASE_DIR / "data"))
DB_PATH = DATA_DIR / "monitor.db"

# Bound to localhost only: the app holds device passwords and must never be
# reachable from the rest of the network.
HOST = "127.0.0.1"
PORT = int(os.environ.get("PKFZ_PORT", "8470"))

DEFAULT_CHECK_INTERVAL = 60  # seconds between automatic check rounds
MIN_CHECK_INTERVAL = 15
MAX_PARALLEL_CHECKS = 32
HISTORY_KEEP_PER_DEVICE = 500

DEVICE_TYPES = {
    "core_switch": "Core switch",
    "distribution_switch": "Distribution switch",
    "access_switch": "Access switch",
    "switch": "Switch",
    "ip_camera": "IP camera (CCTV)",
    "analog_camera": "Analog camera (on a DVR)",
    "nvr": "NVR (network video recorder)",
    "dvr": "DVR (analog video recorder)",
    "router": "Router / firewall",
    "wireless_bridge": "Wireless bridge",
    "server": "Server / PC",
    "other": "Other",
}

SWITCH_TYPES = {"core_switch", "distribution_switch", "access_switch", "switch"}
VIDEO_TYPES = {"ip_camera", "nvr", "dvr"}
RECORDER_TYPES = {"nvr", "dvr"}
# Devices other devices can be "plugged into": switches, and recorders (for analog cameras).
PARENT_TYPES = SWITCH_TYPES | RECORDER_TYPES | {"router", "wireless_bridge"}

# Sensible default checks for each device type (ping, ssh, http, rtsp).
DEFAULT_CHECKS = {
    "core_switch": (1, 1, 0, 0),
    "distribution_switch": (1, 1, 0, 0),
    "access_switch": (1, 1, 0, 0),
    "switch": (1, 1, 0, 0),
    "ip_camera": (1, 0, 1, 1),
    "analog_camera": (0, 0, 0, 0),  # no IP: its status comes from the DVR channel
    "nvr": (1, 0, 1, 1),
    "dvr": (1, 0, 1, 1),
    "router": (1, 1, 1, 0),
    "wireless_bridge": (1, 0, 1, 0),
    "server": (1, 0, 0, 0),
    "other": (1, 0, 0, 0),
}
