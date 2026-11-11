"""A tiny fake Huawei VRP switch over SSH, for tests (paramiko server)."""

import socket
import threading

import paramiko

VERSION = """Huawei Versatile Routing Platform Software
VRP (R) software, Version 5.70 (S5300 V200R005C00SPC500)
Copyright (C) 2000-2015 HUAWEI TECH CO., LTD
Quidway S5328C-PWR-EI Routing Switch uptime is 0 week, 41 days, 3 hours, 12 minutes"""

INTERFACES = """PHY: Physical
*down: administratively down
^down: standby
(l): loopback
(s): spoofing
(b): BFD down
(e): ETHOAM down
(dl): DLDP down
(d): Dampening Suppressed
InUti/OutUti: input utility/output utility
Interface                   PHY   Protocol InUti OutUti   inErrors  outErrors
GigabitEthernet0/0/1        up    up          1%     2%          0          0
GigabitEthernet0/0/2        *down down        0%     0%          0          0
GigabitEthernet0/0/3        down  down        0%     0%          0          0
GigabitEthernet0/0/4        up    up       0.5%   0.1%       2051          0
GigabitEthernet0/0/24       up    up         12%     9%          0          0
NULL0                       up    up(s)       0%     0%          0          0
Vlanif20                    up    up          --     --          0          0"""

PORT_VLAN = """Port                        Link Type    PVID  Trunk VLAN List
-------------------------------------------------------------------------------
GigabitEthernet0/0/1        access       20    -
GigabitEthernet0/0/2        access       20    -
GigabitEthernet0/0/3        access       20    -
GigabitEthernet0/0/4        access       30    -
GigabitEthernet0/0/24       trunk        1     1 20-21"""

MAC = """MAC address table of slot 0:
-------------------------------------------------------------------------------
MAC Address    VLAN/       PEVLAN CEVLAN Port            Type      LSP/LSR-ID
               VSI/SI                                              MAC-Tunnel
-------------------------------------------------------------------------------
4419-b6aa-0001 20          -      -      GE0/0/1         dynamic   0/-
4419-b6aa-0004 30          -      -      GE0/0/4         dynamic   0/-
00e0-fc00-0099 1           -      -      GE0/0/24        dynamic   0/-
-------------------------------------------------------------------------------
Total matching items on slot 0 displayed = 3"""

ARP = """IP ADDRESS      MAC ADDRESS     EXPIRE(M) TYPE        INTERFACE   VPN-INSTANCE
                                          VLAN/CEVLAN PVC
------------------------------------------------------------------------------
10.10.20.1      00e0-fc00-0011            I -         Vlanif20
10.10.20.101    4419-b6aa-0001  20        D-0         GE0/0/1
                                          20/-
------------------------------------------------------------------------------
Total:2         Dynamic:1       Static:0     Interface:1"""

POE = """ PortName              Power-ON/OFF  Enabled  Priority   Status
 -----------------------------------------------------------------------------
 GigabitEthernet0/0/1  on            enable   low        Powered
 GigabitEthernet0/0/2  off           enable   low        Disabled
 GigabitEthernet0/0/3  off           enable   low        Detecting
 GigabitEthernet0/0/4  on            enable   low        Powered"""

LLDP = """Local Intf       Neighbor Dev             Neighbor Intf             Exptime
GE0/0/24         CORE-SW-01               GE0/0/1                   104"""

OUTPUTS = {
    "display version": VERSION,
    "display interface brief": INTERFACES,
    "display port vlan": PORT_VLAN,
    "display mac-address": MAC,
    "display arp": ARP,
    "display poe power-state": POE,
    "display lldp neighbor brief": LLDP,
}


class _Server(paramiko.ServerInterface):
    def __init__(self, password):
        self.password = password
        self.event = threading.Event()

    def check_auth_password(self, username, password):
        return paramiko.AUTH_SUCCESSFUL if password == self.password else paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        return "password"

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_pty_request(self, *args):
        return True

    def check_channel_shell_request(self, channel):
        self.event.set()
        return True


class FakeSwitch:
    """Run with `with FakeSwitch() as sw:`; sw.port, sw.commands (everything typed)."""

    HOST_KEY = None

    def __init__(self, password="Huawei@123", sysname="ACC-SW-01", page_long_output=True, reject=(), outputs=None):
        self.password, self.sysname = password, sysname
        self.outputs = dict(OUTPUTS if outputs is None else outputs)
        self.page_long_output = page_long_output
        self.reject = set(reject)
        self.commands: list[str] = []
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        if FakeSwitch.HOST_KEY is None:
            FakeSwitch.HOST_KEY = paramiko.RSAKey.generate(2048)
        self._stop = False

    def __enter__(self):
        threading.Thread(target=self._accept_loop, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self._stop = True
        self.sock.close()

    def _accept_loop(self):
        while not self._stop:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client):
        t = paramiko.Transport(client)
        t.add_server_key(FakeSwitch.HOST_KEY)
        server = _Server(self.password)
        try:
            t.start_server(server=server)
        except paramiko.SSHException:
            return
        chan = t.accept(10)
        if chan is None:
            return
        server.event.wait(10)
        view = "user"
        paging = True

        def prompt():
            return f"<{self.sysname}>" if view == "user" else f"[{self.sysname}{'-' + view if view != 'system' else ''}]"

        chan.send(f"\r\nInfo: The max number of VTY users is 5.\r\nThe password needs to be changed. "
                  f"Change now? [Y/N]:")
        buf = ""
        answered = False
        try:
            while True:
                data = chan.recv(1024)
                if not data:
                    break
                buf += data.decode()
                while "\n" in buf or (not answered and buf):
                    if not answered:
                        answered = True
                        first, _, buf = buf.partition("\n")
                        self.commands.append(first.strip())
                        chan.send(f"\r\n{prompt()}")
                        continue
                    line, buf = buf.split("\n", 1)
                    cmd = line.strip()
                    self.commands.append(cmd)
                    out = ""
                    if cmd == "screen-length 0 temporary":
                        paging = False
                        out = "Info: The configuration takes effect on the current user terminal interface only."
                    elif cmd in self.reject:
                        out = "              ^\r\nError: Unrecognized command found at '^' position."
                    elif cmd in self.outputs:
                        out = self.outputs[cmd].replace("\n", "\r\n")
                    elif cmd == "system-view":
                        view = "system"
                        out = "Enter system view, return user view with Ctrl+Z."
                    elif cmd.startswith("interface "):
                        view = cmd.split(" ", 1)[1]
                    elif cmd in ("return",):
                        view = "user"
                    elif cmd == "quit":
                        if view == "user":
                            chan.close()
                            return
                        view = "system" if view != "system" else "user"
                    chan.send(f"{cmd}\r\n")
                    if out and (paging or self.page_long_output) and out.count("\n") > 8 and paging:
                        first, rest = out.split("\r\n", 4)[:4], out.split("\r\n", 4)[4]
                        chan.send("\r\n".join(first) + "\r\n  ---- More ----")
                        chan.recv(1)  # space
                        chan.send("\x1b[42D                                          \x1b[42D" + rest + "\r\n")
                    elif out:
                        chan.send(out + "\r\n")
                    chan.send(prompt())
        except (OSError, EOFError):
            pass
