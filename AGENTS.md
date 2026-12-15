# AGENTS.md

Entry point for AI agents and contributors working on this repository.

## What this is

A personal, interactive Python CLI that syncs a music library between **Yandex Music** and **YouTube Music** and downloads playlists/liked tracks to local MP3s. There is no web UI, no tests, no CI — it is run manually from a terminal.

## Quick start

```bash
cd ~/git/Music
uv sync                           # creates/updates .venv from uv.lock (Python 3.12)
uv run main.py                    # or: make run
```

Smoke check after any change: start the app, choose a mode, press `q` to quit. Anything beyond that touches live accounts (Yandex API + YouTube Music with real auth), so run real commands only with consent.

Requires: Python 3.12+ (PEP 701 f-strings), `ffmpeg`, node ≥20 (or deno; yt-dlp JS runtime), a working path to YouTube (the system proxy is used automatically when one is configured; otherwise a transparent DPI bypass such as zapret, or an explicit `ytmusic.proxy`), `uv` (dependency management) and `config/config.yaml` (all credentials: Yandex token, Telegram, Buildin, YouTube auth; gitignored).

## Architecture map

| File | Role |
|------|------|
| `main.py` | Entry point: `parse_args` → `setup_logging` → loads `config/config.yaml` → `config["yamusic_token"]` + `ytmusic_download_dir` (default `downloads`, relative paths anchored to the repo root) → `YaMusicHandle` + `YTMusicClient` → `CLI.run()`. `--output` is always resolved via `paths.resolve()` (main.py:32). Also calls `paths.ensure_directories()`. |
| `src/cli.py` | Interactive curses menu loop (`CLI`, src/cli.py:13). Full-screen arrow-key menu (`_select`, curses wrapper): mode select → YT/Ya/Buildin sub-menu → `_dispatch_*` → `_pause` (Press Enter to continue). ANSI colors via `src/color.py`. Contains hardcoded demo values (see Gotchas). |
| `src/color.py` | Lightweight ANSI color helpers (no dependencies). Auto-disabled by `NO_COLOR=1` or `TERM=dumb`. Functions: `bold`, `cyan`, `green`, `yellow`, `red`, `blue`, `magenta`, `*_bold` variants. |
| `src/paths.py` | Single source of truth for all filesystem paths (`PROJECT_ROOT`, `CONFIG_DIR`, `DATA_DIR`, `DOWNLOAD_DIR`, `LOGS_DIR`, config/auth/map files, `resolve*` helpers). Paths are anchored to the repo root, never to the CWD. |
| `src/proxy.py` | `system_proxy()` — discovers the system proxy from `HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY` (case-insensitive), falling back to GNOME `gsettings`; normalizes `socks://` → `socks5://` and bare `host:port` → `http://host:port`. No network calls. |
| `src/yamusic.py` | `YaMusicHandle`: liked-track export, playlist map generation, Yandex playlist sync/CRUD, Yandex downloads (uses `yandex_music` built-in downloader). Requests use `_DirectRequest`, which keeps the system proxy out of Yandex traffic. |
| `src/ytmusic.py` | `YTMusicClient`: `ytmusicapi` wrapper — search/like import, playlist CRUD, "tracks out of playlist" detection, yt-dlp MP3 downloads, per-playlist `track_map_*.yaml`, synced-lyrics (`.lrc`) fetching/backfill. Auth headers come from `ytmusic.auth` in `config/config.yaml` (`config/browser.json` is a legacy fallback) via `src/config_tools.py`; the same `cookie` header is exported as a 0600 Netscape cookie file under `logs/` (removed at exit) so yt-dlp downloads are authenticated too. Also configures logging **at import time**. |
| `src/lyrics.py` | Pure LRC formatting for lyrics: `format_timestamp`, `lrc_path_for`, `format_lrc` (timed → `[mm:ss.xx]` lines, plain → untagged). No network access. |
| `src/track.py` | `Track` NamedTuple `(artist, name)` — the transfer currency between both clients. |
| `src/buildin.py` | `BuildinClient`: self-contained Buildin.ai MCP client — OAuth 2.1 discovery + dynamic registration + PKCE + local browser callback, token refresh, MCP Streamable HTTP (`initialize`, `tools/list`, `tools/call`), JSON and SSE responses. No MCP SDK / new dependencies. Optional: no network at startup. |
| `src/buildin_maps.py` | Playlist-map sync with a dedicated Buildin page/database: `export_maps` (local YAML → Buildin, creates/updates records) and `import_maps`/`write_imported_maps` (Buildin → local YAML with diff + `.bak`). Page/database IDs cached in `config/buildin_music.json`. |
| `src/googledrive.py` | `GoogleDriveClient`: Google Drive v3 over OAuth 2.0 (installed-app flow, browser + `127.0.0.1` callback). Lazy — no network and no google-library imports until a Drive action runs. `list_files` (nested `A/B` paths, `folder_found` flag), `find_folder`/`find_folder_path`/`ensure_folder`/`resolve_folder`, `find_file`, `upload_file` (updates a same-named file in place), `upload_directory` (mirrors a local tree). Config: `google_drive` (client id/secret, folder, scopes, optional `proxy`) + the app-managed `google_drive_token` block in `config/config.yaml`; `GOOGLE_DRIVE_CLIENT_ID`/`GOOGLE_DRIVE_CLIENT_SECRET` override. |
| `src/youtube.py` | `YouTubeChannelClient`: YouTube Data API v3 over OAuth 2.0 (installed-app flow, reuses `google_drive` OAuth client when `youtube` has no id/secret). Lazy — no network and no google-library imports until a YouTube Channel action runs. `upload_video` (resumable, progress, optional thumbnail/playlist), `update_video`, `set_thumbnail`, `create_playlist`/`list_playlists`/`add_to_playlist`, `channel_info`, `list_channel_videos`. Config: `youtube` (`client_id`/`client_secret` optional fallback, `default_privacy`, `category_id`, scopes, proxy) + app-managed `youtube_token` block; `YOUTUBE_CLIENT_ID`/`YOUTUBE_CLIENT_SECRET` override. Separate from `YTMusicClient` (cookie-based YouTube Music API). |
| `src/telegram.py` | `TelegramClient`: two transports behind one API. Default is the Bot API over `requests` (`sendMessage`/`getUpdates`), routed through the system proxy like YouTube. Setting `telegram.transport: mtproto` switches to Telethon tunnelled through an MTProto proxy (`tg-ws-proxy` on `127.0.0.1:1443`) — the `telegram.mtproto` block is ignored unless that opt-in is present. Also `broadcast` (notifications) and a command loop. Chat allow-list + captured chat ids persist in `config/telegram.json`; the MTProto session lives in `config/telegram_mtproto.session`. |
| `src/telegram_commands.py` | Maps Telegram commands (`/help`, `/status`, `/playlists`, `/transfer`, `/download`, …) to the same client methods the curses CLI uses; `create_handler(...)` builds the poll-loop closure. |
| `src/telegram_user.py` | `TelegramUserClient`: a second, **user-account** Telethon session (phone + code + optional 2FA), sharing `api_id`/`api_hash` and the MTProto proxy with the bot. Gives what a bot cannot: `get_saved_messages()` (Saved Messages, newest first, `offset_id` paging) — and a base for listing dialogs. Session: `config/telegram_user.session` (gitignored). Login is interactive from the CLI. |
| `src/args.py` / `src/config.py` / `src/logger.py` | argparse definitions, YAML config loader (`load_config`) + managed-section writer (`update_section`, used by the Buildin token store and the Google Drive token block), **file-only** logging (no console output; writes to `logs/music_api_<ts>.log`). |
| `src/google_oauth.py` | Shared Google OAuth 2.0 helpers for Drive and YouTube: `GoogleTokenStore` (managed token block), installed-app loopback flow, proxy-bound token exchange/refresh/revocation, `proxy_info`, credentials JSON reader. Lazy imports. |
| `src/config_tools.py` | `python -m src.config_tools inline-browser` — merges `config/browser.json` into `config.yaml` as the managed `ytmusic.auth` block (idempotent, keeps the rest of the file). |

Detailed module reference, data flows and file schemas: **docs/ARCHITECTURE.md**.
Full command reference with implementation mapping: **docs/COMMANDS.md**.

## Conventions

- Code, comments, docstrings and log messages are in English; user data (artist/title) is heavily Unicode (Cyrillic, Georgian) — always open YAML with `encoding='utf-8'` and dump with `allow_unicode=True` (existing pattern).
- Playlist map keys: `:` is replaced with ` -` to keep YAML keys safe.
- YAML schemas (do not change silently — the maps in `data/` are live data):
  - `data/playlists_map.yaml` (YouTube): `title → {id: <playlistId>, artists: [...]}`
  - `data/yamusic.yaml` (Yandex): `title → {kind: <numeric kind>, artists: [...]}`
- All runtime paths come from `src/paths.py`; do not add bare relative filenames like `open("x.yaml")` — that reintroduces CWD-dependent behavior.
- Special YouTube playlist IDs handled in code: `LM` = Liked Music, `SE` = excluded; both are skipped in distribution/download flows via `EXCLUDED_PLAYLIST_IDS` (src/ytmusic.py:20,345,349,423,607).
- File names for YT downloads come from the yt-dlp template `%(artist)s - %(title)s.%(ext)s`; Yandex downloads sanitize `/ " : ? * ¿` from names (src/yamusic.py:146).
- Type hints + short docstrings are used in `ytmusic.py`; `yamusic.py` is looser. Match the file you are editing; don't reformat unrelated code.

## Gotchas

- **Interactive only.** All flows use a curses menu (`_select`) + `input()` for confirmations; there is no non-interactive mode. Do not launch the CLI expecting pipeable output.
- **Curses menu.** `src/cli.py` `_select` uses `curses.wrapper`; the terminal must be a real TTY (no pipes). Menu: ↑/↓ or j/k navigate, Enter select, q/esc back/quit, 1-N quick-pick.
- **Colors.** All ANSI colors go through `src/color.py`; never use raw `\x1b[` sequences elsewhere. Set `NO_COLOR=1` to disable.
- **Logging is file-only.** `setup_logging()` writes to `logs/music_api_<ts>.log` and returns that path; nothing goes to stdout. The single exception: a fatal startup error is echoed as a one-line `ERROR: ...` + log path to stderr in `main.py`, otherwise `make run` would fail silently (status 1). yt-dlp logs go to `logs/download_log_<ts>.log` (created per `YTMusicClient` instance).
- **Download log is created per client, not at import time.** `YTMusicClient.__init__` calls `_setup_download_logger()` which creates `logs/download_log_<ts>.log` on first construction (src/ytmusic.py:72-83). Importing the module alone has no side effects.
- **Auth is checked at startup.** `YTMusicClient.__init__` runs `_check_auth()` (src/ytmusic.py:89) and warns — without aborting — when the YouTube auth is expired (account endpoints then silently return logged-out/empty data) or cannot be verified (network/proxy down). The headers come from `ytmusic.auth` in `config/config.yaml`, falling back to `config/browser.json`; `self.auth_source` names the source in warnings/logs.
- **yt-dlp failures are logged, not silent.** `download_track` (src/ytmusic.py:731) passes a custom `YtdlpLogger` (src/ytmusic.py:27) so yt-dlp errors/warnings land in `logs/download_log_<ts>.log`, and returns `None` when yt-dlp fails or the output file was not created. `ffmpeg` availability is checked once in `__init__` (`self.ffmpeg_available`) — without it every MP3 download aborts up front with a clear log line instead of downloading and failing at post-processing. Its opts also set `js_runtimes` (node ≥20 or deno) and `remote_components: ['ejs:github']` — YouTube requires a JS runtime plus the EJS solver script (fetched from GitHub once, then cached).
- **Lyrics sidecars are best-effort.** On every successful `download_track` (unless `ytmusic_download_lyrics: false` / `--no-lyrics`) `save_lyrics_for_file` writes `<artist> - <title>.lrc` next to the MP3, so Android players (Musicolet, Poweramp, AIMP, Symfonium, …) can show a clickable transcript. Timed lyrics come from a *second, logged-out* `YTMusic` client (`_lyrics_client`) because YouTube rejects the `ANDROID_MUSIC` timed request when it carries the browser-auth headers (HTTP 400); the authenticated client is only a plain-text fallback. Formatting lives in `src/lyrics.py`. YT menu 9 (`download_missing_lyrics`) backfills existing libraries by walking `track_map_*.yaml`.
- **Downloads reuse the account cookies.** yt-dlp gets the same `ytmusic.auth.cookie` header as ytmusicapi via a per-run Netscape cookie file (0600, under `logs/`, deleted at exit). Without it YouTube answers a proxy/datacenter IP with "Sign in to confirm you're not a bot" and every download fails; with it, extraction needs the JS runtime (node/deno) or only storyboard formats come back. If cookies expire, re-export them (README → *Re-exporting YouTube auth*).
- **Hardcoded demo values in `cli.py`** — change these when touching those commands:
  - YT command 2 uses `playlists[1]` (src/cli.py:138)
  - YT command 8 downloads video `9zhK-QaEYZY` (src/cli.py:441, passed as the third `_download` argument)
- **YouTube follows the system proxy by default.** `main.py` `_resolve_proxy()` picks the route in this order: `--no-proxy` (direct) → `--proxy-port N` (`socks5://127.0.0.1:N`) → an explicit `ytmusic.proxy` URL → `system_proxy()` (src/proxy.py: env vars, then GNOME settings) when the key is absent. `ytmusic.proxy: system`/`auto` forces detection, `false`/empty forces a direct connection. The resolved value is applied to both the ytmusicapi `requests` session and yt-dlp (`self.proxy`; yt-dlp gets `''` when direct so its own env handling cannot diverge). Yandex Music (`_DirectRequest` in src/yamusic.py) always connects directly — the system proxy is meant for YouTube and breaks Yandex with TLS resets / a wrong region. The Telegram Bot API also uses the system proxy by default (see the Telegram bullet); Buildin uses `requests` defaults, so it inherits the env proxy. `--log-file` is still parsed and unused.
- **Destructive commands exist.** Yandex menu 5 removes broken liked tracks; menu 6 clears each `data/yamusic.yaml` playlist before repopulating. Never trigger these in a test/demo without explicit user consent.
- **Transfer reverses order** before importing (src/cli.py:155) to mirror Yandex like chronology.
- **`config/config.yaml` schema is flat**: `yamusic_token` (required), optional `ytmusic_download_dir: <path>` for YouTube Music downloads (relative to the repo root), optional `ytmusic_download_lyrics: true|false` (default `true`; sync lyrics sidecars), optional `ytmusic:` (`proxy: <url> | system | false` — absent means auto-detect the system proxy, `auth` managed block with the browser headers), optional `buildin:` (`mcp_url`, managed `auth`), optional `google_drive:` (`client_id`, `client_secret`, `folder` default `Music`, optional `scopes` list, optional `credentials_file`, optional `proxy: <url> | system | false`) plus the managed `google_drive_token:` block (`auth` with token/refresh_token/expiry/scopes/account), optional `telegram:` (`token`, `transport: bot-api | mtproto`, `api_id`, `api_hash`, `phone`, `mtproto: {host, port, secret}`, `chats`, `proxy: false | system | <url>`, `proxy_url`), optional `youtube:` (`client_id`/`client_secret` optional — falls back to `google_drive`'s, `default_privacy` private|unlisted|public, `category_id`, scopes, `credentials_file`, `proxy`) plus the managed `youtube_token:` block (`auth` with token/refresh_token/expiry/scopes/account/channel_id). `config/ex_config.yaml` is the tracked template; `main.py` does `config["yamusic_token"]` and will KeyError on other shapes.
- **`src/yamusic.py:76`** — `get_playlist_artists` catches `Exception` and prints a warning; the failure is logged but the function still returns an empty set.
- **Legacy fallback:** `config.yaml` / `browser.json` left in the repo root are still picked up (with a warning) by `paths.resolve_config()` / `paths.browser_auth_file()`. New code should use `config/` only.
- **Buildin client is lazy and generic.** `BuildinClient` (src/buildin.py:130) makes no network calls until `login()` / `list_tools()` / `call_tool()`. `src/cli.py` exposes login/status/list/call/logout plus the playlist-map sync; deeper music workflows go in a new module that composes both clients. OAuth requires a browser and a temporary `127.0.0.1` callback (5 min timeout). Credentials live in `config/config.yaml` under `buildin.auth` (a managed block rewritten by the app: `access_token`, `refresh_token`, `expires_at`, `client_id`, `client_secret?`, `resource`, `token_endpoint`). `BUILDIN_ACCESS_TOKEN` overrides the stored token for headless use/tests.
- **Buildin credentials are a managed YAML block.** `TokenStore` (src/buildin.py) reads/writes `config.yaml` → `buildin.auth` between `# >>> buildin …` / `# <<< buildin <<<` markers via `src/config.update_section()`. Never hand-edit inside the markers (it is overwritten on login/refresh/logout); everything outside them — comments included — is preserved. Only `TokenStore.KEEP` fields are persisted.
- **Buildin map sync is source-of-truth by database.** `src/buildin_maps.py` stores one record per playlist in the `Music Library → Playlists` database (`Title`, `Platform`, `External ID`, `Artists` newline-separated). Property names are matched exactly — renaming `Platform`/`External ID`/`Artists` breaks import. Buildin has no record-deletion tool: locally removed playlists stay as orphans and must be deleted in the UI, otherwise they reappear on import. Import keeps a platform's YAML file when Buildin has zero records for it. IDs cache: `config/buildin_music.json` (delete to rediscover).
- **MCP transport quirks:** responses may be `application/json` or `text/event-stream`; the client handles both. It refreshes once on HTTP 401 and re-initializes the session once on HTTP 404. If you add tool calls, keep those retries in mind.
- **Google Drive is lazy and token-separated.** `GoogleDriveClient` (src/googledrive.py) makes no network calls and does not import `googleapiclient` until a Drive command runs; `GoogleDriveClient.__init__` only parses config. User settings live in the hand-written `google_drive:` section (`client_id`, `client_secret`, `folder`, optional `scopes`/`credentials_file`/`proxy`), while the OAuth token lives in a separate **app-managed** `google_drive_token:` block so the app can rewrite it without touching the credentials. `GOOGLE_DRIVE_CLIENT_ID`/`GOOGLE_DRIVE_CLIENT_SECRET` override the config. The default scope is the full `.../auth/drive` (uploads go into pre-existing user folders, which `drive.file` cannot see); a token minted with the read-only example scope fails uploads with 403 — log out and back in. Drive traffic goes through `main._resolve_proxy` (`google_drive.proxy` → system proxy; `--no-proxy`/`--proxy-port` also apply) and is wired into `httplib2`, OAuth token exchange/refresh and revocation via `src/google_oauth.py`, because `httplib2`/`requests` only read env vars on their own. `list_files` resolves `A/B` paths by lookup and returns `folder_found=False` when missing; `upload_file` updates a same-named file in place (no duplicates); `upload_directory` mirrors sub-folders, does resumable uploads >5 MB, and continues past per-file errors.
- **YouTube Channel API is separate from YouTube Music.** `YouTubeChannelClient` (src/youtube.py) uses the official YouTube Data API v3 with Google OAuth (`youtube_token`, managed block, independent from `google_drive_token`), not the browser cookies of `YTMusicClient`. It reuses the same Desktop-app OAuth client as Drive (`google_drive.client_id`/`client_secret` fallback) — the YouTube scopes must be listed on the OAuth consent screen's Data access page and YouTube Data API v3 enabled in that project. Default scopes: `.../auth/youtube.upload` + `.../auth/youtube`. Quota: default 10,000 units/day; `videos.insert` costs 1600 (~6 uploads/day). Unverified projects may only publish uploads manually after the API audit. Proxy resolution mirrors `google_drive`/`ytmusic` (`youtube.proxy`, `--no-proxy`, `--proxy-port`) and also covers OAuth login/refresh/revoke. Transient API errors are retried with bounded backoff; the thumbnail is validated before `videos.insert`; post-upload thumbnail/playlist failures are reported without hiding the uploaded video. Shared Google OAuth helpers live in `src/google_oauth.py`.
- **A bot cannot read Saved Messages or the user's dialogs.** Those need the user-account session (`src/telegram_user.py`): same `api_id`/`api_hash` and MTProto proxy, but its own interactive login (phone → code → optional 2FA) and its own session file. It is independent of the bot: logging out the bot does not affect it and vice versa. If it is not authorized, `get_saved_messages()` raises `TelegramError` with a hint to log in.
- **Telegram is lazy and opt-in.** `TelegramClient` (src/telegram.py) makes no network call until a command uses it; if `config/config.yaml` has no `telegram.token` it is inert and the Telegram menu items print a "not configured" message. Two transports: the Bot API over HTTPS (default, using the **system proxy** — `proxy: false` forces direct, `proxy_url` pins one) and MTProto via Telethon, selected explicitly with `telegram.transport: mtproto`. The MTProto secret is **not** a bot token — a BotFather token is still required, plus `telegram.api_id`/`api_hash` (my.telegram.org); `TELEGRAM_BOT_TOKEN` / `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` override them. A `telegram.mtproto` block alone does **not** switch transports (it is ignored with transport `bot-api`), and the app's `tg-ws-proxy` on `127.0.0.1:1443` speaks MTProto, not HTTPS, so it cannot be used as an HTTP proxy. Chat ids and the user allow-list persist in `config/telegram.json` (gitignored); if no chat is configured the listener auto-captures the first chat that messages the bot. Long bot commands (`/download`, `/transfer`) block the command loop — expected for a single-user personal bot (under MTProto they run in an executor thread so the asyncio loop itself stays free). CLI transfer/download/map-export operations automatically broadcast a Telegram notification when configured.

## Security

- `config/config.yaml` holds the live Yandex token, Telegram credentials, Buildin OAuth tokens, the YouTube auth headers, the Google Drive OAuth client secret + token and the YouTube channel OAuth token (`youtube_token`); it is written with mode `0600` and is gitignored. Never print or copy it into docs/logs.
- YouTube auth cookies live in `config/config.yaml` (`ytmusic.auth`); the legacy `config/browser.json` (if present) is honoured as a fallback and stays gitignored/untracked (it was committed historically — rotate those cookies if this repo was ever pushed). Do not paste their contents anywhere. yt-dlp reads them from a transient `logs/yt_dlp_cookies_<ts>.txt` (mode 0600, gitignored) that is removed at exit. Re-export procedure: README → *Re-exporting YouTube auth* — use DevTools **Copy as fetch (Node.js)**, not plain *Copy as fetch* (which drops the `Cookie` header).
- Buildin OAuth tokens live in `config/config.yaml` (`buildin.auth`); Buildin menu `5` (Log out) removes them from that block.
- `config/buildin_music.json` only holds Buildin page/database IDs (no secrets) but is local state; keep it gitignored.
- `config/telegram.json` holds the Telegram chat allow-list and captured chat ids (no secret, but local state); keep it gitignored. The bot token lives in `config/config.yaml` (`telegram.token`, gitignored) — never print or commit it. `TELEGRAM_BOT_TOKEN` overrides it for scripts/tests.
- `config/telegram_user.session` holds a **user-account** Telegram authorization (equivalent to a logged-in client — full account access). Keep it gitignored; `Telegram menu → User: log out` revokes it on Telegram's side and deletes the file.
- Do not add real tokens/cookies to `config/ex_config.yaml` or any tracked file.
- `downloads/`, `logs/`, `__pycache__/`, `.venv/`, `config/config.yaml`, `config/browser.json`, `config/buildin_music.json`, `config/telegram.json`, `config/telegram_mtproto.session*` and `config/telegram_user.session*` are gitignored — don't force-add them.

## Where to change what

| Task | Touch |
|------|-------|
| New menu command | `src/cli.py` (menu printer + handler) + `src/yamusic.py` or `src/ytmusic.py` |
| New Yandex API action | `src/yamusic.py` |
| New YouTube API / download action | `src/ytmusic.py` |
| Lyrics formatting / LRC output / sidecar path | `src/lyrics.py` (`format_lrc`, `format_timestamp`, `lrc_path_for`); fetching stays in `YTMusicClient.fetch_lyrics` |
| New CLI flag | `src/args.py`, then wire it in `main.py` (and actually pass it to clients — see proxy gotcha) |
| New file / output location | `src/paths.py`, then reference the constant (never a bare relative path) |
| New Buildin MCP workflow | `src/buildin.py` for transport/auth, `src/buildin_maps.py` for the existing page/database sync, `src/cli.py` Buildin helpers (src/cli.py:197-387) for the UI |
| New Google Drive action (upload/sync/download) | `src/googledrive.py` (`GoogleDriveClient`) + a `google_drive_*` handler and entry in `GOOGLE_DRIVE_MENU` (src/cli.py) |
| Google Drive auth / token storage | `src/googledrive.py` (`GoogleDriveTokenStore`, `login`, `_credentials`); config keys `google_drive` / `google_drive_token` |
| New YouTube channel action (upload/metadata/playlists) | `src/youtube.py` (`YouTubeChannelClient`) + a `youtube_channel_*` handler and entry in `YOUTUBE_CHANNEL_MENU` (src/cli.py) |
| YouTube channel auth / token storage | `src/youtube.py` (`YouTubeTokenStore`, `login`, `_credentials`); config keys `youtube` / `youtube_token` |
| New Telegram command | `src/telegram_commands.py` (`_TelegramDispatch.cmd_*` + the `dispatch` table) |
| Telegram **user-account** action (Saved Messages, dialogs) | `src/telegram_user.py` (`TelegramUserClient`) + a `telegram_user_*` handler in `src/cli.py` |
| Telegram transport / auth / notify | `src/telegram.py` (`TelegramClient`); CLI UI in `src/cli.py` (`TELEGRAM_MENU`, `telegram_*`, `_notify_telegram`) |
| Change Buildin map fields/format | `src/buildin_maps.py` (`_record_properties`, `_records_to_maps`, `_parse_artists`) + README database-schema section |
| Change playlist matching rules | `distribute_tracks` (src/ytmusic.py:389) for YT, `sync_playlists_from_yaml` (src/yamusic.py:193) for Ya |

## OpenCode agents & commands

`.opencode/` contains project-level agent definitions and slash-commands for OpenCode (and compatible tools):

| File | Role |
|------|------|
| `.opencode/agents/CodeReview.md` | CodeReview reviewer — read-only, reviews the diff of the current branch against `origin/main`. Run before a PR. |
| `.opencode/agents/architecture.md` | Architecture reviewer — reviews `src/` layout, `AGENTS.md` conventions, `docs/`, `data/` schemas, `config/`. Run before a PR with structural changes. |
| `.opencode/commands/review.md` | `/review` — invokes the `CodeReview` subagent on the current branch. |
| `.opencode/commands/architecture.md` | `/architecture` — invokes the `architecture` subagent on the current branch. |
| `.opencode/commands/test.md` | `/test` — import smoke check (`uv run python -c "from src.cli import CLI; ..."`). |
| `.opencode/commands/run.md` | `/run` — starts the interactive CLI (`uv run main.py`). |
| `.opencode/commands/pr.md` | `/pr` — prepares a PR to `main` from the current branch. |

Both agents are **read-only** (no `edit`, no `shell` write commands) — they report, you fix.

## Docs

- [README.md](README.md) — user-facing overview and setup
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — modules, data flows, schemas, known issues
- [docs/COMMANDS.md](docs/COMMANDS.md) — command reference with `file:line` mapping
