"""Small helpers for MAC addresses and switch port names."""

import re


def normalize_mac(text: str | None) -> str:
    """Any MAC format (4419-b6aa-bbcc, 44-19-B6-.., 4419.b6aa.bbcc) -> 44:19:B6:AA:BB:CC, or '' if invalid."""
    hexes = re.sub(r"[^0-9A-Fa-f]", "", text or "")
    if len(hexes) != 12:
        return ""
    return ":".join(hexes[i:i + 2] for i in range(0, 12, 2)).upper()


_PORT_PREFIXES = [
    (re.compile(r"^(?:xgigabitethernet|xge|xgi)(?=\d)", re.I), "XGE"),
    (re.compile(r"^(?:gigabitethernet|ge|gi|g)(?=\d)", re.I), "GE"),
    (re.compile(r"^(?:ethernet|eth)(?=\d)", re.I), "Eth"),
    (re.compile(r"^(?:eth-trunk)(?=\d)", re.I), "Eth-Trunk"),
]


def normalize_port(name: str | None) -> str:
    """GigabitEthernet0/0/7, ge0/0/7, G0/0/7 -> GE0/0/7 (the short form Huawei shows in tables)."""
    name = re.sub(r"\s+", "", name or "")
    for pattern, short in _PORT_PREFIXES:
        if pattern.match(name):
            return pattern.sub(short, name, count=1)
    return name
