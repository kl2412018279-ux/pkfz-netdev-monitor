# Using the monitor on the real PKFZ network

A step-by-step checklist for the first real run. Do the parts in order, and do each
**one device at a time** first. When one switch and one camera work, the rest is repetition.

> **What the tool does to real devices:** it only *reads*. It pings, opens web pages, and runs
> `display` commands on switches. It changes nothing unless **you** approve a fix on the Fixes
> screen. If a saved password is rejected, it stops trying for 30 minutes so the device does not
> lock the account.

---

## Part A: At home, before going on site

**1. Install the tools on your Windows laptop (one time)**
- Python 3.11 or newer: <https://www.python.org/downloads/>. Tick **"Add python.exe to PATH"**.
- Git for Windows: <https://git-scm.com/download/win> (default options).

**2. Download the monitor with Git** (so updates are a double-click later)
Open **Command Prompt** and run:
```
cd C:\
git clone https://github.com/kl2412018279-ux/pkfz-netdev-monitor.git
```
If you already used an older ZIP version and want to keep what you entered, copy its `data`
folder into `C:\pkfz-netdev-monitor`.

**3. Start it**: double-click `C:\pkfz-netdev-monitor\run.bat`. Create your master password if
asked, and **write it down somewhere safe**: without it, the saved passwords cannot be recovered.

**4. No demo devices**: the app only shows your real network. Simulated devices from older versions are removed
automatically when it starts.

**5. Collect this information** (from your senior, IT, the outsourcer, or the existing drawing):

| What | Example | Why |
|---|---|---|
| IP of each core and access switch | 10.10.0.1 | to add the switches |
| Switch username/password (SSH) | admin / ... | to read ports, VLANs, PoE |
| IP range of each camera VLAN | 10.10.20.0/24 | to scan for cameras |
| NVR/DVR IPs and logins | 10.10.20.250 | to read channel status |
| Camera login (if you have it) | admin / ... | to keep it on record |
| A network port for your laptop that can reach the switches and camera VLANs | "port 23 on CORE-SW-01" or "management VLAN" | otherwise nothing can be reached |
| The draw.io file of the network | pkfz-network.drawio | to compare with reality |

**6. Save the logins**: **Logins** → add one profile per shared username/password, for example
"Huawei switches", "Hikvision cameras", "Recorders". Devices that share a password share a profile.

---

**7a. Import the device list and the VLAN sheet** (if you have them, this replaces most of Parts C and D):
- **Import → Upload** the device list CSV → you should see the number of devices added and no errors.
- **Import → Documented port settings**: open the VLAN sheet in Excel, select everything, copy, paste it in the
  box, and press **Import port settings**. It shows how many ports were stored per switch, and which switches
  in the sheet are not in the device list.

---

## Part B: On site: connect the laptop

**7. Plug the laptop into the network port you were given.** (Wi-Fi usually cannot reach
the switch management network.)

**8. Check you are on the right network.** In Command Prompt:
```
ipconfig
ping 10.10.0.1
```
- `ipconfig` shows your laptop's IPv4 address. It should be in the range IT told you.
- `ping` the core switch IP. You should see `Reply from 10.10.0.1 ... TTL=...`.
- "Request timed out" or "Destination host unreachable" means the laptop cannot reach it:
  ask IT which port/VLAN to use. **The tool cannot work until this ping works.**

**9. Stop the laptop sleeping while monitoring**: Windows **Settings → System → Power →
Screen and sleep → "When plugged in, put my device to sleep after" → Never**. A sleeping laptop
stops monitoring, and when it wakes up everything looks down for a minute.

**10. Start the monitor** (`run.bat`) and unlock it.

---

## Part C: Add the switches first

**11. Add the first core switch**: **Devices → + Add device**
- Type: **Core switch**
- Name: e.g. `CORE-SW-01`
- IP address: its management IP
- Vendor: `Huawei`, Model: e.g. `S5731-H24T4XC`
- Username / password profile: your switch profile
- Leave **Ping** and **SSH login** ticked → **Save**

**12. Check the results on its page:**

| You see | Meaning | What to do |
|---|---|---|
| Ping ✓, SSH login ✓ | Working | Go to step 13 |
| Ping ✗ | The laptop cannot reach it | Check the IP, and step 8 |
| "No answer on the SSH port" or "port 22 refused" | SSH is switched off on this switch (it may only allow Telnet or the console cable) | Ask the outsourcer to enable SSH (`stelnet server enable`). The tool does not use Telnet. |
| "rejected the saved username/password" | Wrong login | Fix it in **Logins**. Don't press retry many times: the switch may lock the account. |

**13. Read the switch**: on the switch's page press **Read switch now**. You should see the
**Switch ports** table: link, VLAN, PoE, errors and what is connected on each port. If the VLAN sheet was
imported, the **Documented** column shows ✓ for every port that matches the sheet and a red ✗ for any port
that differs, and the top of the page explains the difference.
- If ports, VLANs or PoE look wrong or empty, open **"Raw switch output"** at the bottom of the page,
  copy it, and send it for the parsers to be adjusted. The raw output never contains passwords.

**14. Add the other switches the same way.** For each access switch, also set:
- **Plugged into**: the core switch it connects to
- **Switch port / DVR channel**: the core switch port. Tip: on the core switch's page, the
  "Connected" column shows **Switch ACC-SW-01** next to the right port (from LLDP).

---

## Part D: Find and add the cameras

**15. Scan a camera VLAN**: **Discovery** → enter the range, e.g. `10.10.20.0/24` → **Start scan**
(30 to 60 seconds). Devices that answer are listed with vendor, MAC address and a guess of what they are.
Tick the cameras → **Add selected devices**.
- Found nothing? Your laptop cannot reach that VLAN: ask IT, or scan from a port in that VLAN.

**16. Tidy up each camera**: open it → **Edit**:
- Give it a clear name: `CAM-GATE-A-01`
- **Plugged into**: its access switch. **Port**: e.g. `GE0/0/7`.
  Tip: on the access switch's page, the "Connected" column lists the MAC address on each port.
  Match it with the MAC address on the camera's page.
- **VLAN**: e.g. `20`. **Location**: e.g. `Gate A, pole 3`.

Filling in **switch, port and VLAN** is what lets the tool say "wrong VLAN on port GE0/0/7"
or "cable unplugged on GE0/0/4" instead of just "not responding".

---

## Part E: Recorders and analog cameras

**17. Add each NVR / DVR**: type **NVR** or **DVR**, its IP, vendor `Hikvision` or `Dahua`, its
login profile. If its web page uses a port other than 80, set it under **Advanced: ports**.

**18. Read it**: on its page press **Read recorder now**. The **Recorder channels** table shows
every channel and whether video is OK.
- "rejected the saved username/password": fix the login. Hikvision recorders lock the account
  after a few wrong tries, so fix it before retrying.
- "Not a Hikvision recorder" or an empty table: on Hikvision, check **Configuration → Network →
  Advanced → Integration Protocol** and enable ISAPI if that option exists. Otherwise send the
  **"Raw recorder output"**.

**19. Add the analog cameras** (the ones on the DVR with coax cable): **+ Add device** → type
**Analog camera** → leave IP empty → **Plugged into**: the DVR → **Port / channel**: `CH1`, `CH2`...
The channel table on the DVR's page shows which channel has which camera name.

---

## Part F: Compare with the company drawing

**20.** **Diagram → Check a drawing** → upload the `.drawio` file. Review:
- **Different from records**: tick the rows where the drawing is right → **Apply selected changes**.
- **Only in the drawing**: devices you have not added yet (or that no longer exist).
- **Not in the drawing**: the drawing is out of date for these.

**21.** **Diagram → Download .drawio file** gives you an up-to-date drawing to share. It opens in draw.io.

---

## Part G: Email alerts

**22.** In the Gmail account that will send alerts: turn on **2-Step Verification**, then create an
**App password** (search "App passwords" in your Google Account).

**23.** **Alerts** → enter the address to alert, the sending Gmail address and the 16-letter app
password → tick **Send email alerts** → **Save** → **Send test email**.
- "Could not reach the mail server": the company network blocks email. Ask IT, or alerts only
  work when the laptop is on a network with internet.

---

## Part H: Day-to-day

- **Dashboard**: red = down, amber = warning. Click a device: the box at the top says what is wrong
  and what to do, in order.
- **Fixes** (PoE restart, restart port, turn port on, set VLAN) only run after you approve them. Use
  them only when you are sure it is the right port. Ask your senior before changing a VLAN: that
  change is not saved on the switch and is lost if the switch restarts.
- **Updating**: close `run.bat`, double-click `update.bat`, then start `run.bat` again.
- **Back up** the `C:\pkfz-netdev-monitor\data` folder now and then (USB drive). Keep it private:
  it holds the device list, and the passwords inside are encrypted with your master password.

## If something looks wrong

Send:
1. a screenshot of the device's page, and
2. the **Raw switch output** / **Raw recorder output** from that page (for switches and recorders).

Remove anything you consider sensitive first. The raw output contains internal IP and MAC
addresses, but never passwords.
