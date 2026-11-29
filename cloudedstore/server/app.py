"""
CloudedStore — self-hosted personal cloud storage + instant public-link sharing.

A single-file FastAPI backend that also embeds the web dashboard UI.

Features
--------
* Multi-file upload with progress (handled by the frontend via XMLHttpRequest).
* File manager: list, download, delete.
* One-click public share links (`/s/{token}`), backed by a local JSON DB.
* Optional PIN protection for the admin dashboard (public share routes stay open).
* Optional Cloudflare Tunnel (`cloudflared`) launch for a public trycloudflare.com URL.

Run directly:
    python app.py            # http://0.0.0.0:8000
or via the installers:
    ./install.sh   /   install.bat
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import uvicorn
from fastapi import (
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

BASE_DIR = Path(os.environ.get("CLOUDESTORE_HOME", Path.home() / "CloudedStore")).resolve()
UPLOAD_DIR = BASE_DIR / "uploads"
PUBLIC_LINKS_DIR = BASE_DIR / "public_links"
CONFIG_FILE = BASE_DIR / "config.json"
LINKS_FILE = PUBLIC_LINKS_DIR / "links.json"

HOST = os.environ.get("CLOUDESTORE_HOST", "0.0.0.0")
PORT = int(os.environ.get("CLOUDESTORE_PORT", "8000"))

MAX_UPLOAD_BYTES = int(os.environ.get("CLOUDESTORE_MAX_UPLOAD", str(5 * 1024 * 1024 * 1024)))

DEFAULT_CONFIG = {
    "pin": "",
    "tunnel": False,
    "tunnel_url": "",
}


def ensure_storage() -> None:
    """Create the clean local directory structure on startup."""
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    PUBLIC_LINKS_DIR.mkdir(parents=True, exist_ok=True)
    if not CONFIG_FILE.exists():
        CONFIG_FILE.write_text(json.dumps(DEFAULT_CONFIG, indent=2), encoding="utf-8")
    if not LINKS_FILE.exists():
        LINKS_FILE.write_text(json.dumps({}, indent=2), encoding="utf-8")


def load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return dict(DEFAULT_CONFIG)


def save_config(config: dict) -> None:
    CONFIG_FILE.write_text(json.dumps(config, indent=2), encoding="utf-8")


def load_links() -> dict:
    try:
        return json.loads(LINKS_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def save_links(links: dict) -> None:
    LINKS_FILE.write_text(json.dumps(links, indent=2), encoding="utf-8")


def new_token() -> str:
    """Return a unique, URL-safe 8-character share token."""
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def is_valid_token(token: str) -> bool:
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
    return len(token) == 8 and all(c in allowed for c in token)


def local_ip() -> str:
    """Best-effort local LAN IP for display purposes."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def sanitize_filename(name: str) -> str:
    """Keep filenames safe for the filesystem without mangling them."""
    name = os.path.basename(name.replace("\\", "/"))
    name = name.replace("\x00", "")
    name = name.strip().strip(".")
    if not name:
        name = "file"
    return name


def file_metadata(path: Path) -> dict:
    stat = path.stat()
    return {
        "filename": path.name,
        "size": stat.st_size,
        "uploaded_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
        "share_token": None,
    }


def require_pin(pin: Optional[str], config: dict) -> None:
    configured = (config.get("pin") or "").strip()
    if configured and pin != configured:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing PIN",
        )


# ---------------------------------------------------------------------------
# Cloudflare Tunnel helpers (optional)
# ---------------------------------------------------------------------------

_tunnel_process: Optional[subprocess.Popen] = None


def find_cloudflared() -> Optional[str]:
    return shutil.which("cloudflared")


def start_tunnel() -> tuple[bool, str]:
    """Start a cloudflared quick tunnel and return (success, url)."""
    global _tunnel_process
    cloudflared = find_cloudflared()
    if not cloudflared:
        return False, "cloudflared is not installed. Run install.sh or install.bat first."

    if _tunnel_process and _tunnel_process.poll() is None:
        return True, _current_tunnel_url()

    try:
        _tunnel_process = subprocess.Popen(
            [
                cloudflared,
                "tunnel",
                "--url",
                f"http://localhost:{PORT}",
                "--no-autoupdate",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
    except OSError as exc:
        return False, f"Failed to start cloudflared: {exc}"

    url = _wait_for_tunnel(timeout=45)
    return bool(url), url or "cloudflared started but no URL was detected yet."


def _wait_for_tunnel(timeout: int = 45) -> str:
    """Parse the trycloudflare.com URL out of cloudflared stdout."""
    assert _tunnel_process is not None and _tunnel_process.stdout is not None
    deadline = time.time() + timeout
    buffer = ""
    while time.time() < deadline:
        if _tunnel_process.poll() is not None:
            break
        line = _tunnel_process.stdout.readline()
        if not line:
            continue
        buffer += line
        if "https://" in line and "trycloudflare.com" in line:
            url = line.strip().split("https://", 1)[1].split()[0]
            return f"https://{url}"
    for url_candidate in buffer.splitlines():
        if "trycloudflare.com" in url_candidate and "https://" in url_candidate:
            return url_candidate.strip()
    return ""


def _current_tunnel_url() -> str:
    config = load_config()
    return config.get("tunnel_url") or ""


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(_: FastAPI):
    ensure_storage()
    yield


app = FastAPI(
    title="CloudedStore",
    version="1.0.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)


class PINPayload(BaseModel):
    pin: str


class PINUpdate(BaseModel):
    pin: str


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse(DASHBOARD_HTML)


@app.get("/api/status")
def api_status() -> dict:
    config = load_config()
    lan = local_ip()
    return {
        "name": "CloudedStore",
        "port": PORT,
        "lan_url": f"http://{lan}:{PORT}",
        "local_url": f"http://localhost:{PORT}",
        "pin_enabled": bool((config.get("pin") or "").strip()),
        "tunnel_enabled": bool(config.get("tunnel")),
        "tunnel_url": config.get("tunnel_url") or "",
        "storage": str(BASE_DIR),
    }


@app.get("/api/files")
def api_files(pin: Optional[str] = Header(default=None)) -> dict:
    config = load_config()
    require_pin(pin, config)
    links = load_links()
    files = []
    for path in sorted(UPLOAD_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not path.is_file():
            continue
        meta = file_metadata(path)
        meta["share_token"] = links.get(path.name)
        files.append(meta)
    return {"files": files, "config": {"pin_enabled": bool((config.get("pin") or "").strip())}}


@app.post("/api/upload")
async def api_upload(
    file: UploadFile = File(...),
    pin: Optional[str] = Form(default=None),
) -> JSONResponse:
    config = load_config()
    require_pin(pin, config)

    safe_name = sanitize_filename(file.filename or "upload.bin")
    target = UPLOAD_DIR / safe_name

    written = 0
    try:
        with target.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=f"File exceeds the {MAX_UPLOAD_BYTES} byte limit.",
                    )
                out.write(chunk)
    except HTTPException:
        raise
    except OSError as exc:
        if target.exists():
            target.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"Upload failed: {exc}")
    finally:
        await file.close()

    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content={"ok": True, "filename": safe_name, "size": written},
    )


@app.get("/api/download")
def api_download(filename: str, pin: Optional[str] = Header(default=None)):
    config = load_config()
    require_pin(pin, config)

    safe_name = sanitize_filename(filename)
    target = UPLOAD_DIR / safe_name
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(path=str(target), filename=safe_name, media_type="application/octet-stream")


@app.post("/api/share/{filename}")
def api_share(filename: str, pin: Optional[str] = Header(default=None)) -> dict:
    config = load_config()
    require_pin(pin, config)

    safe_name = sanitize_filename(filename)
    target = UPLOAD_DIR / safe_name
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    links = load_links()
    token = new_token()
    while token in links.values() or not is_valid_token(token):
        token = new_token()

    links[safe_name] = token
    save_links(links)
    return {"ok": True, "filename": safe_name, "token": token, "url": f"/s/{token}"}


@app.delete("/api/files/{filename}")
def api_delete(filename: str, pin: Optional[str] = Header(default=None)) -> dict:
    config = load_config()
    require_pin(pin, config)

    safe_name = sanitize_filename(filename)
    target = UPLOAD_DIR / safe_name
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    target.unlink(missing_ok=True)

    links = load_links()
    links.pop(safe_name, None)
    save_links(links)
    return {"ok": True, "filename": safe_name}


@app.post("/api/pin")
def api_set_pin(payload: PINUpdate, pin: Optional[str] = Header(default=None)) -> dict:
    config = load_config()
    require_pin(pin, config)
    new_pin = payload.pin.strip()
    config["pin"] = new_pin
    save_config(config)
    return {"ok": True, "pin_enabled": bool(new_pin)}


@app.post("/api/pin/toggle")
def api_toggle_pin(payload: PINPayload, pin: Optional[str] = Header(default=None)) -> dict:
    config = load_config()
    require_pin(pin, config)
    enabled = not bool((config.get("pin") or "").strip())
    config["pin"] = payload.pin.strip() if enabled else ""
    save_config(config)
    return {"ok": True, "pin_enabled": enabled}


@app.post("/api/tunnel/start")
def api_tunnel_start(pin: Optional[str] = Header(default=None)) -> dict:
    config = load_config()
    require_pin(pin, config)
    ok, url = start_tunnel()
    config["tunnel"] = ok
    config["tunnel_url"] = url if ok else config.get("tunnel_url", "")
    save_config(config)
    return {"ok": ok, "url": url}


@app.post("/api/tunnel/stop")
def api_tunnel_stop(pin: Optional[str] = Header(default=None)) -> dict:
    config = load_config()
    require_pin(pin, config)
    global _tunnel_process
    if _tunnel_process and _tunnel_process.poll() is None:
        _tunnel_process.terminate()
        try:
            _tunnel_process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _tunnel_process.kill()
    _tunnel_process = None
    config["tunnel"] = False
    config["tunnel_url"] = ""
    save_config(config)
    return {"ok": True}


@app.get("/s/{token}")
def public_download(token: str):
    """Public download route — no PIN required, only a valid link token."""
    if not is_valid_token(token):
        raise HTTPException(status_code=404, detail="Link not found")

    links = load_links()
    filename = next((name for name, tok in links.items() if tok == token), None)
    if filename is None:
        raise HTTPException(status_code=404, detail="Link not found")

    target = UPLOAD_DIR / filename
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File no longer exists")

    return FileResponse(
        path=str(target),
        filename=filename,
        media_type="application/octet-stream",
    )


# ---------------------------------------------------------------------------
# Embedded dashboard UI
# ---------------------------------------------------------------------------

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CloudedStore</title>
<style>
  :root{
    --bg:#0b0f17; --panel:#121826; --panel2:#171f31; --line:#232c42;
    --text:#e6ebf5; --muted:#8b97b1; --accent:#5b8cff; --accent2:#38d39f;
    --danger:#ff5c7a; --radius:14px;
  }
  *{box-sizing:border-box}
  body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
       background:radial-gradient(1200px 600px at 70% -10%,#1a2238 0%,var(--bg) 55%);color:var(--text);min-height:100vh}
  .wrap{max-width:1080px;margin:0 auto;padding:28px 18px 80px}
  header{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap}
  .brand{display:flex;align-items:center;gap:12px}
  .logo{width:42px;height:42px;border-radius:12px;background:linear-gradient(135deg,var(--accent),var(--accent2));
        display:grid;place-items:center;font-weight:800;color:#06122b}
  h1{font-size:20px;margin:0}
  .sub{color:var(--muted);font-size:13px;margin-top:2px}
  .status{font-size:12px;color:var(--muted);display:flex;gap:10px;align-items:center;flex-wrap:wrap}
  .pill{background:var(--panel);border:1px solid var(--line);border-radius:999px;padding:5px 11px}
  .card{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);padding:20px;margin-top:20px}
  .card h2{margin:0 0 4px;font-size:15px;letter-spacing:.3px}
  .hint{color:var(--muted);font-size:13px;margin:0 0 16px}
  .drop{border:2px dashed var(--line);border-radius:var(--radius);padding:34px 18px;text-align:center;cursor:pointer;
        transition:.15s;color:var(--muted);background:var(--panel2)}
  .drop:hover,.drop.over{border-color:var(--accent);color:var(--text);background:#1a2340}
  input[type=file]{display:none}
  .progress{height:10px;background:var(--panel2);border-radius:999px;overflow:hidden;margin-top:14px;display:none}
  .progress>div{height:100%;width:0;background:linear-gradient(90deg,var(--accent),var(--accent2));transition:width .15s}
  table{width:100%;border-collapse:collapse;font-size:14px}
  th{text-align:left;color:var(--muted);font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.5px;
     padding:10px 8px;border-bottom:1px solid var(--line)}
  td{padding:12px 8px;border-bottom:1px solid var(--line);vertical-align:middle}
  tr:last-child td{border-bottom:none}
  .fname{font-weight:600;word-break:break-all}
  .fmeta{color:var(--muted);font-size:12px;margin-top:3px}
  button{cursor:pointer;border:1px solid var(--line);background:var(--panel2);color:var(--text);
         padding:8px 13px;border-radius:10px;font-size:13px;transition:.15s}
  button:hover{border-color:var(--accent);background:#1c2748}
  button.primary{background:linear-gradient(135deg,var(--accent),#4f77e6);border:none;color:#06122b;font-weight:700}
  button.primary:hover{filter:brightness(1.08)}
  button.danger:hover{border-color:var(--danger);color:var(--danger)}
  .empty{color:var(--muted);text-align:center;padding:26px 0}
  .toast{position:fixed;bottom:24px;left:50%;transform:translateX(-50%) translateY(20px);
         background:var(--panel2);border:1px solid var(--line);padding:11px 18px;border-radius:12px;
         opacity:0;pointer-events:none;transition:.25s;font-size:14px;z-index:50}
  .toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
  .pinbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:16px}
  .pinbar input{background:var(--panel2);border:1px solid var(--line);color:var(--text);border-radius:10px;
                padding:9px 12px;font-size:14px;width:170px}
  .login{max-width:340px;margin:70px auto}
  .err{color:var(--danger);font-size:13px;margin-top:10px;min-height:18px}
  .mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <div class="logo">CS</div>
      <div>
        <h1>CloudedStore</h1>
        <div class="sub">Your self-hosted cloud · PC, Termux &amp; Android</div>
      </div>
    </div>
    <div class="status" id="status"><span class="pill">connecting…</span></div>
  </header>

  <div class="card" id="loginCard" style="display:none">
    <h2>Dashboard locked</h2>
    <p class="hint">A PIN is enabled. Enter it to manage your files.</p>
    <input id="loginPin" type="password" placeholder="Enter PIN" onkeydown="if(event.key==='Enter')login()">
    <button class="primary" onclick="login()" style="margin-left:10px">Unlock</button>
    <div class="err" id="loginErr"></div>
  </div>

  <div id="main" style="display:none">
    <div class="card">
      <h2>Upload</h2>
      <p class="hint">Drag &amp; drop files here, or click to choose.</p>
      <div class="drop" id="drop">Drop files here to upload</div>
      <input type="file" id="fileInput" multiple>
      <div class="progress" id="progress"><div id="progressBar"></div></div>
      <div class="pinbar">
        <input id="newPin" type="password" placeholder="New PIN (optional)">
        <button id="savePinBtn" onclick="setPin()">Set / Update PIN</button>
        <button id="clearPinBtn" onclick="clearPin()">Remove PIN</button>
      </div>
    </div>

    <div class="card">
      <h2>Your files</h2>
      <p class="hint">Download or generate a public share link — the link works for anyone, no PIN needed.</p>
      <div id="tableWrap"></div>
    </div>

    <div class="card">
      <h2>Public tunnel</h2>
      <p class="hint">Optional: expose this device to the internet with a free Cloudflare Tunnel (needs <span class="mono">cloudflared</span>).</p>
      <div id="tunnelUrl" class="mono" style="color:var(--accent2);word-break:break-all;margin-bottom:12px"></div>
      <button id="tunnelBtn" onclick="toggleTunnel()">Start Cloudflare Tunnel</button>
    </div>
  </div>
</div>
<div class="toast" id="toast"></div>

<script>
let PIN = null;

const $ = id => document.getElementById(id);
const toast = msg => { const t=$('toast'); t.textContent=msg; t.classList.add('show');
  setTimeout(()=>t.classList.remove('show'),1900); };

async function api(path, opts={}) {
  const headers = Object.assign({}, opts.headers||{});
  if (PIN) headers['pin'] = PIN;
  const res = await fetch(path, Object.assign({}, opts, {headers}));
  if (res.status === 401) { showLogin(); throw new Error('PIN required'); }
  if (!res.ok) { const d = await res.json().catch(()=>({detail:res.statusText}));
    throw new Error(d.detail||'Request failed'); }
  return res.json();
}

async function loadStatus() {
  try {
    const s = await fetch('/api/status').then(r=>r.json());
    const el = $('status');
    el.innerHTML = `<span class="pill">${s.lan_url}</span>` +
      (s.pin_enabled ? `<span class="pill">PIN on</span>` : `<span class="pill">No PIN</span>`) +
      (s.tunnel_enabled ? `<span class="pill">Tunnel on</span>` : '');
    if (s.tunnel_enabled) $('tunnelUrl').textContent = s.tunnel_url;
    if (s.pin_enabled && !PIN) { showLogin(); return; }
    $('main').style.display = '';
    $('status').style.display = '';
    await loadFiles();
  } catch(e) { el.innerHTML = `<span class="pill">offline</span>`; }
}

function showLogin(){ $('loginCard').style.display=''; $('main').style.display='none'; }
function hideLogin(){ $('loginCard').style.display='none'; $('main').style.display=''; loadFiles(); }

async function login(){
  const pin = $('loginPin').value;
  $('loginErr').textContent='';
  try { PIN = pin; await loadFiles(); hideLogin(); }
  catch(e){ $('loginErr').textContent = 'Wrong PIN, try again.'; PIN=null; }
}

async function loadFiles(){
  try {
    const data = await api('/api/files');
    const files = data.files || [];
    const wrap = $('tableWrap');
    if (!files.length) { wrap.innerHTML = '<div class="empty">No files yet — upload something above.</div>'; return; }
    wrap.innerHTML = `<table><thead><tr>
        <th>File</th><th>Size</th><th>Uploaded</th><th>Share link</th><th></th></tr></thead><tbody>` +
      files.map(f => `<tr>
        <td><div class="fname">${escapeHtml(f.filename)}</div>
            <div class="fmeta">${fmtSize(f.size)}</div></td>
        <td>${fmtSize(f.size)}</td>
        <td class="fmeta">${fmtTime(f.uploaded_at)}</td>
        <td>${f.share_token ? `<span class="mono" style="color:var(--accent2)">/s/${f.share_token}</span>
             <button onclick="copyLink('${escapeJs(f.filename)}')" style="margin-left:8px">Copy</button>`
             : `<button onclick="shareFile('${escapeJs(f.filename)}')">Generate</button>`}</td>
        <td style="white-space:nowrap">
          <a href="/api/download?filename=${encodeURIComponent(f.filename)}" style="text-decoration:none">
            <button>Download</button></a>
          <button class="danger" onclick="deleteFile('${escapeJs(f.filename)}')">Delete</button>
        </td></tr>`).join('') + `</tbody></table>`;
  } catch(e){ /* ignore silent */ }
}

function escapeHtml(s){ return s.replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
function escapeJs(s){ return s.replace(/'/g, "\\'"); }
function fmtSize(b){ if(b<1024) return b+' B'; const u=['KB','MB','GB','TB']; let i=-1;
  do{b/=1024;i++}while(b>=1024&&i<u.length-1); return b.toFixed(1)+' '+u[i]; }
function fmtTime(iso){ try{ return new Date(iso).toLocaleString(); }catch(e){ return ''; } }

/* ---- upload with real progress ---- */
const drop=$('drop'), fileInput=$('fileInput');
drop.onclick = () => fileInput.click();
drop.ondragover = e=>{e.preventDefault();drop.classList.add('over');};
drop.ondragleave = ()=>drop.classList.remove('over');
drop.ondrop = e=>{ e.preventDefault(); drop.classList.remove('over');
  if(e.dataTransfer.files.length) uploadAll(e.dataTransfer.files); };
fileInput.onchange = ()=>{ if(fileInput.files.length) uploadAll(fileInput.files); };

async function uploadAll(list){
  $('progress').style.display='block';
  $('progressBar').style.width='0%';
  let done=0;
  for (const file of list){
    const fd = new FormData();
    fd.append('file', file);
    if (PIN) fd.append('pin', PIN);
    const xhr = new XMLHttpRequest();
    xhr.open('POST','/api/upload');
    xhr.upload.onprogress = e=>{
      if(e.lengthComputable){
        const total = list.length, frac = (done + e.loaded/e.total)/total;
        $('progressBar').style.width = Math.min(100, frac*100)+'%';
      }
    };
    xhr.onload = ()=>{ done++;
      if(xhr.status===201){ toast('Uploaded: '+file.name); loadFiles(); }
      else { toast('Failed: '+file.name); }
      if(done===list.length) $('progress').style.display='none';
    };
    xhr.onerror = ()=>{ done++; toast('Error uploading: '+file.name);
      if(done===list.length) $('progress').style.display='none'; };
    xhr.send(fd);
  }
}

async function shareFile(filename){
  try { const r = await api('/api/share/'+encodeURIComponent(filename),{method:'POST'});
    toast('Link created: /s/'+r.token); loadFiles(); }
  catch(e){ toast(e.message); }
}

async function copyLink(filename){
  try { const r = await api('/api/share/'+encodeURIComponent(filename),{method:'POST'});
    const url = location.origin + '/s/' + r.token;
    await navigator.clipboard.writeText(url);
    toast('Copied: '+url); loadFiles(); }
  catch(e){ toast(e.message); }
}

async function deleteFile(filename){
  if(!confirm('Delete "'+filename+'" and revoke its share link?')) return;
  try { await api('/api/files/'+encodeURIComponent(filename),{method:'DELETE'});
    toast('Deleted'); loadFiles(); }
  catch(e){ toast(e.message); }
}

async function setPin(){
  const pin = $('newPin').value;
  try { await api('/api/pin',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({pin})});
    toast('PIN saved'); $('newPin').value=''; PIN = pin || null; loadStatus(); }
  catch(e){ toast(e.message); }
}

async function clearPin(){
  try { await api('/api/pin',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({pin:''})});
    toast('PIN removed'); PIN=null; loadStatus(); }
  catch(e){ toast(e.message); }
}

async function toggleTunnel(){
  const btn=$('tunnelBtn'); btn.disabled=true; btn.textContent='Starting…';
  try {
    const r = await api('/api/tunnel/start',{method:'POST'});
    if(r.ok){ $('tunnelUrl').textContent=r.url; toast('Tunnel live'); btn.textContent='Stop Tunnel';
      $('status').insertAdjacentHTML('beforeend',`<span class="pill">Tunnel on</span>`); }
    else { toast(r.url||'Tunnel failed'); btn.disabled=false; btn.textContent='Start Cloudflare Tunnel'; }
  } catch(e){ toast(e.message); btn.disabled=false; btn.textContent='Start Cloudflare Tunnel'; }
}

loadStatus();
</script>
</body>
</html>
"""


def main() -> None:
    ensure_storage()
    print("=" * 58)
    print("  CloudedStore — your self-hosted personal cloud")
    print("=" * 58)
    print(f"  Storage : {BASE_DIR}")
    print(f"  Uploads : {UPLOAD_DIR}")
    print(f"  Links   : {LINKS_FILE}")
    print(f"  Local   : http://localhost:{PORT}")
    print(f"  LAN     : http://{local_ip()}:{PORT}")
    print("=" * 58)
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")


if __name__ == "__main__":
    main()
