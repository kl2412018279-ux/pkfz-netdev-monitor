import pytest

from app import huawei
from app.netutil import normalize_mac, normalize_port
from tests.fake_huawei import ARP, INTERFACES, LLDP, MAC, POE, PORT_VLAN, VERSION, FakeSwitch


def test_normalizers():
    assert normalize_mac("4419-b6aa-bbcc") == "44:19:B6:AA:BB:CC"
    assert normalize_mac("44-19-B6-AA-BB-CC") == "44:19:B6:AA:BB:CC"
    assert normalize_mac("nonsense") == ""
    assert normalize_port("GigabitEthernet0/0/7") == "GE0/0/7"
    assert normalize_port("ge0/0/7") == "GE0/0/7"
    assert normalize_port("XGigabitEthernet0/1/1") == "XGE0/1/1"
    assert normalize_port("Ethernet0/0/3") == "Eth0/0/3"
    assert normalize_port("Eth-Trunk1") == "Eth-Trunk1"


def test_parse_version():
    v = huawei.parse_version(VERSION)
    assert v["model"] == "S5328C-PWR-EI"
    assert v["uptime"].startswith("0 week, 41 days")
    assert "V200R005" in v["software"]


def test_parse_interfaces():
    p = huawei.parse_interface_brief(INTERFACES)
    assert p["GE0/0/1"]["phy"] == "up" and not p["GE0/0/1"]["admin_down"]
    assert p["GE0/0/2"]["admin_down"] and p["GE0/0/2"]["phy"] == "down"
    assert p["GE0/0/3"]["phy"] == "down" and not p["GE0/0/3"]["admin_down"]
    assert p["GE0/0/4"]["in_errors"] == 2051
    assert "NULL0" in p and "Vlanif20" in p  # filtered out later in build_snapshot


def test_parse_tables():
    vl = huawei.parse_port_vlan(PORT_VLAN)
    assert vl["GE0/0/4"] == {"link_type": "access", "pvid": "30", "trunk_vlans": ""}
    assert vl["GE0/0/24"]["link_type"] == "trunk" and vl["GE0/0/24"]["trunk_vlans"] == "1 20-21"
    macs = huawei.parse_mac_table(MAC)
    assert {"mac": "44:19:B6:AA:00:04", "vlan": "30", "port": "GE0/0/4", "type": "dynamic"} in macs
    arp = huawei.parse_arp(ARP)
    assert [a["ip"] for a in arp] == ["10.10.20.1", "10.10.20.101"]
    assert arp[1]["mac"] == "44:19:B6:AA:00:01" and arp[1]["interface"] == "GE0/0/1"
    supported, poe = huawei.parse_poe(POE)
    assert supported and poe["GE0/0/3"] == {"power": "off", "status": "Detecting"}
    assert huawei.parse_poe("Error: Unrecognized command found at '^' position.") == (False, {})
    lldp = huawei.parse_lldp_brief(LLDP)
    assert lldp == [{"port": "GE0/0/24", "neighbor": "CORE-SW-01", "neighbor_port": "GE0/0/1"}]


def test_collect_over_ssh_with_paging_and_password_prompt():
    with FakeSwitch() as sw:
        snap, raw = huawei.collect("127.0.0.1", sw.port, "admin", "Huawei@123")
    assert snap["sysname"] == "ACC-SW-01"
    assert set(snap["ports"]) == {"GE0/0/1", "GE0/0/2", "GE0/0/3", "GE0/0/4", "GE0/0/24"}
    assert snap["ports"]["GE0/0/4"]["macs"] == [{"mac": "44:19:B6:AA:00:04", "vlan": "30"}]
    assert snap["ports"]["GE0/0/24"]["lldp"]["neighbor"] == "CORE-SW-01"
    assert snap["poe_supported"]
    assert "More" not in raw["interfaces"] and "\x1b" not in raw["interfaces"]
    assert raw["interfaces"].count("GigabitEthernet") == 5
    assert "N" in sw.commands  # declined the password-change prompt
    assert not any(c.startswith(("system-view", "interface")) for c in sw.commands)  # read-only


def test_wrong_password():
    with FakeSwitch() as sw, pytest.raises(huawei.HuaweiAuthError):
        huawei.collect("127.0.0.1", sw.port, "admin", "wrong")


def test_apply_steps_and_rollback():
    with FakeSwitch() as sw:
        out = huawei.apply_steps("127.0.0.1", sw.port, "admin", "Huawei@123",
                                 [(["system-view", "interface GigabitEthernet0/0/1", "shutdown"], 0),
                                  (["undo shutdown", "return"], 0)])
    assert "[ACC-SW-01-GigabitEthernet0/0/1] undo shutdown" in out
    typed = [c for c in sw.commands if c != "quit"]  # the closing "quit" may or may not have arrived yet
    assert typed[-5:] == ["system-view", "interface GigabitEthernet0/0/1", "shutdown", "undo shutdown", "return"]

    with FakeSwitch(reject={"undo poe enable"}) as sw:
        with pytest.raises(huawei.HuaweiError) as exc:
            huawei.apply_steps("127.0.0.1", sw.port, "admin", "Huawei@123",
                               [(["system-view", "interface GigabitEthernet0/0/1", "undo poe enable"], 0),
                                (["poe enable", "return"], 0)],
                               rollback=["system-view", "interface GigabitEthernet0/0/1", "poe enable", "return"])
    assert "rejected the command 'undo poe enable'" in str(exc.value)
    typed = [c for c in sw.commands if c != "quit"]
    assert typed[-4:] == ["system-view", "interface GigabitEthernet0/0/1", "poe enable", "return"]


def test_newer_vrp_port_names_and_link_types():
    # S5731 / S5735 style (VRP V200R019+): 1/0/x numbering, 10GE uplinks, dynamic link types
    brief = """Interface                     PHY      Protocol  InUti OutUti   inErrors  outErrors
GigabitEthernet1/0/1          up       up        0.01%  0.02%          0          0
XGigabitEthernet0/0/3         up       up        2.10%  1.90%          0          0
25GE1/0/1                     down     down         0%     0%          0          0"""
    ports = huawei.parse_interface_brief(brief)
    assert set(ports) == {"GE1/0/1", "XGE0/0/3", "25GE1/0/1"}
    vlan = """Port                    Link Type    PVID  Trunk VLAN List
-------------------------------------------------------------------------------
GigabitEthernet0/0/1    desirable    101   1-4094
GigabitEthernet1/0/2    auto         1     1-4094
XGigabitEthernet0/0/1   default      1     1"""
    v = huawei.parse_port_vlan(vlan)
    assert v["GE0/0/1"]["link_type"] == "desirable" and v["GE1/0/2"]["link_type"] == "auto"
    assert v["XGE0/0/1"]["link_type"] == "default"
    assert normalize_port("XGi0/0/1") == "XGE0/0/1" and normalize_port("Gi 0/0/1") == "GE0/0/1"
