# ☁️ CloudedStore

**A self-hosted personal cloud storage and instant public-link sharing service**
that runs on your PC, on Android via **Termux**, and as a **direct-install Android
APK**. No accounts, no subscription — your files stay on your own device, and a
share link makes any file downloadable by anyone on the internet.

```
                         ┌───────────────────────────────────────────┐
                         │                CloudedStore                │
                         │                                            │
   install.sh / .bat ──▶ │  FastAPI  ──▶  uploads/   ┌─ upload ──┐  │
   (PC / Termux)         │   :8000  ──▶  links.json  │  manager  │  │
                         │            ──▶  /s/{token} │  + share  │  │
   CloudedStore.apk ────▶ │            (public)       └───────────┘  │
   (Android app)         │   optional: cloudflared → trycloudflare.com│
                         └───────────────────────────────────────────┘
```

## ✨ What it does

- **Zero-friction install** — one script on PC/Termux, or a single APK on Android.
- **Automatic storage** — on startup it creates `~/CloudedStore/uploads/`,
  `~/CloudedStore/public_links/` and `~/CloudedStore/config.json`.
- **Modern dashboard** — drag-and-drop multi-file upload with a live progress
  bar, file list (size, time, download, delete) and one-click share links.
- **Instant public links** — `/s/x9a7b2` style tokens backed by a local JSON DB;
  optional **Cloudflare Tunnel** so the link is reachable from the internet.
- **Optional PIN** — lock the admin dashboard while public share links stay open.
- **Android node** — the APK can connect to any server URL *or* run a built-in
  NanoHTTPD server so the phone itself is the cloud.

## 📁 Repository layout

```
cloudedstore/
├── server/
│   ├── app.py               # FastAPI backend + embedded dashboard UI
│   └── requirements.txt
├── install.sh               # Linux / macOS / Termux one-click installer
├── install.bat              # Windows installer
├── android-app/             # Native Kotlin wrapper (Gradle project)
│   ├── settings.gradle.kts
│   ├── build.gradle.kts
│   ├── gradle.properties
│   └── app/
│       ├── build.gradle.kts
│       └── src/main/
│           ├── AndroidManifest.xml
│           ├── java/com/cloudedstore/app/
│           │   ├── MainActivity.kt     # WebView + file chooser + connection UI
│           │   └── LocalServer.kt      # embedded NanoHTTPD file/share server
│           └── res/
└── README.md
.github/workflows/build-apk.yml   # APK builder → GitHub Releases on v* tags
```

## 🚀 Install & run (PC / Termux)

**Linux / macOS / Termux:**

```bash
git clone <this-repo> cloudedstore && cd cloudedstore
chmod +x install.sh
./install.sh
```

The installer creates the storage folders, installs Python dependencies and
`cloudflared`, then starts the server and prints:

```
  Local URL : http://localhost:8000
  LAN URL   : http://192.168.x.x:8000
```

Open the LAN URL on any device on the same network. To generate a public
`trycloudflare.com` link, click **“Start Cloudflare Tunnel”** in the dashboard.

**Windows:**

```bat
git clone <this-repo> cloudedstore
cd cloudedstore
install.bat
```

**Manual run (any platform with Python 3):**

```bash
cd cloudedstore/server
pip install -r requirements.txt
python app.py            # or: uvicorn app:app --host 0.0.0.0 --port 8000
```

## 📱 Android (direct APK)

Download **`CloudedStore.apk`** from the [GitHub Releases](../../releases) page and
install it (enable *Install unknown apps* for the source you downloaded from).

On first launch the app creates `CloudedStore/uploads` and
`CloudedStore/public_links` in its own storage and automatically starts an
**embedded local server**, so the phone is a cloud node with no Termux needed.
You can also paste any local/tunnel server URL and tap **Connect**.

> Building your own APK: push a `v*` tag (see below) — the GitHub Action compiles
> and attaches `CloudedStore.apk` to the release automatically.

## 🔌 API

| Method | Endpoint | Description |
| ------ | -------- | ----------- |
| `GET`  | `/` | Web dashboard UI |
| `GET`  | `/api/status` | Server URLs + config state |
| `GET`  | `/api/files` | List files + active share tokens |
| `POST` | `/api/upload` | Multi-file upload to `uploads/` |
| `GET`  | `/api/download?filename=` | Dashboard download |
| `POST` | `/api/share/{filename}` | Create/rotate an 8-char share token |
| `DELETE` | `/api/files/{filename}` | Delete file + revoke its link |
| `POST` | `/api/pin` | Set / update / clear the dashboard PIN |
| `POST` | `/api/tunnel/start` · `/api/tunnel/stop` | Manage Cloudflare Tunnel |
| `GET`  | `/s/{token}` | **Public** download route (no PIN) |

When a PIN is enabled, send it as the `pin` header (or `pin` form field on
upload). Public `/s/{token}` routes are always open.

## 🔐 Security notes

- Files live only on your device under `~/CloudedStore/uploads`.
- Share tokens are 8 random URL-safe characters; deleting a file revokes its link.
- The optional PIN protects the **admin dashboard only** — anyone with a valid
  `/s/{token}` link can still download.
- The Cloudflare Tunnel is a quick (no-config) tunnel; for production hardening
  use a named tunnel with an access policy, and consider HTTPS/auth at the edge.
- The Android app uses a `FileProvider` only to hand picked files to the WebView;
  cleartext HTTP is allowed only so it can talk to local/embedded servers.

## ☁️ Deploy to the cloud (real public link)

GitHub hosts the **code**, not a running server. To get a live `https://project.com`
dashboard, deploy this repo to a free cloud host that runs the Python server.

**Render (easiest, one-click from GitHub):**

1. Sign up at [render.com](https://render.com) (free).
2. Create a new **Web Service** and connect your public GitHub repo
   (`jachakrugved-cell/Rugvedj-`).
3. Render reads `cloudedstore/render.yaml` automatically — click **Deploy**.
4. When it's up, you get a real link like:
   ```
   https://cloudedstore-xxxxx.onrender.com
   ```
   Open it and you have the full dashboard — uploads, share links, everything.

> The repo also includes a `Dockerfile`, so you can deploy to **Fly.io**,
> **Railway**, **Google Cloud Run**, or any VPS with one command:
> ```bash
> docker build -t cloudedstore ./cloudedstore
> docker run -d -p 8000:8000 -v cloudedstore-data:/data cloudedstore
> ```

> ⚠️ Free tiers have limits (e.g. Render free = 512 MB disk, sleeps when idle).
> For a heavy/always-on cloud, use a paid plan or a VPS.

## 🏗️ Build & release your first APK

1. Commit and push the project:

   ```bash
   git add .
   git commit -m "Add CloudedStore: self-hosted cloud + share links"
   git push origin arena/57f3a093-rugvedj
   ```

2. Tag and push the tag to trigger the workflow:

   ```bash
   git tag -a v1.0.0 -m "CloudedStore v1.0.0"
   git push origin v1.0.0
   ```

3. Wait for the **“Build CloudedStore APK”** Action to finish, then open the
   created **GitHub Release** — `CloudedStore.apk` is attached as a download.
   (You can also run the workflow manually from the *Actions* tab via
   **workflow_dispatch**.)

## 📜 License

See the repository [LICENSE](../LICENSE).
