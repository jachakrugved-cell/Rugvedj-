#!/usr/bin/env bash
#
# CloudedStore — one-click installer for Linux / macOS / Android (Termux).
# Creates the storage structure, installs Python deps + cloudflared, then
# starts the FastAPI server and prints local + public (tunnel) URLs.
#
set -euo pipefail

# ---- paths ------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER_DIR="${SCRIPT_DIR}/server"
export CLOUDEDSTORE_HOME="${CLOUDEDSTORE_HOME:-$HOME/CloudedStore}"
export CLOUDEDSTORE_PORT="${CLOUDEDSTORE_PORT:-8000}"
PORT="${CLOUDEDSTORE_PORT}"

is_termux=0
if [[ -n "${PREFIX:-}" && "${PREFIX}" == *"com.termux"* ]]; then
  is_termux=1
fi

hr() { printf '%.0s-' {1..56}; echo; }

# ---- detect python -----------------------------------------------------------
if [[ $is_termux -eq 1 ]]; then
  PYTHON="${PYTHON:-python}"
else
  if command -v python3 >/dev/null 2>&1; then PYTHON="${PYTHON:-python3}"
  elif command -v python >/dev/null 2>&1; then PYTHON="${PYTHON:-python}"
  else
    echo "[!] Python 3 is required. Install it and re-run this script."
    exit 1
  fi
fi

hr
echo "  CloudedStore installer"
hr
echo "  Python : $($PYTHON --version 2>&1)"

# ---- create storage structure ------------------------------------------------
echo "  Creating storage at: $CLOUDEDSTORE_HOME"
mkdir -p "$CLOUDEDSTORE_HOME/uploads" "$CLOUDEDSTORE_HOME/public_links"
if [[ ! -f "$CLOUDEDSTORE_HOME/config.json" ]]; then
  printf '{\n  "pin": "",\n  "tunnel": false,\n  "tunnel_url": ""\n}\n' \
    > "$CLOUDEDSTORE_HOME/config.json"
fi
if [[ ! -f "$CLOUDEDSTORE_HOME/public_links/links.json" ]]; then
  echo '{}' > "$CLOUDEDSTORE_HOME/public_links/links.json"
fi

# ---- python deps --------------------------------------------------------------
if ! "$PYTHON" -c "import fastapi, uvicorn, aiofiles, multipart" >/dev/null 2>&1; then
  echo "  Installing Python dependencies…"
  if "$PYTHON" -m pip --version >/dev/null 2>&1; then
    "$PYTHON" -m pip install --disable-pip-version-check -q \
      -r "$SERVER_DIR/requirements.txt"
  elif [[ $is_termux -eq 1 ]]; then
    pkg install -y python
    "$PYTHON" -m pip install --disable-pip-version-check -q \
      -r "$SERVER_DIR/requirements.txt"
  else
    echo "[!] pip is missing. Install it:  $PYTHON -m ensurepip"
    exit 1
  fi
else
  echo "  Python dependencies already satisfied."
fi

# ---- cloudflared (optional) ----------------------------------------------------
if ! command -v cloudflared >/dev/null 2>&1; then
  echo "  Installing cloudflared (for public tunnels)…"
  if [[ $is_termux -eq 1 ]]; then
    pkg install -y cloudflared 2>/dev/null || true
  elif [[ "$(uname -s)" == "Darwin" ]]; then
    if command -v brew >/dev/null 2>&1; then
      brew install cloudflared
    else
      curl -L --proto '=https' --tlsv1.2 -sS https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-darwin-universal -o /tmp/cloudflared
      chmod +x /tmp/cloudflared && sudo mv /tmp/cloudflared /usr/local/bin/cloudflared
    fi
  else
    ARCH="$(uname -m)"
    case "$ARCH" in
      x86_64)  CF_ARCH="amd64" ;;
      aarch64) CF_ARCH="arm64" ;;
      armv7l)  CF_ARCH="arm"   ;;
      *)       CF_ARCH="amd64" ;;
    esac
    curl -L --proto '=https' --tlsv1.2 -sS \
      "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${CF_ARCH}" \
      -o /tmp/cloudflared
    chmod +x /tmp/cloudflared
    if sudo -n true 2>/dev/null; then
      sudo mv /tmp/cloudflared /usr/local/bin/cloudflared
    else
      mkdir -p "$HOME/.local/bin"
      mv /tmp/cloudflared "$HOME/.local/bin/cloudflared"
      export PATH="$HOME/.local/bin:$PATH"
      echo "  cloudflared installed to ~/.local/bin — add it to your PATH."
    fi
  fi
  command -v cloudflared >/dev/null 2>&1 && echo "  cloudflared ready." || echo "  [!] cloudflared install skipped (tunnel feature will be unavailable)."
else
  echo "  cloudflared already installed."
fi

# ---- start server ---------------------------------------------------------------
LOCAL_IP="$("$PYTHON" - "$CLOUDEDSTORE_PORT" <<'PY'
import socket, sys
port = int(sys.argv[1])
try:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.connect(("8.8.8.8", 80))
    print(s.getsockname()[0])
    s.close()
except OSError:
    print("127.0.0.1")
PY
)"

hr
echo "  CloudedStore is ready."
hr
echo "  Local URL : http://localhost:${PORT}"
echo "  LAN URL   : http://${LOCAL_IP}:${PORT}"
echo "  Storage   : ${CLOUDEDSTORE_HOME}"
echo
echo "  Open the LAN URL on any device on the same network, or press Ctrl+C"
echo "  to stop. A public trycloudflare.com link can be generated from the"
echo "  dashboard's 'Public tunnel' card."
hr

cd "$SERVER_DIR"
exec "$PYTHON" app.py
