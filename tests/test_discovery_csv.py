from app import csvio, discovery, repo
from app.vault import vault


def test_parse_windows_arp():
    out = """
Interface: 10.10.20.5 --- 0x7
  Internet Address      Physical Address      Type
  10.10.20.1            00-e0-fc-12-34-56     dynamic
  10.10.20.101          44-19-b6-aa-bb-cc     dynamic
  10.10.20.255          ff-ff-ff-ff-ff-ff     static
"""
    table = discovery.parse_arp_table(out)
    assert table == {"10.10.20.1": "00:E0:FC:12:34:56", "10.10.20.101": "44:19:B6:AA:BB:CC"}
    assert discovery.mac_vendor(table["10.10.20.1"]) == "Huawei"
    assert discovery.mac_vendor(table["10.10.20.101"]) == "Hikvision"


def test_parse_linux_ip_neigh():
    out = "10.0.0.1 dev eth0 lladdr 3c:ef:8c:01:02:03 REACHABLE\n10.0.0.7 dev eth0 FAILED\n"
    assert discovery.parse_arp_table(out) == {"10.0.0.1": "3C:EF:8C:01:02:03"}


def test_guess_type():
    assert discovery.guess_type([80, 554], "", "", "") == "ip_camera"
    assert discovery.guess_type([80], "Hikvision", "NVR login", "") == "nvr"
    assert discovery.guess_type([22], "", "", "") == "switch"
    assert discovery.guess_type([80, 443], "Huawei", "", "") == "switch"
    assert discovery.guess_type([80], "", "", "") == "other"


def test_network_size_limit():
    import pytest
    with pytest.raises(ValueError):
        discovery.parse_network("10.0.0.0/16")
    assert discovery.parse_network("10.0.0.7/24").num_addresses == 256


def test_csv_round_trip():
    vault.initialize("master-pass")
    repo.save_credential("Cameras", "admin", vault.encrypt("x"), "")
    report = csvio.import_csv(csvio.template_csv())
    assert report["added"] == 3
    assert any("Huawei switches" in e for e in report["errors"])  # profile not created yet
    cam = repo.get_device_by_name("CAM-01")
    assert cam["credential_name"] == "Cameras"
    assert cam["check_rtsp"] == 1 and cam["check_ssh"] == 0  # type defaults applied
    assert cam["uplink_switch"] == "ACC-SW-01"

    again = csvio.import_csv("﻿name,ip,device_type,check_rtsp\nCAM-01,192.168.20.200,ip_camera,no\n")
    assert again == {"added": 0, "updated": 1, "errors": []}
    cam = repo.get_device_by_name("CAM-01")
    assert cam["ip"] == "192.168.20.200" and cam["check_rtsp"] == 0
    assert cam["location"] == "Gate A pole 1"  # untouched fields kept
    assert "CAM-01" in csvio.export_csv()


def test_csv_bad_rows():
    report = csvio.import_csv("name,ip,device_type\nX,,ip_camera\nY,1.2.3.4,toaster\n")
    assert report["added"] == 0
    assert len(report["errors"]) == 2
