"""Web interface (FastAPI + server-rendered pages)."""

import hmac
import logging
import re
import secrets
from contextlib import asynccontextmanager
from urllib.parse import quote

from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from . import __version__, actions, alerts, baseline, config, csvio, db, demo, discovery, drawio, repo, switchdata
from .recorders import STATES as CHANNEL_STATES
from .demo import SCENARIOS
from .monitor import get_interval, monitor
from .vault import MIN_PASSWORD_LENGTH, vault

log = logging.getLogger(__name__)
TEMPLATES_DIR = config.BASE_DIR / "app" / "templates"
STATIC_DIR = config.BASE_DIR / "app" / "static"
SESSION_COOKIE = "pkfz_session"
STATUS_LABELS = {"up": "OK", "warning": "Warning", "down": "Down", "unknown": "Not checked yet",
                 "paused": "Paused"}


class State:
    session_token: str | None = None


state = State()


@asynccontextmanager
async def lifespan(_app):
    db.init_db()
    if demo.has_demo():
        demo.remove_demo()  # the simulated network is only for automated tests, never shown in the app
    discovery.load_custom_oui(config.DATA_DIR / "oui_custom.csv")
    monitor.start()  # waits idle until the vault is unlocked
    yield
    monitor.stop()


app = FastAPI(title=config.APP_NAME, version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
templates = Jinja2Templates(directory=TEMPLATES_DIR)
templates.env.globals.update(app_name=config.APP_NAME, version=__version__, device_types=config.DEVICE_TYPES,
                             status_labels=STATUS_LABELS, scenarios=SCENARIOS, action_kinds=actions.KINDS,
                             switch_types=config.SWITCH_TYPES, recorder_types=config.RECORDER_TYPES,
                             channel_states=CHANNEL_STATES)


# ---------------------------------------------------------------------------
# Access control: one local user, unlocked with the master password.
# ---------------------------------------------------------------------------
PUBLIC_PREFIXES = ("/static/", "/setup", "/unlock", "/favicon.ico")
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "testserver"}


def _logged_in(request: Request) -> bool:
    token = request.cookies.get(SESSION_COOKIE, "")
    return bool(vault.unlocked and state.session_token and hmac.compare_digest(token, state.session_token))


@app.middleware("http")
async def guard(request: Request, call_next):
    # Block DNS-rebinding: only answer requests addressed to this computer.
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
    if host not in ALLOWED_HOSTS:
        return PlainTextResponse("Forbidden host", status_code=403)
    path = request.url.path
    if not path.startswith(PUBLIC_PREFIXES):
        if not vault.is_initialized():
            return RedirectResponse("/setup", status_code=303)
        if not _logged_in(request):
            if path.startswith("/api/"):
                return JSONResponse({"error": "locked"}, status_code=401)
            return RedirectResponse("/unlock", status_code=303)
    response = await call_next(request)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    return response


def _start_session(response: Response) -> Response:
    state.session_token = secrets.token_urlsafe(32)
    response.set_cookie(SESSION_COOKIE, state.session_token, httponly=True, samesite="strict")
    return response


def render(request: Request, name: str, **ctx):
    return templates.TemplateResponse(request, name, ctx)


def flash_redirect(url: str, message: str = "", kind: str = "ok") -> RedirectResponse:
    if message:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}msg={quote(message)}&kind={kind}"
    return RedirectResponse(url, status_code=303)


@app.get("/setup", response_class=HTMLResponse)
def setup_page(request: Request):
    if vault.is_initialized():
        return RedirectResponse("/unlock", status_code=303)
    return render(request, "setup.html", min_len=MIN_PASSWORD_LENGTH, error="")


@app.post("/setup")
def setup_submit(request: Request, password: str = Form(...), confirm: str = Form(...)):
    if vault.is_initialized():
        return RedirectResponse("/unlock", status_code=303)
    error = ""
    if password != confirm:
        error = "The two passwords do not match."
    elif len(password) < MIN_PASSWORD_LENGTH:
        error = f"Use at least {MIN_PASSWORD_LENGTH} characters."
    if error:
        return render(request, "setup.html", min_len=MIN_PASSWORD_LENGTH, error=error)
    vault.initialize(password)
    db.audit("vault_created")
    monitor.trigger()
    return _start_session(RedirectResponse("/?welcome=1", status_code=303))


@app.get("/unlock", response_class=HTMLResponse)
def unlock_page(request: Request):
    if not vault.is_initialized():
        return RedirectResponse("/setup", status_code=303)
    return render(request, "unlock.html", error="")


@app.post("/unlock")
def unlock_submit(request: Request, password: str = Form(...)):
    if not vault.unlock(password):
        db.audit("unlock_failed")
        return render(request, "unlock.html", error="Wrong master password.")
    db.audit("unlocked")
    monitor.trigger()
    return _start_session(RedirectResponse("/", status_code=303))


@app.post("/lock")
def lock():
    """End the browser session. Monitoring keeps running until the app is closed."""
    state.session_token = None
    db.audit("locked")
    return RedirectResponse("/unlock", status_code=303)


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------
def build_tree(devices: list[dict]) -> list[dict]:
    """Nest devices under the switch they plug into: core -> access -> cameras."""
    by_name = {d["name"]: dict(d, children=[]) for d in devices}
    roots = []
    for d in by_name.values():
        parent = by_name.get(d["uplink_switch"])
        if parent is not None and parent is not d:
            parent["children"].append(d)
        else:
            roots.append(d)

    def sort(nodes):
        nodes.sort(key=lambda n: (not n["children"], n["device_type"] not in config.SWITCH_TYPES, n["name"]))
        for n in nodes:
            sort(n["children"])

    # Guard against loops (A uplinks to B, B uplinks to A): anything unreachable from a root becomes a root.
    seen = set()

    def walk(n):
        if n["name"] in seen:
            return
        seen.add(n["name"])
        for c in n["children"]:
            walk(c)

    for r in roots:
        walk(r)
    for d in by_name.values():
        if d["name"] not in seen:
            d["children"] = []
            roots.append(d)
            seen.add(d["name"])
    sort(roots)
    return roots


UPSTREAM_RE = re.compile(r"^Cannot be reached because (?:switch|recorder|wireless bridge|firewall/router) (.+) is down$")


def names_down(devices: list[dict]) -> set[str]:
    return {d["name"] for d in devices if d["status"] == "down"}


def dashboard_context() -> dict:
    devices = repo.list_devices()
    counts = {k: 0 for k in STATUS_LABELS}
    for d in devices:
        counts[d["status"]] = counts.get(d["status"], 0) + 1
    # Devices that are only down because their switch is down are listed under that switch,
    # so the list points at the root cause instead of repeating it for every camera.
    problems, affected = [], {}
    for d in devices:
        if d["status"] not in ("down", "warning"):
            continue
        m = UPSTREAM_RE.match(d.get("headline") or "")
        if m and m.group(1) in names_down(devices):
            affected.setdefault(m.group(1), []).append(d)
        else:
            problems.append(d)
    for d in problems:
        d["affected"] = affected.get(d["name"], [])
    problems.sort(key=lambda d: (d["status"] != "down", -len(d["affected"]), d["name"]))
    return {"devices": devices, "counts": counts, "problems": problems, "tree": build_tree(devices),
            "running": monitor.running_round, "last_round": monitor.last_round, "interval": get_interval()}


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    return render(request, "dashboard.html", **dashboard_context(),
                  welcome=request.query_params.get("welcome"))


@app.get("/partials/dashboard", response_class=HTMLResponse)
def dashboard_partial(request: Request):
    return render(request, "_dashboard_body.html", **dashboard_context())


@app.post("/check-all")
def check_all():
    monitor.trigger(read_switches=True)
    return flash_redirect("/", "Checking every device (and reading the switches) now. Results appear in a few "
                               "seconds.")


# ---------------------------------------------------------------------------
# Devices
# ---------------------------------------------------------------------------
@app.get("/devices", response_class=HTMLResponse)
def devices_page(request: Request):
    return render(request, "devices.html", devices=repo.list_devices())


@app.get("/devices/new", response_class=HTMLResponse)
def device_new(request: Request, device_type: str = "ip_camera", ip: str = "", name: str = "", vendor: str = "",
               mac: str = ""):
    device = repo.device_defaults(device_type if device_type in config.DEVICE_TYPES else "other")
    device.update(ip=ip, name=name, vendor=vendor, mac=mac)
    return render(request, "device_form.html", device=device, device_id=None, errors=[],
                  credentials=repo.list_credentials(), switches=_switch_names())


def _switch_names(exclude: str = "") -> list[str]:
    """Devices something can be plugged into: switches, and recorders (for analog cameras)."""
    return [d["name"] for d in repo.list_devices()
            if d["device_type"] in config.PARENT_TYPES and d["name"] != exclude]


def _device_from_form(form) -> tuple[dict, list[str]]:
    errors = []
    dtype = form.get("device_type", "other")
    data = repo.device_defaults(dtype if dtype in config.DEVICE_TYPES else "other")
    for f in ("name", "vendor", "model", "ip", "mac", "location", "vlan", "uplink_switch", "uplink_port", "notes"):
        data[f] = (form.get(f) or "").strip()
    for f in ("check_ping", "check_ssh", "check_http", "check_rtsp", "enabled"):
        data[f] = 1 if form.get(f) else 0
    for f, default in (("ssh_port", 22), ("http_port", 80), ("rtsp_port", 554)):
        try:
            data[f] = int(form.get(f) or default)
            if not 1 <= data[f] <= 65535:
                raise ValueError
        except ValueError:
            errors.append(f"{f.replace('_', ' ').title()} must be a number from 1 to 65535.")
            data[f] = default
    data["http_scheme"] = "https" if form.get("http_scheme") == "https" else "http"
    cred = form.get("credential_id") or ""
    data["credential_id"] = int(cred) if cred.isdigit() else None
    scenario = form.get("demo_scenario") or ""
    data["demo_scenario"] = scenario if scenario in SCENARIOS else None

    if not data["name"]:
        errors.append("Give the device a name, for example CAM-GATE-A-01.")
    from .checks import valid_host
    if data["device_type"] == "analog_camera":
        if not data["uplink_switch"] or not data["uplink_port"]:
            errors.append("An analog camera has no IP address: choose the DVR it is connected to in "
                          "\"Plugged into\", and its channel number in \"Port / channel\" (e.g. CH5).")
        if data["ip"] and not valid_host(data["ip"]):
            errors.append(f"'{data['ip']}' is not a valid IP address.")
    elif not data["ip"]:
        errors.append("Enter the device's IP address.")
    elif not valid_host(data["ip"]):
        errors.append(f"'{data['ip']}' is not a valid IP address.")
    if data["uplink_switch"] == data["name"]:
        errors.append("A device cannot be connected to itself.")
    return data, errors


@app.post("/devices/new")
async def device_create(request: Request):
    form = await request.form()
    data, errors = _device_from_form(form)
    if not errors and repo.get_device_by_name(data["name"]):
        errors.append(f"A device called {data['name']} already exists.")
    if errors:
        return render(request, "device_form.html", device=data, device_id=None, errors=errors,
                      credentials=repo.list_credentials(), switches=_switch_names())
    device_id = repo.save_device(data)
    db.audit("device_added", f"{data['name']} ({data['ip']})")
    await run_in_threadpool(monitor.check_one, device_id)
    return flash_redirect(f"/devices/{device_id}", f"{data['name']} added and checked.")


@app.get("/devices/{device_id}", response_class=HTMLResponse)
def device_detail(request: Request, device_id: int):
    device = repo.get_device(device_id)
    if not device:
        return flash_redirect("/devices", "That device no longer exists.", "error")
    devices = repo.list_devices()
    children = [d for d in devices if d["uplink_switch"] == device["name"]]
    switch_view = recorder_view = None
    if device["device_type"] in config.SWITCH_TYPES:
        switch_view = _switch_view(device, devices)
    if device["device_type"] in config.RECORDER_TYPES:
        recorder_view = _recorder_view(device, devices)
    return render(request, "device_detail.html", device=device, latest=repo.latest_result(device_id),
                  history=repo.history(device_id), children=children, switch=switch_view,
                  recorder=recorder_view, collectable=switchdata.is_collectable(device),
                  recorder_collectable=switchdata.is_recorder_collectable(device))


def _recorder_view(device: dict, devices: list[dict]) -> dict | None:
    snap = switchdata.get_snapshot(device["id"])
    if not snap or snap["data"].get("kind") != "recorder":
        return None
    by_ip = {d["ip"]: d for d in devices if d["ip"]}
    analog = {(d["uplink_switch"], switchdata.recorders.channel_number(d["uplink_port"])): d
              for d in devices if d["device_type"] == "analog_camera"}
    rows = []
    for ch in snap["data"].get("channels", []):
        if ch["kind"] == "ip":
            linked = by_ip.get(ch["ip"])
        else:
            linked = analog.get((device["name"], switchdata.recorders.channel_number(ch["id"])))
        rows.append({**ch, "device": linked})
    return {"snap": snap, "rows": rows}


@app.post("/devices/{device_id}/read-recorder")
async def device_read_recorder(device_id: int):
    device = repo.get_device(device_id)
    if not device or not switchdata.is_recorder_collectable(device):
        return flash_redirect(f"/devices/{device_id}", "This recorder cannot be read yet. Link a login to it, and "
                                                       "set the vendor to Hikvision or Dahua (or leave it empty).",
                              "error")
    snap = await run_in_threadpool(switchdata.collect_recorder, device, None, True)
    monitor.trigger()
    if snap and snap["ok"]:
        return flash_redirect(f"/devices/{device_id}", f"Read {len(snap['data'].get('channels', []))} channels.")
    return flash_redirect(f"/devices/{device_id}", snap["error"] if snap else "Could not read the recorder.",
                          "error")


def _port_sort_key(name: str):
    return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", name)]


def _switch_view(device: dict, devices: list[dict]) -> dict | None:
    snap = switchdata.get_snapshot(device["id"])
    if not snap:
        return None
    facts = switchdata.build_facts(devices)
    recorded = {}
    for d in devices:
        if d["uplink_switch"] == device["name"] and d["uplink_port"]:
            recorded.setdefault(switchdata.normalize_port(d["uplink_port"]), []).append(d)
    documented = baseline.for_device(device["id"])
    rows = []
    for name in sorted(snap["data"].get("ports", {}), key=_port_sort_key):
        port = snap["data"]["ports"][name]
        doc = documented.get(name)
        diffs = baseline.compare_port(doc, port) if doc and (doc["link_type"] or doc["vlan"]) else []
        rows.append({"short": name, **port, "seen": switchdata.port_neighbours(facts, device["name"], name),
                     "recorded": recorded.get(name, []), "doc": doc, "doc_diffs": diffs,
                     "uplink": (device["name"], name) in facts.uplink_ports})
    return {"snap": snap, "rows": rows, "fresh": facts.is_fresh(device["name"]), "documented": len(documented)}


@app.post("/devices/{device_id}/read-switch")
async def device_read_switch(device_id: int):
    device = repo.get_device(device_id)
    if not device or not switchdata.is_collectable(device):
        return flash_redirect(f"/devices/{device_id}", "This device cannot be read as a switch. It needs to be a "
                                                       "Huawei switch with a login linked.", "error")
    snap = await run_in_threadpool(switchdata.collect_switch, device, None, True)
    monitor.trigger()
    if snap and snap["ok"]:
        return flash_redirect(f"/devices/{device_id}", f"Read {len(snap['data'].get('ports', {}))} ports from "
                                                       f"{device['name']}.")
    return flash_redirect(f"/devices/{device_id}", snap["error"] if snap else "Could not read the switch.", "error")


@app.get("/devices/{device_id}/edit", response_class=HTMLResponse)
def device_edit(request: Request, device_id: int):
    device = repo.get_device(device_id)
    if not device:
        return flash_redirect("/devices", "That device no longer exists.", "error")
    return render(request, "device_form.html", device=device, device_id=device_id, errors=[],
                  credentials=repo.list_credentials(), switches=_switch_names(device["name"]))


@app.post("/devices/{device_id}/edit")
async def device_update(request: Request, device_id: int):
    form = await request.form()
    data, errors = _device_from_form(form)
    other = repo.get_device_by_name(data["name"])
    if other and other["id"] != device_id:
        errors.append(f"A device called {data['name']} already exists.")
    if errors:
        return render(request, "device_form.html", device=data, device_id=device_id, errors=errors,
                      credentials=repo.list_credentials(), switches=_switch_names(data["name"]))
    repo.save_device(data, device_id)
    db.audit("device_updated", data["name"])
    await run_in_threadpool(monitor.check_one, device_id)
    return flash_redirect(f"/devices/{device_id}", "Saved and re-checked.")


@app.post("/devices/{device_id}/delete")
def device_delete(device_id: int):
    device = repo.get_device(device_id)
    if device:
        repo.delete_device(device_id)
        db.audit("device_deleted", device["name"])
    return flash_redirect("/devices", f"{device['name'] if device else 'Device'} deleted.")


@app.post("/devices/{device_id}/check")
async def device_check(device_id: int):
    await run_in_threadpool(monitor.check_one, device_id)
    return flash_redirect(f"/devices/{device_id}", "Checked just now.")


# ---------------------------------------------------------------------------
# Fixes (always approved by a person first)
# ---------------------------------------------------------------------------
@app.get("/actions", response_class=HTMLResponse)
def actions_page(request: Request):
    return render(request, "actions.html", actions=actions.list_actions())


@app.get("/actions/new", response_class=HTMLResponse)
def action_new(request: Request, kind: str, switch_id: int, port: str, vlan: str = "", device: str = ""):
    p = actions.plan(kind, switch_id, port, vlan)
    return render(request, "action_confirm.html", plan=p, device_name=device, error="")


@app.post("/actions")
async def action_create(request: Request):
    form = await request.form()
    kind, port, vlan = form.get("kind", ""), form.get("port", ""), form.get("vlan", "")
    switch_id = int(form.get("switch_id") or 0)
    device_name = form.get("device_name", "")
    if not form.get("confirm"):
        p = actions.plan(kind, switch_id, port, vlan)
        return render(request, "action_confirm.html", plan=p, device_name=device_name,
                      error="Tick the box to confirm you have checked this is the right port.")
    try:
        action_id = actions.start(kind, switch_id, port, vlan, device_name)
    except ValueError as exc:
        return flash_redirect("/actions", f"Not run: {exc}", "error")
    return RedirectResponse(f"/actions/{action_id}", status_code=303)


@app.get("/actions/{action_id}", response_class=HTMLResponse)
def action_detail(request: Request, action_id: int):
    a = actions.get_action(action_id)
    if not a:
        return flash_redirect("/actions", "That fix no longer exists.", "error")
    a["label"] = next((x["label"] for x in actions.list_actions() if x["id"] == action_id), a["kind"])
    return render(request, "action_detail.html", action=a)


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------
@app.get("/alerts", response_class=HTMLResponse)
def alerts_page(request: Request):
    return render(request, "alerts.html", cfg=alerts.get_config(), log=alerts.alert_log(), errors=[])


@app.post("/alerts")
async def alerts_save(request: Request):
    form = await request.form()
    errors = alerts.save_config(dict(form))
    if errors:
        return render(request, "alerts.html", cfg={**alerts.get_config(), **dict(form)}, log=alerts.alert_log(),
                      errors=errors)
    db.audit("alerts_settings_saved")
    return flash_redirect("/alerts", "Alert settings saved.")


@app.post("/alerts/test")
async def alerts_test():
    cfg = alerts.get_config()
    text = ("This is a test email from the PKFZ Network Monitor.\n\nIf you can read this, alerts are set up "
            "correctly. You will get an email when a device goes down, and another when it recovers.")
    err = await run_in_threadpool(alerts.send_logged, cfg, "[PKFZ Monitor] Test email", text)
    if err:
        return flash_redirect("/alerts", f"Test email failed: {err}", "error")
    return flash_redirect("/alerts", f"Test email sent to {cfg['alert_to']}. Check the inbox (and the spam folder).")


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------
@app.get("/credentials", response_class=HTMLResponse)
def credentials_page(request: Request):
    return render(request, "credentials.html", credentials=repo.list_credentials(), edit=None)


@app.get("/credentials/{cred_id}/edit", response_class=HTMLResponse)
def credential_edit(request: Request, cred_id: int):
    return render(request, "credentials.html", credentials=repo.list_credentials(), edit=repo.get_credential(cred_id))


@app.post("/credentials/save")
def credential_save(name: str = Form(...), username: str = Form(""), password: str = Form(""),
                    notes: str = Form(""), cred_id: str = Form("")):
    name = name.strip()
    if not name:
        return flash_redirect("/credentials", "Give the login profile a name.", "error")
    existing_id = int(cred_id) if cred_id.isdigit() else None
    clash = repo.get_credential_by_name(name)
    if clash and clash["id"] != existing_id:
        return flash_redirect("/credentials", f"A profile called {name} already exists.", "error")
    secret = vault.encrypt(password) if (password or existing_id is None) else None
    repo.save_credential(name, username.strip(), secret, notes.strip(), existing_id)
    db.audit("credential_saved", name)
    return flash_redirect("/credentials", f"Login profile {name} saved (password stored encrypted).")


@app.post("/credentials/{cred_id}/delete")
def credential_delete(cred_id: int):
    cred = repo.get_credential(cred_id)
    if cred:
        repo.delete_credential(cred_id)
        db.audit("credential_deleted", cred["name"])
    return flash_redirect("/credentials", "Login profile deleted. Devices that used it now have no login linked.")


@app.post("/api/credentials/{cred_id}/reveal")
def credential_reveal(cred_id: int):
    cred = repo.get_credential(cred_id)
    if not cred:
        return JSONResponse({"error": "not found"}, status_code=404)
    db.audit("password_viewed", cred["name"])
    return {"username": cred["username"], "password": vault.decrypt(cred["secret"])}


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------
@app.get("/discovery", response_class=HTMLResponse)
def discovery_page(request: Request, job: str = ""):
    return render(request, "discovery.html", job=discovery.get_job(job) if job else None, error="",
                  network="", ports=discovery.PORTS)


@app.post("/discovery")
def discovery_start(request: Request, network: str = Form(...)):
    try:
        job_id = discovery.start_scan(network)
    except ValueError as exc:
        return render(request, "discovery.html", job=None, error=str(exc), network=network, ports=discovery.PORTS)
    db.audit("discovery_scan", network)
    return RedirectResponse(f"/discovery?job={job_id}", status_code=303)


@app.get("/api/discovery/{job_id}")
def discovery_status(job_id: str):
    job = discovery.get_job(job_id)
    if not job:
        return JSONResponse({"error": "not found"}, status_code=404)
    return {k: job[k] for k in ("status", "done", "total", "error")} | {"found": len(job["results"])}


@app.post("/discovery/add")
async def discovery_add(request: Request):
    form = await request.form()
    job = discovery.get_job(form.get("job", ""))
    if not job:
        return flash_redirect("/discovery", "That scan has expired. Run it again.", "error")
    chosen = set(form.getlist("ip"))
    added = 0
    for host in job["results"]:
        if host["ip"] not in chosen or host["known"]:
            continue
        dtype = host["guess"]
        data = repo.device_defaults(dtype)
        base = f"{dtype.upper().replace('_', '-')}-{host['ip'].split('.')[-1]}"
        name, n = base, 2
        while repo.get_device_by_name(name):
            name, n = f"{base}-{n}", n + 1
        data.update(name=name, ip=host["ip"], mac=host["mac"], vendor=host["vendor"],
                    notes=f"Found by discovery. Web title: {host['title']}" if host["title"] else "Found by discovery")
        if 443 in host["open_ports"] and 80 not in host["open_ports"]:
            data.update(http_scheme="https", http_port=443)
        repo.save_device(data)
        added += 1
    db.audit("discovery_added", f"{added} devices from {job['network']}")
    monitor.trigger()
    return flash_redirect("/devices", f"Added {added} devices. Open each one to give it a proper name, "
                                      f"location and switch port.")


# ---------------------------------------------------------------------------
# draw.io
# ---------------------------------------------------------------------------
@app.get("/drawio", response_class=HTMLResponse)
def drawio_page(request: Request):
    return render(request, "drawio.html", result=None, token="", error="")


@app.post("/drawio/import", response_class=HTMLResponse)
async def drawio_import(request: Request, file: UploadFile):
    data = await file.read(drawio.MAX_FILE + 1)
    try:
        parsed = drawio.parse(data, file.filename or "")
    except drawio.DrawioError as exc:
        return render(request, "drawio.html", result=None, token="", error=str(exc))
    result = drawio.compare(parsed, repo.list_devices())
    result.update(parsed=parsed, filename=file.filename or "diagram")
    db.audit("drawio_read", f"{file.filename}: {len(parsed['nodes'])} shapes")
    return render(request, "drawio.html", result=result, token=drawio.remember(result), error="")


@app.post("/drawio/apply")
async def drawio_apply(request: Request):
    form = await request.form()
    result = drawio.recall(form.get("token", ""))
    if not result:
        return flash_redirect("/drawio", "That drawing has expired. Upload it again.", "error")
    add_keys, update_ids = set(form.getlist("add")), set(form.getlist("update"))
    added = updated = 0
    errors = []
    for item in result["new"]:
        n = item["node"]
        if n["key"] not in add_keys or not item["importable"]:
            continue
        if repo.get_device_by_name(n["name"]):
            errors.append(f"{n['name']}: a device with that name already exists.")
            continue
        data = repo.device_defaults(n["type"])
        v = item["drawn"]
        data.update(name=n["name"], ip=n["ip"], vlan=v["vlan"], location=v["location"],
                    uplink_switch=v["uplink_switch"], uplink_port=v["uplink_port"], mac=n["mac"],
                    vendor=n["vendor"], model=n["model"],
                    notes=f"Imported from {result['filename']}"
                          + (f"\nUplink cable (from the drawing): {n['cable']}" if n.get("cable") else ""))
        repo.save_device(data)
        added += 1
    for m in result["matched"]:
        d = m["device"]
        if str(d["id"]) not in update_ids or not m["diffs"]:
            continue
        current = repo.get_device(d["id"])
        if not current:
            continue
        data = {f: current[f] for f in repo.DEVICE_FIELDS}
        for diff in m["diffs"]:
            data[diff["field"]] = diff["drawing"]
        repo.save_device(data, d["id"])
        updated += 1
    db.audit("drawio_import", f"{added} added, {updated} updated from {result['filename']}")
    monitor.trigger()
    msg = f"Added {added} and updated {updated} device(s) from the drawing."
    if errors:
        msg += " Skipped: " + " ".join(errors)
    return flash_redirect("/devices", msg, "error" if errors and not (added or updated) else "ok")


@app.get("/drawio/export.drawio")
def drawio_export(status: int = 1, demo_devices: int = 0):
    devices = [d for d in repo.list_devices() if demo_devices or not d.get("demo_scenario")]
    xml = drawio.export(devices, with_status=bool(status))
    db.audit("drawio_export", f"{len(devices)} devices")
    stamp = db.now()[:10]
    return Response(xml, media_type="application/xml",
                    headers={"Content-Disposition": f"attachment; filename=pkfz-network-{stamp}.drawio"})


# ---------------------------------------------------------------------------
# Import / export
# ---------------------------------------------------------------------------
@app.get("/import", response_class=HTMLResponse)
def import_page(request: Request):
    return render(request, "import.html", report=None, ports_report=None, columns=csvio.COLUMNS,
                  documented=baseline.summary())


@app.post("/import", response_class=HTMLResponse)
async def import_submit(request: Request, file: UploadFile):
    raw = await file.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    report = csvio.import_csv(text)
    db.audit("csv_import", f"{report['added']} added, {report['updated']} updated")
    monitor.trigger()
    return render(request, "import.html", report=report, ports_report=None, columns=csvio.COLUMNS,
                  documented=baseline.summary())


@app.post("/import/ports", response_class=HTMLResponse)
async def import_ports(request: Request):
    form = await request.form()
    text = (form.get("text") or "").strip()
    upload = form.get("file")
    if not text and upload is not None and getattr(upload, "filename", ""):
        raw = await upload.read()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
    report = baseline.import_sheet(text) if text else {"switches": 0, "ports": 0, "unknown": [], "empty": [],
                                                       "nothing": True}
    monitor.trigger(read_switches=True)
    return render(request, "import.html", report=None, ports_report=report, columns=csvio.COLUMNS,
                  documented=baseline.summary())


@app.post("/import/ports/clear")
def import_ports_clear():
    baseline.clear_all()
    return flash_redirect("/import", "Documented port settings removed.")


@app.get("/import/template.csv")
def import_template():
    return Response(csvio.template_csv(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=device-template.csv"})


@app.get("/export/devices.csv")
def export_devices():
    db.audit("csv_export")
    return Response(csvio.export_csv(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=devices.csv"})


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    return render(request, "settings.html", interval=get_interval(), min_interval=config.MIN_CHECK_INTERVAL,
                  switch_interval=switchdata.get_switch_interval(), audit=repo.audit_log(100), min_len=MIN_PASSWORD_LENGTH,
                  data_dir=str(config.DATA_DIR))


@app.post("/settings/interval")
def settings_interval(interval: int = Form(...)):
    value = max(config.MIN_CHECK_INTERVAL, min(3600, interval))
    db.set_setting("check_interval", str(value))
    monitor.trigger()
    return flash_redirect("/settings", f"Devices will be checked every {value} seconds.")


@app.post("/settings/switch-interval")
def settings_switch_interval(interval: int = Form(...)):
    value = max(60, min(3600, interval))
    db.set_setting("switch_interval", str(value))
    return flash_redirect("/settings", f"Switches will be read every {value} seconds.")


@app.post("/settings/password")
def settings_password(old: str = Form(...), new: str = Form(...), confirm: str = Form(...)):
    if new != confirm:
        return flash_redirect("/settings", "The new passwords do not match.", "error")
    try:
        ok = vault.change_password(old, new)
    except ValueError as exc:
        return flash_redirect("/settings", str(exc), "error")
    if not ok:
        return flash_redirect("/settings", "The current master password is wrong.", "error")
    db.audit("master_password_changed")
    return flash_redirect("/settings", "Master password changed. All saved passwords were re-encrypted.")


@app.get("/api/status")
def api_status():
    return {"devices": [{k: d[k] for k in ("id", "name", "ip", "device_type", "status", "headline", "checked_at")}
                        for d in repo.list_devices()],
            "running": monitor.running_round, "last_round": monitor.last_round}
