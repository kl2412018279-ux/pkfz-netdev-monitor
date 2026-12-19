# HFZ Network Monitor (fictional company) 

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
- **Reads the Huawei switches** (S5300, S5731, S5735 and similar VRP switches) every 5 minutes using read-only `display` commands: port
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
- **Documented port settings**: import the VLAN sheet (paste it straight from Excel). Every switch read is
  compared with it, port by port (link type, VLAN, allowed trunk VLANs), and any change is reported, e.g.
  *"GE1/0/8: VLAN 30 (documented 20)"*, with an approval-only fix to move it back. The sheet also gives the
  expected VLAN of devices plugged into those ports.
- **Fixes that need your approval**: power-cycle a camera over PoE, restart a port, turn a switched-off
  port back on, or move a port back to the right VLAN. The tool shows what will happen and the exact switch
  commands, and runs them **only after you tick the confirmation box and approve**. Ports that lead to other
  switches are always blocked. Every fix is logged.
- **Email alerts** (e.g. via Gmail): sent only after a device fails several checks in a row, grouped by root
  cause, with recovery emails. If almost everything goes down at once, you get one email telling you to check
  the laptop's own network connection instead of 30 separate alerts.
- **NVR/DVR channel status** (Hikvision and Dahua, read over their web interface): which channels are
  recording, and why the others are not, for example:
  - *"No video from ANA-03"*: an analog camera behind the DVR lost its signal (coax cable, BNC connector or
    power supply).
  - *"NVR-01 cannot log in to this camera, so it is not recorded"*: the camera works, but its password was
    changed and the recorder still uses the old one.
  - *"NVR-01 cannot reach this camera"*: the IP saved in the recorder is wrong, or the VLANs don't allow it.
- **Analog cameras** can be added without an IP address: link them to their DVR and channel number.
- **draw.io diagrams**:
  - *Check a drawing*: upload a `.drawio` file (or a `.png`/`.svg` exported from draw.io with the diagram
    included). Every box is read as a device and every line as "plugged into". You see which devices match,
    what differs between the drawing and the records (IP, VLAN, port, switch), what is only in the drawing,
    and what the drawing is missing. Tick what to import or update; nothing changes until you apply.
  - *Create a drawing*: download a `.drawio` diagram of the whole network (core → access → cameras, port
    numbers on the lines, boxes coloured by live status). It opens in draw.io / diagrams.net, and can be
    uploaded again later to check for changes.
- **Logins vault**: usernames and passwords stored **encrypted** with your master password. Devices that
  share a password share one profile. Every time a password is shown, it is recorded in the activity log.
- **Discovery**: scan a network range to find devices and their IP addresses, MAC addresses and vendors, and
  a guess of what each device is (like Zenmap, but guided). Add them with one click.
- **Import/export** the device list as a CSV spreadsheet (Excel).

## Using it on the real network

Follow **[REAL-NETWORK-GUIDE.md](REAL-NETWORK-GUIDE.md)**: a step-by-step checklist from installing to
adding switches, cameras, recorders, the draw.io drawing and email alerts.

## Install and run on Windows

1. Install **Python 3.11 or newer** from <https://www.python.org/downloads/>.
   During installation, tick **"Add python.exe to PATH"**.
2. Download this project (green **Code** button, then **Download ZIP**) and unzip it, e.g. to
   `C:\pkfz-netdev-monitor`.
3. Double-click **`run.bat`**. The first start installs what it needs (about a minute, needs internet).
4. Your browser opens at <http://127.0.0.1:8470>. Create your **master password**. Write it down: if you
   forget it, the saved passwords cannot be recovered.
5. Add your logins, then import the device list (see [REAL-NETWORK-GUIDE.md](REAL-NETWORK-GUIDE.md)).

Keep the black `run.bat` window open while monitoring; close it to stop.

### Updating

The app does not update itself. The easy way is to download it with Git once, then double-click
**`update.bat`** whenever there is a new version.

One-time setup:
1. Install Git for Windows from <https://git-scm.com/download/win> (default options).
2. In Command Prompt: `cd C:\` then `git clone https://github.com/kl2412018279-ux/pkfz-netdev-monitor.git`
3. If you used a ZIP version before, copy its `data` folder into the new `C:\pkfz-netdev-monitor` folder
   (this keeps your devices, logins and master password).

Each update: close the `run.bat` window → double-click `update.bat` → start `run.bat` again.
Your `data` folder is never touched by updates, and is never uploaded to GitHub.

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
6. Import the VLAN sheet under **Import → Documented port settings** (paste it from Excel).

### Recorders (NVR/DVR)

1. Create a login profile for the recorders, and link it to each NVR/DVR.
2. Set the vendor to **Hikvision** or **Dahua** (or leave it empty to auto-detect). If the recorder's web page
   is not on port 80, set the web port on its Edit page.
3. Open the recorder's page and press **Read recorder now**. The channel table shows every channel and the
   recorder's own reason when there is no video.
4. Add each analog camera as type **Analog camera**: choose the DVR under "Plugged into" and its channel
   (e.g. `CH5`) under "Port / channel". IP cameras are matched to recorder channels by their IP address.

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
.venv/bin/python -m pytest      # includes a fake Huawei SSH switch and a fake Hikvision recorder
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
| `app/recorders.py` | Hikvision ISAPI / Dahua CGI channel status readers |
| `app/recorder_rules.py` | Diagnosis for analog cameras, recorders, and recorder-vs-camera problems |
| `app/baseline.py` | Documented port settings (VLAN sheet): import, compare with live switches |
| `app/drawio.py` | draw.io import (plain, compressed, PNG/SVG), comparison, export with layout |
| `app/demo.py` | Simulated network used by the automated tests |
| `app/csvio.py` | CSV import/export |
| `app/main.py` | Web pages and API |

Environment variables: `PKFZ_PORT` (default 8470) and `PKFZ_DATA_DIR` (default `./data`).
Extra MAC vendor prefixes can be added in `data/oui_custom.csv` as `AA:BB:CC,Vendor` lines.

Note: `paramiko` is pinned below version 4 because version 4 removed the older SSH algorithms that Huawei
S5300 switches on older firmware still use.
