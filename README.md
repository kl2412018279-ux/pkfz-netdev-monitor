# PKFZ Network Monitor

A beginner-friendly tool for watching the network devices at Port Klang Free Zone: core and access
switches, CCTV cameras, NVRs and DVRs. It tells you in plain language **what is broken, why, and what to do**,
so you don't need to guess with ping, factory resets or vendor commands.

It runs on your own laptop, keeps all data on the laptop, and is only reachable from the laptop itself.

## What it does

- **Dashboard**: green/amber/red for every device, grouped under the switch it plugs into, refreshed live.
- **Health checks** every 60 seconds (adjustable):
  - **Ping**: is it on the network? Includes packet loss and slowness.
  - **SSH login**: can we log in with the saved username/password? (switches)
  - **Web page**: does the device's web interface open?
  - **Video stream (RTSP)**: is the camera/recorder actually serving video?
- **Reads the Huawei switches** (S5300 series) every 5 minutes using read-only `display` commands: port
  link, switched-off ports, VLAN per port, PoE power, cable error counters, MAC/ARP tables and LLDP neighbours.
- **Diagnosis in plain words**, using both the device checks and the switch data, for example:
  - *"Port GE0/0/2 on ACC-SW-01 is switched off"*: someone disabled the port.
  - *"No cable link on ACC-SW-01 port GE0/0/4"*: unplugged or damaged cable, or no power.
  - *"Wrong VLAN on the switch port"*: the camera should be in VLAN 20, but its port is in VLAN 30.
  - *"IP address conflict"*: another device took this IP, with that device's MAC address and switch port.
  - *"Its IP address changed to 192.168.1.64"*: the device was factory reset.
  - *"Cable errors on port GE0/0/5"*: a bad cable or connector.
  - *"Everything on switch ACC-SW-03 is unreachable"*: the switch is the problem, not 4 separate cameras.
  - *"On the network, but its software is not responding"*: frozen firmware. Power-cycle it.
- **Fixes that need your approval**: power-cycle a camera over PoE, restart a port, turn a switched-off
  port back on, or move a port back to the right VLAN. The tool shows what will happen and the exact switch
  commands, and runs them **only after you tick the confirmation box and approve**. Ports that lead to other
  switches are always blocked. Every fix is logged.
- **Email alerts** (e.g. via Gmail): sent only after a device fails several checks in a row, grouped by root
  cause, with recovery emails. If almost everything goes down at once, you get one email telling you to check
  the laptop's own network connection instead of 30 separate alerts.
- **Logins vault**: usernames and passwords stored **encrypted** with your master password. Devices that
  share a password share one profile. Every time a password is shown, it is recorded in the activity log.
- **Discovery**: scan a network range to find devices and their IP addresses, MAC addresses and vendors, and
  a guess of what each device is (like Zenmap, but guided). Add them with one click.
- **Import/export** the device list as a CSV spreadsheet (Excel).
- **Demo mode**: a simulated network with typical faults, to try everything at home.

Coming next: NVR/DVR channel status (for the analog cameras behind the DVR), and draw.io import/export.

## Install and run on Windows

1. Install **Python 3.11 or newer** from <https://www.python.org/downloads/>.
   During installation, tick **"Add python.exe to PATH"**.
2. Download this project (green **Code** button, then **Download ZIP**) and unzip it, e.g. to
   `C:\pkfz-netdev-monitor`.
3. Double-click **`run.bat`**. The first start installs what it needs (about a minute, needs internet).
4. Your browser opens at <http://127.0.0.1:8470>. Create your **master password**. Write it down: if you
   forget it, the saved passwords cannot be recovered.
5. Click **Load demo devices** to explore, or go straight to adding real devices.

Keep the black `run.bat` window open while monitoring; close it to stop.

### Adding the real network

1. **Logins**: create one profile per shared username/password (e.g. "Huawei switches", "Cameras").
2. Add devices in any of three ways:
   - **Discovery**: scan e.g. `10.10.20.0/24`, tick the devices found, and click Add.
   - **Import**: download the template, fill it in Excel, save as CSV, and upload it.
   - **Devices → Add device**: one at a time.
3. For each device, set **Plugged into switch** and the **port**. This is what lets the tool tell
   "the camera is broken" apart from "the switch is broken".
4. For each switch, set the vendor to **Huawei** (or leave it empty) and link its login. Open the switch's
   page and press **Read switch now** to check that its ports appear.
5. Fill in each device's **VLAN** and **MAC address** if you know them. The MAC is filled in automatically
   from the switch's ARP table when possible. These are what make wrong-VLAN and IP-conflict detection work.
6. Remove the demo devices in **Settings**.

### Email alerts (Gmail)

1. In the Gmail account that will send the alerts, turn on **2-Step Verification**, then create an
   **App Password** (search "App passwords" in your Google Account).
2. In the monitor, open **Alerts**. Enter the address(es) to alert, the sending Gmail address and the
   16-letter app password, tick **Send email alerts**, and save.
3. Press **Send test email**. If it fails, the page explains why (e.g. wrong app password, or the company
   network blocks outgoing email).

### If the switch data looks wrong

Huawei output differs slightly between firmware versions. Each switch page has a **Raw switch output**
section. If ports, VLANs or PoE are missing, copy that output so the parsers can be adjusted.

Your laptop must be connected to the PKFZ network (and able to reach the device VLANs) for the checks to
work. When it isn't, every device shows as down.

## Where data is stored

Everything is in the `data` folder next to `run.bat` (`monitor.db`). Back up that folder to keep your
inventory. The passwords inside it are encrypted and unreadable without the master password.

## For developers

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt      # Windows: .venv\Scripts\pip
.venv/bin/python -m pytest      # includes a fake Huawei SSH switch (tests/fake_huawei.py)
.venv/bin/python run.py
```

Project layout:

| Path | Purpose |
|---|---|
| `app/checks.py` | Ping, TCP port, SSH login, web page and RTSP checks |
| `app/diagnosis.py` | Rules that turn check results into plain-language causes and fixes |
| `app/monitor.py` | Background thread that checks every device on a timer |
| `app/vault.py` | Encrypted password vault (scrypt + Fernet) |
| `app/discovery.py` | Subnet scanner, MAC vendor lookup and device-type guessing |
| `app/huawei.py` | SSH session to Huawei VRP switches, output parsers, approved config changes |
| `app/switchdata.py` | Stores switch snapshots and combines them into one network view |
| `app/evidence.py` | Diagnosis rules that use switch data (VLAN, port, PoE, MAC/ARP) |
| `app/actions.py` | Fixes: planning, safety checks, running only after approval |
| `app/alerts.py` | Email alerts: thresholds, grouping, sending |
| `app/demo.py` | Simulated demo network |
| `app/csvio.py` | CSV import/export |
| `app/main.py` | Web pages and API |

Environment variables: `PKFZ_PORT` (default 8470) and `PKFZ_DATA_DIR` (default `./data`).
Extra MAC vendor prefixes can be added in `data/oui_custom.csv` as `AA:BB:CC,Vendor` lines.

Note: `paramiko` is pinned below version 4 because version 4 removed the older SSH algorithms that Huawei
S5300 switches on older firmware still use.
