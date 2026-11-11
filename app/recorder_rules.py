"""Diagnosis rules that use NVR/DVR channel status."""

from .recorders import BAD_STATES, STATES


def _f(severity, title, cause, steps):
    return {"severity": severity, "title": title, "cause": cause, "steps": steps, "actions": []}


ANALOG_STEPS = [
    "Check the coax cable and both BNC connectors (loose, corroded or wet connectors are the most common cause "
    "outdoors).",
    "Check the camera's power supply: most analog cameras use a separate 12 V adapter or a shared power box. "
    "Measure it or swap it with a known-good one.",
    "Plug a working camera into the same DVR channel (or this camera into another channel) to find out whether "
    "the camera or the cable is faulty.",
    "If the camera has power and the cable is good, the camera itself is faulty and needs replacing.",
]


def channel_check(device: dict, facts) -> dict:
    """The 'check' result for an analog camera, read from its DVR's channel list."""
    from .checks import ERROR, FAIL, OK, result

    dvr, ch_text = device.get("uplink_switch") or "", device.get("uplink_port") or ""
    label = "Video signal (from the DVR)"
    if not dvr or not ch_text:
        return result("channel", label, ERROR, "This analog camera is not linked to a DVR channel yet.",
                      "set 'Plugged into' to the DVR and the channel number")
    rec = facts.recorders.get(dvr) if facts else None
    if not rec:
        return result("channel", label, ERROR, f"No channel data from {dvr} yet.", "recorder not read yet")
    if not rec["fresh"]:
        err = rec["snapshot"].get("error") or "no recent data"
        return result("channel", label, ERROR, f"Cannot read {dvr}'s channel status right now.", err)
    ch = facts.channel(dvr, ch_text)
    if ch is None:
        return result("channel", label, ERROR, f"{dvr} has no channel {ch_text}.", "channel not found")
    tech = f"{dvr} channel {ch['id']}: {ch.get('detail') or ch['state']}"
    if ch["state"] == "ok":
        return result("channel", label, OK, f"{dvr} is receiving video on channel {ch['id']}.", tech,
                      channel_state="ok")
    return result("channel", label, FAIL, f"{dvr} reports: {STATES.get(ch['state'], ch['state'])} on channel "
                  f"{ch['id']}.", tech, channel_state=ch["state"])


def diagnose_analog(device: dict, results: list[dict], ctx) -> list[dict]:
    name = device["name"]
    dvr = device.get("uplink_switch") or "the DVR"
    r = next((x for x in results if x["check"] == "channel"), None)
    if ctx.upstream_down(name):
        from .diagnosis import _unreachable
        return [_unreachable(device, ctx)]
    if r is None or r["state"] == "error":
        return [_f("warning", "Video status unknown", r["message"] if r else "No channel data.",
                   [f"Make sure {dvr} has a login linked and can be read (open its page and press "
                    f"\"Read recorder now\").", "Check the DVR name and channel number on this camera's Edit page."])]
    if r["state"] == "ok":
        return [_f("ok", "Everything is working", f"{dvr} is receiving video from this camera.", [])]
    return [_f("down", f"No video from {name}",
               f"{dvr} gets no video signal on channel {device.get('uplink_port')}. For an analog camera this "
               f"almost always means a cable, connector or power problem, not a network problem.", ANALOG_STEPS)]


def recorder_findings(device: dict, facts) -> list[dict]:
    """For an NVR/DVR: summarise its channels that have no video."""
    rec = facts.recorders.get(device["name"]) if facts else None
    if not rec:
        return []
    if not rec["fresh"]:
        return [_f("info", "Could not read the recorder's channels",
                   f"{rec['snapshot'].get('error') or 'No recent data.'} Channel problems (no video, camera login "
                   f"failed) cannot be seen until it can be read again.",
                   ["Check the recorder's login in Logins and its web port on the Edit page."])]
    bad = [c for c in rec["snapshot"]["data"].get("channels", []) if c["state"] in BAD_STATES]
    if not bad:
        return []
    listed = ", ".join(f"{'D' if c['kind'] == 'ip' else 'CH'}{c['id']}{' ' + c['name'] if c['name'] else ''} "
                       f"({STATES[c['state']].lower()})" for c in bad[:8])
    more = f" and {len(bad) - 8} more" if len(bad) > 8 else ""
    return [_f("warning", f"{len(bad)} channel(s) not recording",
               f"{device['name']} is working, but these channels get no video: {listed}{more}. Those cameras "
               f"are not being recorded.",
               ["Open each affected camera's page in this tool to see why.",
                "The channel table below shows the recorder's own reason for each channel."])]


def ip_camera_findings(device: dict, facts, reachable: bool) -> list[dict]:
    """For an IP camera: what does the recorder that records it say?"""
    entries = facts.channel_by_ip.get(device["ip"].strip(), []) if facts else []
    out = []
    for rname, ch in entries:
        state = ch["state"]
        if state not in BAD_STATES:
            continue
        where = f"{rname} channel {ch['id']}"
        if not reachable:
            out.append(_f("info", f"{rname} has no video from it either",
                          f"{where} also shows: {STATES[state].lower()}.", []))
        elif state == "login_failed":
            out.append(_f(
                "warning", f"{rname} cannot log in to this camera, so it is not recorded",
                f"The camera itself works, but {where} is using a username/password that the camera no longer "
                f"accepts. Usually the camera's password was changed, or the camera was reset to factory "
                f"settings and given a new password.",
                [f"On {rname}, open the camera list (Camera Management), edit channel {ch['id']} and enter the "
                 f"camera's current password.",
                 "Or set the camera's password back to the one the recorder uses.",
                 "Save the correct password in this tool's Logins so everyone knows it."]))
        elif state == "offline":
            out.append(_f(
                "warning", f"{rname} cannot reach this camera, so it is not recorded",
                f"This laptop can reach the camera, but {where} cannot. The IP address saved in the recorder for "
                f"this channel may be wrong, or the recorder is in a different VLAN that is not allowed to reach "
                f"the camera.",
                [f"On {rname}, check the IP address saved for channel {ch['id']} (it should be {device['ip']}).",
                 "If it is right, ask whoever manages the switches whether the recorder's VLAN can reach the "
                 "camera's VLAN."]))
        else:
            out.append(_f(
                "warning", f"{rname} is not recording this camera",
                f"{where} reports: {STATES[state].lower()} ({ch.get('detail') or state}).",
                ["Reboot the camera.", f"On {rname}, check channel {ch['id']}'s stream settings."]))
    return out
