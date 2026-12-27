# Music

Personal CLI tool for managing a music library between **Yandex Music** and **YouTube Music**, plus bulk downloading of playlists and liked tracks to local MP3 files.

It can:

- Transfer liked tracks from Yandex Music to YouTube Music (search + like).
- Keep YouTube Music playlists organized by artist using a YAML map (`data/playlists_map.yaml`).
- Keep Yandex Music playlists organized by artist using a YAML map (`data/yamusic.yaml`).
- Download YouTube Music playlists as MP3 via [yt-dlp](https://github.com/yt-dlp/yt-dlp).
- Save **synced lyrics** (an `.lrc` sidecar) next to YouTube Music downloads, so Android players show a clickable, following transcript.
- Download Yandex Music playlists / liked tracks as MP3 via the `yandex-music` API.
- Track already-downloaded tracks per playlist with `track_map_*.yaml` files (resumable downloads).
- Optional **Buildin.ai** integration over MCP (OAuth login, generic tool browser) as a foundation for music ↔ Buildin workflows.
- Optional **Google Drive** backup (OAuth login, list files, upload files or a whole downloads folder).
- Optional **YouTube channel** tools via YouTube Data API v3 (upload videos, metadata/thumbnails, channel playlists), reusing the Google Drive OAuth client.
- Optional **Bilibili channel** tools via the external [biliup](https://github.com/biliup/biliup) CLI + cookie session: upload/edit videos, list videos, view stats, read and reply to comments (human-in-the-loop).
- Optional **Xiaoheihe (小黑盒)** tools via the external [xiaoheihe-cli](https://github.com/AaronZ345/xiaoheihe-cli) JSON CLI: browser/QR/cookie login, personal games and reviews (list/read/write/delete), home feed, profile, search, posts/comments read and reply, draft/publish/edit/delete posts (human-in-the-loop).
- Optional **Telegram bot** (Bot API): push notifications after sync/downloads and run commands (`/transfer`, `/download`, …) from a chat.

## Requirements

- Linux, Python **3.12+** (the code uses PEP 701 f-strings with nested quotes)
- `ffmpeg` (required by yt-dlp for MP3 conversion): `sudo apt install ffmpeg`
- [uv](https://docs.astral.sh/uv/) for dependency management (`uv sync`)
- Node.js **≥20** (or deno) — yt-dlp needs a JS runtime for YouTube extraction; the EJS solver script is fetched from GitHub on first use and then cached
- A way through DPI: the YouTube Music API client and yt-dlp automatically use the **system proxy** when one is configured (`HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY`, or the GNOME proxy settings) and connect directly otherwise. Alternatively use a transparent DPI-bypass tool (zapret/`nfqws`, GoodbyeDPI) and set `ytmusic.proxy: false`; or pin a specific proxy with `ytmusic.proxy: socks5://127.0.0.1:9150` (e.g. Tor). `config/config.yaml` overrides detection; `--no-proxy` bypasses everything.
- Accounts / credentials (stored in `config/config.yaml`, gitignored):
  - Yandex Music OAuth token (`yamusic_token`; optional — Yandex actions are disabled when absent)
  - Telegram bot token / api_id / api_hash / MTProxy secret (optional)
  - YouTube Music browser auth (`ytmusic.auth` in `config/config.yaml`; legacy `config/browser.json` is still accepted) — optional; YouTube Music actions are disabled when absent
  - Google Drive OAuth client id/secret (optional; `google_drive` in `config/config.yaml`)
  - YouTube Data API v3 (optional; reuses `google_drive` OAuth client, token in `youtube_token`)
  - Bilibili via biliup (optional; install the `biliup` CLI, log in once to create `config/biliup_cookies.json`)
  - Xiaoheihe (optional; install `xiaoheihe-cli` from git, log in once via browser/QR/cookie to create `config/xiaoheihe/session.json`)

Dependencies are managed with [uv](https://docs.astral.sh/uv/) — declared in `pyproject.toml`, pinned in `uv.lock`:

```
yandex-music  ytmusicapi  tqdm  pyyaml  requests[socks]  yt-dlp  telethon  qrcode
google-api-python-client  google-auth  google-auth-oauthlib
```

## Setup

```bash
cd ~/git/Music

# 1. Dependencies (creates .venv and installs from uv.lock)
uv sync

# 2. Configuration
cp config/ex_config.yaml config/config.yaml   # config.yaml is gitignored
$EDITOR config/config.yaml                     # credentials (+ optional settings)

# 3. YouTube Music auth: export the headers, then merge them into config.yaml
uv run ytmusicapi browser --file config/browser.json
uv run python -m src.config_tools inline-browser
```

`config/config.yaml` holds everything (API tokens, Telegram, YouTube auth,
Buildin credentials):

```yaml
yamusic_token: "your_yandex_token"   # optional; omit to disable Yandex Music
ytmusic_download_dir: downloads   # optional; where YouTube Music MP3s are saved
ytmusic_download_lyrics: true     # optional; save synced .lrc next to each MP3
telegram:                         # optional
  token: "123456789:AAH..."
  api_id: 1234567
  api_hash: "..."
  mtproto: {host: 127.0.0.1, port: 1443, secret: "..."}
buildin:                          # optional; `auth` is written by the app
  mcp_url: https://mcp.buildin.ai/message
ytmusic:                          # managed block; written by src.config_tools (optional)
  auth: {cookie: "__Secure-3PAPISID=...", authorization: "SAPISIDHASH ..."}
# google_drive:                   # optional; token also written by the app
#   client_id: "...apps.googleusercontent.com"
#   client_secret: "..."
#   folder: Music                 # default Drive folder for uploads
```

### Buildin.ai (optional)

The Buildin integration is off until you use it — startup makes no Buildin
requests. Configure a different MCP endpoint only if needed:

```yaml
buildin:
  mcp_url: https://mcp.buildin.ai/message   # default
```

Then choose mode `3` in the CLI and run `1` (Log in). The app discovers the
OAuth metadata, registers a public client dynamically, opens the Buildin
consent page, and stores the credentials in `config/config.yaml` under
`buildin.auth` (only the fields the client needs: access/refresh token, expiry,
client id, resource, token endpoint). Tokens refresh automatically and are
written back in place; `5` (Log out) removes them.

For scripts/tests you can bypass the stored token with `BUILDIN_ACCESS_TOKEN`.
The client is generic: `3` lists the MCP tools exposed by Buildin and `4`
calls any of them with JSON arguments.

#### Playlist maps as the source of truth

`6` (Export) and `7` (Import) mirror the local playlist maps to/from a
dedicated Buildin page:

- **Music Library** (top-level page, created on first export)
- **Playlists** (database under it)

Each record is one playlist with `Title`, `Platform` (`YouTube`/`Yandex`),
`External ID` (YouTube playlist id or Yandex kind) and `Artists` (one artist
name per line).

First run `6` to seed the page/database from `data/playlists_map.yaml` and
`data/yamusic.yaml`. After editing records in Buildin, run `7` to regenerate
the YAML files — it shows a per-platform diff and asks for confirmation, and
keeps a `.bak` copy of each file it overwrites. The page/database IDs are
cached in `config/buildin_music.json` (gitignored).

Caveats: Buildin has no MCP record-deletion tool, so playlists deleted locally
remain in Buildin (reported as *orphaned* by export) and reappear on the next
import until you delete them in the Buildin UI. Do not rename the `Platform`,
`External ID` or `Artists` properties. Titles are stored with `:` replaced by
` -` to match the YAML key convention.

### Re-exporting YouTube auth

YouTube auth expires after a while (Google session cookies go stale). Symptoms: empty results from account methods, or the startup warning. To refresh `ytmusic.auth` in `config/config.yaml`:

1. Log in to https://music.youtube.com and open DevTools (`F12`) → **Network** tab.
2. Type `browse` in the filter box and reload the page.
3. Right-click a `browse?prettyPrint=false` **POST** request → **Copy** → **Copy as fetch (Node.js)**.
   - Use the **(Node.js)** variant — plain *Copy as fetch* omits the `Cookie` header, which is exactly what breaks the export.
4. Export the headers, then merge them into `config.yaml`:

   ```bash
   cd ~/git/Music && uv run ytmusicapi browser --file config/browser.json
   # paste the copied block, then press Ctrl+D
   uv run python -m src.config_tools inline-browser
   ```

   The merge writes the `ytmusic.auth` block in place (marker-delimited), keeps
   the rest of the file and is idempotent. `config/browser.json` is no longer
   used by the app — you can delete it after the merge.

5. Sanity check: the merged headers must include `cookie` with `__Secure-3PAPISID`. `ytmusicapi` silently drops pasted lines that don't contain `': '` — a missing cookie line is the most common export failure.

These are live session cookies; `config/config.yaml` is gitignored and mode `0600` — never commit or paste its contents.

### Telegram (optional)

A Telegram bot that both **reports results** (after transfers, downloads, map
syncs) and **runs commands** from a chat. It is off until configured — startup
makes no Telegram requests.

Two transports are supported; the same bot and commands work with either:

| Transport | When to use | Config |
|-----------|-------------|--------|
| **Bot API** (default) | the machine can reach `api.telegram.org` (directly or through the system proxy) | `telegram.token` |
| **MTProto** (Telethon) | Telegram is blocked and the only egress is a local MTProto proxy (`tg-ws-proxy`, `mtg`, …) | `telegram.transport: mtproto` + `telegram.token` + `api_id`/`api_hash` + `mtproto:` |

1. Create a bot with [@BotFather](https://t.me/BotFather) (`/newbot`) and copy
   the token. An MTProto proxy secret is **not** a bot token — you still need
   the BotFather token.
2. In `config/config.yaml` add:

   ```yaml
   telegram:
     token: "123456789:AAH...your_bot_token"
     # optional; omit to auto-capture your chat on first contact
     # chats: [123456789]
     # transport: bot-api   # default; Bot API uses the system proxy
     # proxy: false         # set false to hit api.telegram.org directly
     # proxy_url: socks5://127.0.0.1:9150   # optional explicit proxy
   ```

   If `api.telegram.org` is unreachable even through the proxy, use the MTProto
   transport instead. Get `api_id`/`api_hash` at
   [my.telegram.org](https://my.telegram.org) (any app works; the bot itself
   signs in with its BotFather token):

   ```yaml
   telegram:
     token: "123456789:AAH...your_bot_token"
     transport: mtproto
     api_id: 1234567
     api_hash: "0123456789abcdef0123456789abcdef"
     mtproto:
       host: 127.0.0.1
       port: 1443
       secret: "0123456789abcdef0123456789abcdef"
   ```

   The Telethon session is created at `config/telegram_mtproto.session`
   (gitignored) on first connect.

3. In the CLI, choose one of the two Telegram modes:
   - **Telegram Bot (Bot API)** — the bot token flow (notifications + remote commands):
     - **1 Status** — bot identity, transport, chats.
     - **2 Send test message** — verify delivery.
     - **3 Broadcast message** — send a manual message to all chats.
     - **4 Allow users** — set a whitelist of Telegram user ids (empty = open).
     - **5 Start command listener** — command loop that answers bot commands
       (Ctrl+C or `/quit` to stop). Commands can be typed interactively at the
       `bot>` terminal prompt (replies print locally) or sent in the Telegram
       app; `/start` and `/help` show the command list.
   - **Telegram User Account (API)** — your personal account via Telethon, used
     only for things a bot cannot do (Saved Messages / dialogs):
     - **1 Status** — state of the user-account session.
     - **2 Log in** — two ways: **QR** (default — scan with Telegram →
       Settings → Devices → Link Desktop Device; no code delivery) or a **login
       code** sent by Telegram to the app/SMS. The two-step password is asked if
       you set one.
     - **3 Saved Messages** — print the newest notes from your Saved Messages
       (asks how many, default 20).
     - **4 Log out** — revokes that session and deletes its file.

A **bot account cannot see Saved Messages or your chats** — Telegram does not
allow it. The User Account mode uses a second, *user-account* session (`TelegramUserClient`,
`src/telegram_user.py`): same `api_id`/`api_hash` and MTProto proxy, its own
interactive login, and its authorization in `config/telegram_user.session`
(gitignored). Set `telegram.phone` in the config to skip the phone prompt.
Programmatic use: `TelegramUserClient(cfg).get_saved_messages(limit=50)` returns
`{id, date, text, media, out}` rows, newest first; page back with
`offset_id=<last id>`.

From Telegram, send `/start` or `/help` to the bot for the command list: `/status`,
`/playlists`, `/ya`, `/transfer`, `/download`, `/yadownload`, `/liked`, `/maps`,
`/notify <text>`. Commands run on the listener thread and block until they
finish — long downloads take a while. The same commands can be typed at the
`bot>` prompt in the CLI listener (replies print locally; `/quit` exits).

Notes:

- By default the Bot API uses the **system proxy** (`HTTPS_PROXY`/`ALL_PROXY`/GNOME settings), like YouTube traffic. Set `telegram.proxy: false` to connect directly, or `telegram.proxy_url` to pin a proxy. The bot only uses MTProto when `telegram.transport: mtproto` is set — a `telegram.mtproto` block alone is ignored, and a local `tg-ws-proxy` on `1443` speaks MTProto, not HTTPS, so it cannot be used as an HTTP proxy.
- If no chat is configured, the listener auto-captures the first chat that
  messages the bot and stores it in `config/telegram.json` (gitignored).
- CLI operations (transfer, downloads, map export) automatically send a
  notification when Telegram is configured.
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` override the
  stored values for scripts/tests.

`config/telegram.json` holds the chat allow-list — no secret, but gitignored.

### Google Drive (optional)

The Google Drive integration is off until you use it — startup makes no Drive
requests. To enable it:

1. In [Google Cloud Console](https://console.cloud.google.com/), create (or
   reuse) a project and **enable the Google Drive API**.
2. Create an **OAuth client ID** of type **Desktop app** and copy its
   `client_id`/`client_secret` into `config/config.yaml`:

   ```yaml
   google_drive:
     client_id: "....apps.googleusercontent.com"
     client_secret: "..."
     folder: Music            # default Drive folder for uploads (created on demand)
     # scopes: [https://www.googleapis.com/auth/drive]   # optional override
     # credentials_file: config/google_drive_credentials.json  # alternative to id/secret
     # proxy: system          # optional; same rules as ytmusic.proxy
   ```

   `GOOGLE_DRIVE_CLIENT_ID` / `GOOGLE_DRIVE_CLIENT_SECRET` override the config.
   Put an OAuth client JSON anywhere **outside** the repo, or under `config/`
   with a `*credentials*.json` / `*oauth*.json` name; those are gitignored.

3. Choose mode **5 (Google Drive)** and run **1 (Log in)**. The app opens the
   browser (temporary `127.0.0.1` callback) and stores the OAuth token in
   `config/config.yaml` under `google_drive_token` — an app-managed block between
   marker comments, mode `0600`, gitignored. Only the fields the Google
   credentials object needs are kept, plus the account email for `status`.
   Tokens refresh automatically and are written back in place.

The default scope is the full `https://www.googleapis.com/auth/drive` — uploads
go into folders you already created (e.g. `Music`), which the narrower
`drive.file` scope cannot see. Narrow it via `google_drive.scopes` if your
workflow only touches app-created files.

Drive traffic follows the same proxy rules as YouTube: the system proxy is used
when one is configured, `google_drive.proxy: false` forces a direct connection,
and an explicit URL pins a proxy. `--no-proxy` / `--proxy-port N` also apply.

**5 (Log out)** revokes the token at Google and clears the block.

### YouTube Channel (optional)

The YouTube Data API v3 integration manages your **YouTube channel** (video
uploads, metadata/thumbnails, channel playlists). It is separate from the
cookie-based **YouTube Music** client and stays inactive until a YouTube
Channel command is used.

1. In the same Google Cloud project, **enable the YouTube Data API v3** and add
   the YouTube scopes on the OAuth consent screen's **Data access** page
   (`.../auth/youtube.upload` and `.../auth/youtube`).
2. You can reuse the **same Desktop-app OAuth client** as Google Drive — omit
   `youtube.client_id`/`client_secret` and the app falls back to
   `google_drive.client_id`/`client_secret`:

   ```yaml
   youtube:
     default_privacy: private   # private | unlisted | public
     category_id: "22"          # YouTube category (10 = Music)
     # scopes: [https://www.googleapis.com/auth/youtube.upload,
     #          https://www.googleapis.com/auth/youtube]
     # proxy: system            # same rules as ytmusic.proxy
   ```

   `YOUTUBE_CLIENT_ID` / `YOUTUBE_CLIENT_SECRET` override the config.
3. Choose mode **6 (YouTube Channel)** and run **1 (Log in)**. The token is
   stored in its own app-managed `youtube_token` block in `config/config.yaml`
   (mode `0600`, gitignored), so logging out of Drive does not affect YouTube.

Notes: the default API quota is 10,000 units/day and one upload costs 1600
units (~6 uploads/day); projects that have not passed the YouTube API audit can
publish uploads only after switching visibility manually, so `private` is the
safe default.

### Bilibili Channel via biliup (optional)

The Bilibili integration is built around the external
[**biliup**](https://github.com/biliup/biliup) CLI (`upload`, `edit`, `user videos`
with legacy `list` fallback, `reply`, `renew`) plus lightweight public Bilibili
web endpoints for comment listing (`/x/v2/reply`), profile and video statistics.
It uses your normal Bilibili account — no Open
Platform developer application is needed. The old
`Nemo2011/bilibili-api` Python package has been permanently shut down, so the
integration does not depend on it.

1. Install `biliup` **v1.5.1 or newer** (Linux x86_64): download
   `biliupR-v1.5.1-x86_64-linux.tar.xz` (or newer) from
   https://github.com/biliup/biliup/releases/latest, extract it and put
   `biliup` in `PATH` (for example `~/.local/bin`). Alternative:
   `npm i -g @biliup/cli`. Verify with `biliup --version` and
   `biliup user videos --help` (older versions such as 1.3.8 lack
   `user videos --json`).
2. Optional settings in `config/config.yaml`:

   ```yaml
   biliup:
     binary: biliup          # command name or absolute path
     cookies: config/biliup_cookies.json
     default_tid: 21         # partition id used when uploading
     default_copyright: 1    # 1 = original, 2 = repost
     submit: app             # biliup upload submit interface: app | web
     reply_delay_seconds: 6  # pause between consecutive comment replies
     # proxy: system         # same rules as ytmusic.proxy
   ```

3. Choose mode **7 (Bilibili Channel)** and run **1 (Log in)**. It opens the
   Bilibili TV-app confirmation page in your desktop browser; confirm the
   login there using your existing browser session. This uses the same
   Bilibili TV-app flow as `biliup` and writes a biliup-compatible
   `config/biliup_cookies.json` (mode `0600`, gitignored). The same cookie file
   is shared by uploads, comment fetch/reply and stats requests. Run
   **9 (Renew login)** if the session expires. For SMS/QR login you can still
   run `biliup login` manually (Chinese prompts).

Notes: upload supports an optional metadata sidecar next to the video
(`<video>.yaml` / `<video>.json`, e.g. `clip.mp4.yaml` or `clip.yaml`) with
fields `title`, `description`/`desc`, `tags`/`tag`, `tid`, `cover`, `copyright`,
`source`, `no_reprint`, `submit`; pressing Enter accepts the prefilled values.
Video limits remain Bilibili's (title ≤80 chars, description ≤250, tags ≤200).
The stats and comment-reply paths are unofficial web/API calls using your
own session cookies — use them slowly, from a stable IP, and keep replies
human-confirmed. Note that Bilibili's normal web login itself may still ask for
phone/SMS verification if there is no existing browser session; importing
`SESSDATA`/`bili_jct` from a logged-in browser is the phone-free path. If an
upload asks for a web captcha, finish that upload in the browser and use the
scripts for stats/comments instead.

### Xiaoheihe via xiaoheihe-cli (optional)

The Xiaoheihe integration wraps the external
[**xiaoheihe-cli**](https://github.com/AaronZ345/xiaoheihe-cli) JSON CLI
(`xiaoheihe-cli -f json …`) — not its MCP or REST server, and not raw HTTP.
The upstream tool owns browser/QR login, request signing, session storage and
read-back verification; using its CLI keeps that machinery isolated from this
project without adding Playwright/FastAPI dependencies.

1. Install `xiaoheihe-cli` (Python ≥3.11; it is distributed from git, not PyPI):

   ```bash
   uv tool install git+https://github.com/AaronZ345/xiaoheihe-cli.git
   xiaoheihe-cli doctor
   ```

   If you use `--browser` login, install a Playwright engine when needed
   (`playwright install chromium`) or choose an installed system browser
   (`chrome`, `edge`, `brave`, `firefox`, …). On a headless machine use the QR
   login or import a cookie file.

2. Optional settings in `config/config.yaml`:

   ```yaml
   xiaoheihe:
     binary: xiaoheihe-cli          # command name or absolute path
     session_home: config/xiaoheihe # runtime dir (session.json lives here)
     timeout: 120                   # seconds for regular commands
     login_timeout: 300             # interactive login wait (1..600)
     # proxy: system                # same rules as ytmusic.proxy
   ```

3. Choose mode **8 (Xiaoheihe)** and run **1 (Log in)**. Pick **browser**
   (opens the official login page in a separate browser context), **QR**
   (scan with the Xiaoheihe app; ASCII QR is printed in the terminal and worked
   best in a real TTY), or **cookie file** (import a `name=value; …` cookie
   string from a file). The session is saved to `config/xiaoheihe/session.json`
   (directory mode `0700`, file mode `0600`, gitignored) via
   `XHH_OPERATOR_HOME`. Run **2 (Status)** to verify it online, and **13 (Log
   out)** to delete it locally.

Notes: `xiaoheihe.proxy` follows the usual `ytmusic.proxy` rules and is passed
to the CLI subprocess as `HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY`; direct mode
clears those variables for the subprocess. Writes (reviews, comments/replies,
posts) always show a `--dry-run` plan and ask `[y/N]` before submitting. The
upstream CLI reports `accepted` (platform received) separately from `verified`
(read-back confirmed); if verification fails, check the platform before
retrying — writes are never auto-retried.

## Usage

```bash
uv run main.py             # or: make run
```

The tool is an interactive menu. Pick an API mode (YouTube Music, Yandex Music, Buildin AI, Telegram, Google Drive, YouTube Channel, Bilibili Channel or Xiaoheihe), then issue commands.

### YouTube Music mode

| # | Command | What it does |
|---|---------|--------------|
| 1 | List playlists | Prints your library playlists with their IDs |
| 2 | Get playlist artists | Prints artists of one playlist (currently hardcoded to `playlists[1]`) |
| 3 | Get tracks from liked playlist | Liked tracks that are not present in any other playlist |
| 4 | Print tracks to file | Writes `logs/tracks.txt` (`artist<TAB>title<TAB>videoId`) |
| 5 | Update playlist map | Writes `data/playlists_map_updated.yaml` (review it, then replace `data/playlists_map.yaml`) |
| 6 | Distribute tracks by playlists | Adds "out-of-playlist" tracks to playlists using `data/playlists_map.yaml` artist matching |
| 7 | Download all user playlists | Downloads every playlist as MP3 into `<ytmusic_download_dir>/<Playlist>/` via yt-dlp |
| 8 | Download track | Downloads a single hardcoded demo video ID |
| 9 | Download lyrics for existing tracks | Backfills `.lrc` sidecars for already-downloaded tracks found in `track_map_*.yaml` |

**Synced lyrics.** Each YouTube Music download also writes an `.lrc` file next
to the MP3 with the same base name (`Artist - Title.mp3` → `Artist - Title.lrc`).
YouTube Music provides line-level timestamps for many tracks; when it does not,
the file contains the plain text without timestamps. Players that read sidecar
lyrics (Musicolet, Poweramp, AIMP, Symfonium, Oto, …) turn the timestamps into
a clickable transcript — tap a line to seek. Disable the extra API calls with
`ytmusic_download_lyrics: false` or `--no-lyrics`; command 9 uses the per-playlist
track maps to fill lyrics in for an existing library. The lyrics request is
logged-out on purpose: YouTube rejects the timed-lyrics request when it carries
browser-auth headers, so account cookies are only used as a plain-text fallback.

### Yandex Music mode

| # | Command | What it does |
|---|---------|--------------|
| 1 | Transfer tracks to YouTube Music | Likes each Yandex liked track in YouTube Music (search + LIKE), writes result JSON |
| 2 | Download playlists | Downloads all Yandex playlists into `downloads/<Playlist>/` |
| 3 | Download liked tracks as playlist | Downloads liked tracks into `downloads/Like/` |
| 4 | Get playlist map | Writes `data/temp_playlist_map.yaml` (playlist title → kind + artists) |
| 5 | Playlist changes | Removes liked tracks that fail to fetch (broken/region-blocked) from likes |
| 6 | Sync playlists from yaml | **Destructive**: clears each playlist listed in `data/yamusic.yaml` and repopulates it from liked tracks by artist matching |

### Buildin AI mode

| # | Command | What it does |
|---|---------|--------------|
| 1 | Log in | Browser OAuth against `https://mcp.buildin.ai`; credentials saved to `config.yaml` (`buildin.auth`) |
| 2 | Show status | Prints the MCP endpoint, token file, auth state and token expiry |
| 3 | List MCP tools | Calls `tools/list` and prints tool names + descriptions |
| 4 | Call MCP tool | Prompts for a tool name and JSON arguments, calls `tools/call`, prints the result |
| 5 | Log out | Deletes the stored tokens and resets the MCP session |
| 6 | Export playlist maps to Buildin | Creates/updates the *Music Library* page and its *Playlists* database from the local YAML maps |
| 7 | Import playlist maps from Buildin | Reads the database, shows a diff, and (after confirmation) rewrites `data/playlists_map.yaml` / `data/yamusic.yaml` with `.bak` backups |

Commands 3, 4, 6 and 7 start the login flow automatically when not authorized.
The client speaks MCP Streamable HTTP, handles SSE and JSON responses, refreshes
expired tokens, and re-initializes the session if the server drops it.

### Telegram modes (Bot and User Account)

Both modes require the `telegram:` section in `config/config.yaml` (see [Telegram (optional)](#telegram-optional)).

**Telegram Bot (Bot API)** — notifications and remote bot commands:

| # | Command | What it does |
|---|---------|--------------|
| 1 | Status (bot identity) | Prints the bot identity, known chats, proxy and allow-list |
| 2 | Send test message | Sends a test message to all known chats |
| 3 | Broadcast message | Prompts for a message and sends it to all known chats |
| 4 | Allow users (whitelist) | Sets the whitelist of Telegram user ids (empty = open) |
| 5 | Start command listener | Command loop answering bot commands (`/start`, `/help` lists them); Ctrl+C stops |

The listener runs Telegram polling in the background and also offers a local
`bot>` prompt in the terminal: type the same commands (`/help`, `/status`,
`/transfer`, …) there and their replies/progress print locally. Messages sent
to the bot in the Telegram app are handled too and traced as `[telegram] …`.
`/quit` (or Ctrl+C) stops the listener.

**Telegram User Account (API)** — personal Telethon session, separate from the bot:

| # | Command | What it does |
|---|---------|--------------|
| 1 | Status (account session) | Prints the user-account session: phone, session path, logged-in account |
| 2 | Log in (code or QR) | QR code scan (default, no code needed) or phone → code → two-step password |
| 3 | Saved Messages | Prints the newest Saved Messages (asks count, default 20) |
| 4 | Log out | Revokes the user session on Telegram's side and deletes its file |

The user-account session is the only way to touch Saved Messages or personal
dialogs (`TelegramUserClient.get_saved_messages()`); the bot cannot see them.

CLI operations (transfer, downloads, map export) also push a notification to
Telegram automatically when it is configured.

### Google Drive mode

Requires the `google_drive:` section in `config/config.yaml` (see [Google Drive (optional)](#google-drive-optional)).

| # | Command | What it does |
|---|---------|--------------|
| 1 | Log in | Browser OAuth; token saved to `config.yaml` (`google_drive_token`) |
| 2 | Status | Prints OAuth state, account, token expiry and Drive storage usage |
| 3 | List files | Prompts for a Drive folder name (blank = the configured folder; `A/B` paths supported) and lists its files |
| 4 | Upload a file | Prompts for a local file and a Drive folder, uploads (or updates a same-named file) |
| 5 | Upload downloads folder | Mirrors `<ytmusic_download_dir>` (sub-folders included) into the Drive folder |
| 6 | Log out | Revokes the token at Google and clears it from `config.yaml` |

Items 3–5 start the login flow automatically when not authorized. Uploads use
resumable transfers for files over 5 MB, update existing files in place instead
of creating duplicates, and continue past per-file errors, reporting the
failures at the end; a Telegram notification is sent when configured. The
default Drive folder is `google_drive.folder` (`Music`).

### YouTube Channel mode

Requires the `youtube:` setup above (see [YouTube Channel (optional)](#youtube-channel-optional)).

| # | Command | What it does |
|---|---------|--------------|
| 1 | Log in | Browser OAuth with YouTube scopes; token saved to `config.yaml` (`youtube_token`) |
| 2 | Status | Prints auth state and channel title/subscribers/video count |
| 3 | Upload video | Prompts for a local file, title, description, tags, privacy, category, optional thumbnail/playlist; resumable upload with progress |
| 4 | Update video | Changes title/description/tags/privacy of an existing video by id |
| 5 | Set thumbnail | Uploads a custom jpg/png thumbnail (≤ 2 MB) for a video id |
| 6 | Create playlist | Creates a channel playlist with the chosen privacy |
| 7 | List playlists | Lists channel playlists with ids, privacy and item counts |
| 8 | Add video to playlist | Appends a video id to a playlist id |
| 9 | List channel videos | Prints the newest uploads from the channel's uploads playlist |
| 10 | Log out | Revokes the token at Google and clears `youtube_token` |

Items 3–9 start the login flow automatically when not authorized, and successful
uploads send a Telegram notification when configured.

### Bilibili Channel mode

Requires the `biliup:` setup above (see [Bilibili Channel via biliup (optional)](#bilibili-channel-via-biliup-optional)).

| # | Command | What it does |
|---|---------|--------------|
| 1 | Log in (browser link) | Opens the Bilibili TV-app confirmation page in the desktop browser; saves a biliup-compatible cookie file |
| 2 | Status | Prints biliup binary/cookie state, profile name/UID, followers/following and defaults |
| 3 | Upload video | Prompts for file/title/description/tags/partition/copyright/source/reprint flag/cover (with optional sidecar defaults), confirms, then runs `biliup upload` with live progress |
| 4 | Update video | Edits title/description/tags/partition/cover/copyright/source/reprint flag via `biliup edit` (blank = keep) |
| 5 | List channel videos | Lists your submissions from `biliup user videos --json` (BV id, title) |
| 6 | Recent video stats | Fetches view/like/coin/favorite/reply/danmaku stats for the newest N videos |
| 7 | Video details / stats | Shows details and statistics for one BV id or URL |
| 8 | Comments & reply | Lists comments for a video, lets you pick one by number, type a reply, confirm, send via `biliup reply --execute`, with a configurable delay between replies |
| 9 | Renew login (biliup) | Runs `biliup renew` to refresh cookies |
| 10 | Log out (delete cookies) | Deletes the local cookie file after confirmation |

Items 3–9 start the login flow automatically when not authorized; successful
uploads and replies send a Telegram notification when configured. Replies are
always human-confirmed (never automatic), and consecutive replies pause for
`biliup.reply_delay_seconds` (default 6s).

### Xiaoheihe mode

Requires the `xiaoheihe-cli` setup above (see [Xiaoheihe via xiaoheihe-cli (optional)](#xiaoheihe-via-xiaoheihe-cli-optional)).

| # | Command | What it does |
|---|---------|--------------|
| 1 | Log in (browser / QR / cookie) | Browser login page, terminal QR code, or cookie-file import; saves the session under `config/xiaoheihe/` |
| 2 | Status | Prints binary/session state, user id and proxy; verifies the session online when present |
| 3 | My games | Lists personal game records (optional name filter, limit/offset) |
| 4 | My reviews | Lists personal scores and reviews on a platform (default `steam`; summary-only mode is faster) |
| 5 | Get review | Shows personal score and full review text for one game appid |
| 6 | Create / edit / delete review | Dry-run preview, confirmation, then submits or deletes a personal review (1–5 star score + text) |
| 7 | Home feed | Lists home feed items |
| 8 | Profile & my posts | Shows your profile and recent posts |
| 9 | Search | Searches posts, games, topics or users |
| 10 | Get post & comments | Accepts a post id or URL; prints decoded post text and comment floors |
| 11 | Comment / reply on a post | Posts a comment or replies to a comment (by ID pair or unique full text), optional images; dry-run plan + confirmation; Telegram notification on accepted write |
| 12 | Publish / edit / delete post | Article or image-text post with optional Markdown/HTML file, images, communities (max 2) and hashtags (max 5); drafts by default; dry-run plan + confirmation |
| 13 | Log out (delete session) | Deletes the local Xiaoheihe session after confirmation |

Items 3–12 start the login flow automatically when no session is present.
Writes are never retried automatically; when a write is accepted but read-back
verification fails (`accepted=true, verified=false`), check the platform before
retrying.

### CLI flags

```
--config PATH      Config file (default: config/config.yaml)
--output NAME      Output JSON for transfer results (default: tracks.json, relative paths go to logs/)
--no-proxy         Connect directly, ignoring the system proxy and ytmusic/google_drive/youtube/biliup/xiaoheihe `proxy`
--proxy-port N     Use socks5://127.0.0.1:N (e.g. 9150 for Tor); overrides config
--no-lyrics        Do not save synced lyrics (.lrc) for YouTube Music downloads
--log-level LEVEL  DEBUG|INFO|WARNING|ERROR|CRITICAL (default: INFO)
--log-file NAME    Parsed but currently unused
```

## Repository layout

```
main.py                 Entry point: parse args, logging, init clients, start CLI
src/cli.py              Interactive menu loop and command dispatch
src/yamusic.py          Yandex Music client (transfer, downloads, playlist sync)
src/ytmusic.py          YouTube Music client (ytmusicapi + yt-dlp downloads)
src/proxy.py            System proxy discovery (env vars / GNOME settings)
src/color.py            ANSI color helpers (auto-disabled by NO_COLOR=1)
src/track.py            Track named tuple (artist, name)
src/buildin.py          Buildin.ai MCP client (OAuth login, tool calls)
src/buildin_maps.py     Playlist-map sync with a Buildin database
src/googledrive.py      Google Drive client (OAuth login, list, upload)
src/youtube.py          YouTube channel client (Data API v3 uploads/playlists)
src/biliup.py           Bilibili channel client (biliup CLI wrapper + web stats API)
src/xiaoheihe.py        Xiaoheihe client (xiaoheihe-cli JSON wrapper)
src/paths.py            Project-wide path constants (anchored to the repo root)
src/config.py           YAML config loader
src/args.py             argparse definitions
src/logger.py           File-only logging setup
config/config.yaml      Yandex token + Telegram/Buildin/Google Drive/YouTube/Bilibili settings (gitignored)
config/biliup_cookies.json  biliup login session cookies (gitignored, mode 0600)
config/xiaoheihe/session.json  Xiaoheihe login session cookies (gitignored, dir 0700 / file 0600)
config/ex_config.yaml   Example config template
config/browser.json     Legacy YouTube auth (optional, gitignored)
config/buildin_music.json   Cached Buildin page/database IDs (gitignored)
data/playlists_map.yaml YouTube playlist map: title -> {id, artists}
data/yamusic.yaml       Yandex playlist map: title -> {kind, artists}
pyproject.toml          Project metadata and dependencies (uv)
uv.lock                 Locked dependency versions
downloads/              Downloaded MP3s (Yandex Music; YouTube Music can be redirected via ytmusic_download_dir)
logs/                   Run logs, transfer result JSON and tracks.txt
```

## Data files

- `data/playlists_map.yaml` — YouTube Music side. Each key is a playlist title (colons replaced by ` -`), value: `{id: <playlistId>, artists: [...]}`. Used by *Distribute tracks* to decide which playlist a track belongs to.
- `data/yamusic.yaml` — Yandex Music side. Each key is a playlist title, value: `{kind: <playlist kind>, artists: [...]}`. Used by *Sync playlists from yaml*; playlists missing `kind` are created automatically.
- `<ytmusic_download_dir>/<Playlist>/track_map_<Playlist>.yaml` — per-playlist download bookkeeping: `video_id -> {title, artist, file_path, downloaded_at}`. Used to skip already-downloaded tracks; delete an entry to force re-download.
- `<ytmusic_download_dir>/<Playlist>/<artist> - <title>.lrc` — synced lyrics sidecar written next to each downloaded MP3 (timestamps when YouTube Music has them, plain text otherwise). Command 9 backfills these for existing downloads.
- Buildin *Music Library → Playlists* database — same data as the two YAML maps, one record per playlist (`Title`, `Platform`, `External ID`, `Artists`). Importing writes the YAML files and keeps `<file>.bak` copies.
- `config/buildin_music.json` — ID cache for the Buildin page/database. Delete it to make the next command rediscover/recreate them.

## Logging & outputs

- `logs/music_api_<timestamp>.log` — main run log (created by `src/logger.py`).
- `logs/download_log_<timestamp>.log` — download log (created by `src/ytmusic.py`).
- `logs/tracks.json` — transfer results (liked / not found / errors), when using the default `--output`.
- `logs/tracks.txt` — TSV dump written by YT menu 4.

All paths are anchored to the repository root, so the CLI can be launched from any directory (e.g. `uv run --project ~/git/Music ~/git/Music/main.py`).

## Troubleshooting

- **"missing 1 required positional argument: 'id'"** — a Yandex liked track with a broken artist reference; the exporter skips such tracks by design.
- **YouTube Music returns empty results (no error)** — the YouTube auth has expired: account endpoints silently return the logged-out view. The app warns about this at startup. Re-export it (see [Re-exporting YouTube auth](#re-exporting-youtube-auth)).
- **`Your cookie is missing the required value __Secure-3PAPISID`** — the exported headers didn't include the `cookie` header. Re-copy using **Copy as fetch (Node.js)** or *Copy request headers* — plain *Copy as fetch* strips cookies — and make sure the paste contains a line starting with `cookie:` (details in [Re-exporting YouTube auth](#re-exporting-youtube-auth)).
- **All YouTube requests fail / time out** — check the route first: the app uses the system proxy (`HTTPS_PROXY`/`ALL_PROXY`/GNOME settings) when one is configured, otherwise it connects directly. Make sure your proxy or DPI-bypass (zapret/nfqws) is running, or pin one explicitly: `ytmusic: {proxy: socks5://127.0.0.1:9150}` in `config/config.yaml` (or run with `--proxy-port 9150`). `--no-proxy` forces a direct connection.
- **`Sign in to confirm you're not a bot` in `logs/download_log_*.log`** — yt-dlp downloads reuse the `ytmusic.auth.cookie` header (exported to a temporary cookie file), so this means those cookies are expired/invalid or YouTube challenges the proxy's exit IP. Re-export the auth (see [Re-exporting YouTube auth](#re-exporting-youtube-auth)), make sure node ≥20 (or deno) is on `PATH`, or switch to another proxy exit.
- **Downloads fail with HTTP 403 errors** — usually an outdated yt-dlp (the 2026.3.17 build failed every download; 2026.08.19 works). Update it: `uv lock --upgrade-package yt-dlp && uv sync`. Recent yt-dlp versions need node ≥20 (or deno) and fetch the EJS solver from GitHub on first run. The exact yt-dlp error is logged to `logs/download_log_<timestamp>.log` (see *Known issues* in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)).
- **Every track is reported as "Failed" within milliseconds** — two causes to check in `logs/download_log_<ts>.log`: `name 'sys' is not defined` (old bug, fixed — update the code) and `ffprobe and ffmpeg not found` / `✗ Cannot extract MP3 ...: ffmpeg not found`. The latter means ffmpeg is genuinely not installed: `sudo apt install ffmpeg`. The app warns about it at startup and skips MP3 downloads instead of downloading gigabytes that cannot be converted.
- **`config/config.yaml` not found** — you must create it from `config/ex_config.yaml`; it is intentionally gitignored.
- **Buildin login does not complete** — the flow needs a browser and a temporary `127.0.0.1` callback port, and must finish within 5 minutes. If the browser opened on another machine, copy the printed authorization URL to a local browser. Re-run `1` (Log in) to register a fresh callback.
- **`Buildin session expired and cannot be refreshed`** — run `5` (Log out) then `1` (Log in).
- **`The Buildin database 'Playlists' is empty`** — run `6` (Export) once to seed it from the local YAML maps.
- **`Buildin database is missing the 'External ID' property`** — a property was renamed in Buildin. Rename it back (the importer matches by the exact names `Platform`, `External ID`, `Artists`).
- **Import keeps a YAML file** — when Buildin has zero records for a platform, the corresponding local file is left untouched instead of being wiped.
- **Google Drive login does not complete** — the flow needs a browser and a temporary `127.0.0.1` callback port (5-minute limit). If `google_drive.client_id`/`client_secret` are missing the app says so before opening anything; set them (or the `GOOGLE_DRIVE_CLIENT_ID`/`GOOGLE_DRIVE_CLIENT_SECRET` env vars) and retry.
- **`Google authorization expired and cannot be refreshed`** — run Google Drive → 6 (Log out), then 1 (Log in). This also happens when the OAuth consent screen is in *Testing* mode and Google expires the refresh token after 7 days: publish the app or re-login periodically.
- **Google Drive uploads fail with `insufficientPermissions` / 403** — the stored token was granted a narrower scope (e.g. the read-only example). Log out, then log in again so the token includes `https://www.googleapis.com/auth/drive`.
- **`File not found: <id>` when uploading** — the target folder was deleted or belongs to another account; the folder is created on demand only when its name is not found, so re-check `google_drive.folder`.
- **Google Drive requests time out while YouTube works** — both now share the resolved proxy route (`google_drive.proxy`, the system proxy, or `--proxy-port`). If Drive is unreachable, pin a proxy explicitly or set `google_drive.proxy: false` for a direct route; a SOCKS proxy needs `socks5://host:port`.
- **MP3 conversion fails** — install `ffmpeg`.

## Security notes

- `config/config.yaml` holds the live Yandex token, Telegram credentials, Buildin OAuth tokens and the Google OAuth client secret + tokens (`google_drive_token` and `youtube_token`; one OAuth client secret can be reused by both); it is gitignored and written with mode `0600` — never commit or paste it.
- `config/biliup_cookies.json` is a Bilibili login session equivalent to your account credentials (`SESSDATA`/`bili_jct` etc.). It is gitignored and written with mode `0600` by the browser-link login (or `biliup login`) — never commit, paste or log its contents. Log out / re-run login if it leaks.
- `config/xiaoheihe/session.json` is a Xiaoheihe login session equivalent to your account credentials, written by `xiaoheihe-cli` (directory mode `0700`, file mode `0600`, gitignored). Never commit, paste or log its contents; use Xiaoheihe → 13 (Log out) to delete it if it leaks.
- Google OAuth client JSON files (`google_drive.credentials_file` / `youtube.credentials_file`) contain the client secret. Keep them outside the repo or under `config/` with a `*credentials*.json` / `*oauth*.json` name — those patterns are gitignored.
- YouTube auth cookies now live in `config/config.yaml` (`ytmusic.auth`), which is gitignored and mode `0600`. The legacy `config/browser.json` (if present) is still honoured as a fallback and stays gitignored. Do not paste their contents anywhere. Re-export procedure: README → *Re-exporting YouTube auth* — use DevTools **Copy as fetch (Node.js)**, not plain *Copy as fetch* (which drops the `Cookie` header).
- `config/buildin_music.json` only contains Buildin page/database IDs (no secrets) but is gitignored because it is local state.
- `downloads/`, `logs/` and `__pycache__/` are generated and gitignored.

## More documentation

- [AGENTS.md](AGENTS.md) — entry point for AI agents / contributors (quick start, conventions, gotchas)
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — modules, data flows, file schemas
- [docs/COMMANDS.md](docs/COMMANDS.md) — full CLI command reference with implementation mapping

## License

See [LICENSE](LICENSE).
