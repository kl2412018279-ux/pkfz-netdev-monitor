# PKFZ Network Monitor

A beginner-friendly tool for watching the network devices at Port Klang Free Zone: core and access
switches, CCTV cameras, NVRs and DVRs. It tells you in plain language **what is broken, why, and what to do**,
so you don't need to guess with ping, factory resets or vendor commands.

It runs on your own laptop, keeps all data on the laptop, and is only reachable from the laptop itself.

## What it does (Phase 1)

- **Dashboard**: green/amber/red for every device, grouped under the switch it plugs into, refreshed live.
- **Health checks** every 60 seconds (adjustable):
  - **Ping**: is it on the network? Includes packet loss and slowness.
  - **SSH login**: can we log in with the saved username/password? (switches)
  - **Web page**: does the device's web interface open?
  - **Video stream (RTSP)**: is the camera/recorder actually serving video?
- **Diagnosis in plain words**, for example:
  - *"Everything on switch ACC-SW-03 is unreachable"*: the switch or its uplink is the problem, not 4
    separate cameras.
  - *"On the network, but its software is not responding"*: the camera firmware has frozen. Reboot it.
  - *"Saved username/password no longer works"*: the password was changed, or the device was factory reset.
  - *"Connection is unstable"*: a bad cable or connector.
- **Logins vault**: usernames and passwords stored **encrypted** with your master password. Devices that
  share a password share one profile. Every time a password is shown, it is recorded in the activity log.
- **Discovery**: scan a network range to find devices and their IP addresses, MAC addresses and vendors, and
  a guess of what each device is (like Zenmap, but guided). Add them with one click.
- **Import/export** the device list as a CSV spreadsheet (Excel).
- **Demo mode**: a simulated network with typical faults, to try everything at home.

Coming next: Huawei switch integration (port status, PoE, VLAN and MAC tables), NVR/DVR channel status for
analog cameras, a deeper diagnosis (wrong VLAN, IP conflict), draw.io import/export, and alerts.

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
4. Remove the demo devices in **Settings**.

Your laptop must be connected to the PKFZ network (and able to reach the device VLANs) for the checks to
work. When it isn't, every device shows as down.

## Where data is stored

Everything is in the `data` folder next to `run.bat` (`monitor.db`). Back up that folder to keep your
inventory. The passwords inside it are encrypted and unreadable without the master password.

## For developers

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt      # Windows: .venv\Scripts\pip
.venv/bin/python -m pytest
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
| `app/demo.py` | Simulated demo network |
| `app/csvio.py` | CSV import/export |
| `app/main.py` | Web pages and API |

Environment variables: `PKFZ_PORT` (default 8470) and `PKFZ_DATA_DIR` (default `./data`).
Extra MAC vendor prefixes can be added in `data/oui_custom.csv` as `AA:BB:CC,Vendor` lines.

Note: `paramiko` is pinned below version 4 because version 4 removed the older SSH algorithms that Huawei
S5300 switches on older firmware still use.
