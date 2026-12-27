# Architecture

Technical specification of the Music tool: modules, data flows, file schemas, known issues.

## Component overview

```
main.py
  │  parse_args()  ──►  setup_logging()  ──►  load_config("config/config.yaml")
  │
  ├── YaMusicHandle   (src/yamusic.py)  ──►  Yandex Music API  (yandex_music lib, direct)
  ├── YTMusicClient   (src/ytmusic.py)  ──►  YouTube Music API (ytmusicapi, system proxy)
  │                                     ──►  YouTube downloads (yt-dlp, same proxy)
  ├── BuildinClient   (src/buildin.py)  ──►  Buildin MCP (OAuth 2.1 + Streamable HTTP)
  ├── GoogleDriveClient (src/googledrive.py) ──► Google Drive API (OAuth 2.0, Drive v3)
  ├── YouTubeChannelClient (src/youtube.py) ──► YouTube Data API v3 (OAuth 2.0, channel uploads/playlists)
  ├── BiliupClient (src/biliup.py) ──► biliup CLI (login/upload/edit/list/comments/reply) + Bilibili web stats API
  ├── XiaoheiheClient (src/xiaoheihe.py) ──► xiaoheihe-cli -f json (browser/QR login, games, reviews, posts, comments)
  ├── LinkedInClient (src/linkedin.py) ──► LinkedIn API (OIDC userinfo + Share on LinkedIn posts, token-only)
  ├── JobMonitor (src/jobs.py) ──► Telegram t.me/s previews, RemoteOK API, Greenhouse boards
  ├── TelegramClient  (src/telegram.py) ──►  Telegram Bot API (requests) / MTProto proxy (Telethon)
  │
  └── CLI             (src/cli.py)      curses menu loop, dispatches to all clients
                                          └── src/color.py  (ANSI color helpers)
```

Shared types: `Track` (src/track.py) — `NamedTuple(artist: str, name: str)`.
UI colors: `src/color.py` — lightweight ANSI helpers, auto-disabled by `NO_COLOR=1` or `TERM=dumb`.

All runtime paths live in `src/paths.py` and are anchored to `PROJECT_ROOT` (the parent of `src/`), so relative paths never depend on the current working directory:

| Constant | Value |
|----------|-------|
| `CONFIG_DIR` | `<root>/config` |
| `DATA_DIR` | `<root>/data` |
| `DOWNLOAD_DIR` | `<root>/downloads` |
| `LOGS_DIR` | `<root>/logs` |
| `DEFAULT_CONFIG_FILE` | `config/config.yaml` |
| `EXAMPLE_CONFIG_FILE` | `config/ex_config.yaml` |
| `BROWSER_AUTH_FILE` | `config/browser.json` |
| `BUILDIN_STATE_FILE` | `config/buildin_music.json` |
| `TELEGRAM_STATE_FILE` | `config/telegram.json` |
| `BILIUP_COOKIE_FILE` | `config/biliup_cookies.json` |
| `XIAOHEIHE_SESSION_HOME` | `config/xiaoheihe` |
| `PLAYLISTS_MAP_FILE` | `data/playlists_map.yaml` |
| `YAMUSIC_MAP_FILE` | `data/yamusic.yaml` |

`paths.resolve()` rebases user-supplied relative paths onto `PROJECT_ROOT`; `paths.resolve_config()` also accepts a bare `--config` file name and falls back to the old repo-root `config.yaml`. `resolve_config()` / `browser_auth_file()` warn when they use a legacy root-located file.

## Startup sequence

1. `main.py:22` calls `paths.ensure_directories()` → creates `config/`, `data/`, `downloads/`, `logs/` at the repo root.
2. `parse_args()` (src/args.py:4) — see flags in COMMANDS.md.
3. `--output` is always resolved via `paths.resolve()` (main.py:32).
4. `setup_logging()` (src/logger.py:9) — root logger → **file only** `logs/music_api_<ts>.log` (no console output); returns the log path so `main.py` can point at the traceback when a fatal error exits with status 1.
5. `load_config()` (src/config.py:11) resolves and reads the YAML file; `main.py` reads `config.get("yamusic_token")`.
6. If `yamusic_token` is set, `YaMusicHandle(token)` (src/yamusic.py:13) calls `Client(token).init()` → live API call at startup. If absent, `yamusic` is `None` and the Yandex Music mode is hidden/disabled.
7. `_resolve_proxy()` (main.py) picks the YouTube route: `--no-proxy` → `--proxy-port N` → explicit `ytmusic.proxy` → the system proxy (`src/proxy.py`: env vars, then GNOME settings). `YTMusicClient(..., proxy=...)` (src/ytmusic.py:55) is constructed only when `ytmusic.auth` or a legacy `config/browser.json` exists; otherwise `ytmusic` is `None` and the YouTube Music mode is hidden/disabled. When constructed, it builds a `requests.Session` with `trust_env=False` (so only the resolved value counts; `None` = direct), then `YTMusic(auth=...)` using the headers from `ytmusic.auth` in `config.yaml` (falling back to `str(paths.browser_auth_file())`, i.e. `config/browser.json`), and runs `_check_auth()` (src/ytmusic.py:89), which probes `get_account_info()` and warns — without aborting startup — if the auth is expired or unverifiable (`self.auth_source` names the source). The download log file is created per instance by `_setup_download_logger()` (src/ytmusic.py:72).
8. `BuildinClient` (src/buildin.py:130) is constructed from `buildin.mcp_url` but performs **no network access** until a Buildin command is used.
9. `TelegramClient(telegram_config)` (src/telegram.py) is built from the optional `telegram:` config section; performs **no network access** until a Telegram command is used. When unconfigured (no `telegram.token`) it is inert. `TelegramUserClient(telegram_config)` (src/telegram_user.py) is built alongside it for the user-account session (Saved Messages); it is equally lazy and does not connect at startup.
10. `GoogleDriveClient(google_drive_config, config_path=..., proxy=...)` (src/googledrive.py) reads the `google_drive:` section and the managed `google_drive_token:` block, with the proxy resolved by `_resolve_proxy` like YouTube; **no network access** and no Google-library import until a Drive command is used. Unconfigured → the Drive menu reports it.
11. `YouTubeChannelClient(youtube_config, config_path=..., proxy=..., fallback_config=google_drive_config)` (src/youtube.py) reads the optional `youtube:` section and managed `youtube_token:` block; it falls back to `google_drive` client credentials and performs **no network access** / Google-library import until a YouTube Channel command runs.
12. `BiliupClient(biliup_config, config_path=..., proxy=...)` (src/biliup.py) reads the optional `biliup:` section and the biliup cookie file path, with the proxy resolved by `_resolve_proxy` like YouTube; **no subprocess or network calls** until a Bilibili Channel command runs.
13. `XiaoheiheClient(xiaoheihe_config, config_path=..., proxy=...)` (src/xiaoheihe.py) reads the optional `xiaoheihe:` section, the project-local session home (`config/xiaoheihe/`) and the binary name; the proxy is resolved by `_resolve_proxy` and exported to the subprocess. **No subprocess or network calls** at startup.
14. `CLI(yamusic, ytmusic, buildin, args, telegram, telegram_user, google_drive=..., youtube_channel=..., bilibili_channel=..., xiaoheihe=...)` (src/cli.py) — blocking interactive loop; `KeyboardInterrupt` exits cleanly.

Any exception in startup is caught in `main.py:83`, logged with traceback, exit code 1.

## Module reference

### src/yamusic.py — `YaMusicHandle`

Wraps a single `yandex_music.Client`. Methods:

| Method | Line | Purpose |
|--------|------|---------|
| `export_liked_tracks()` | 16 | Fetches all liked tracks, resolves each short track to a full `Track`; skips (and counts) broken ones with progress bars. |
| `get_playlists()` | 61 | `users_playlists_list()` with error swallowing. |
| `get_playlist_artists(playlist)` | 69 | Set of artist names in a playlist; catches `Exception` and prints a warning, returns empty set. |
| `print_playlists()` | 80 | Debug print of title + kind. |
| `playlist_map(output_file)` | 85 | Writes `title → {kind, artists}` YAML to `data/temp_playlist_map.yaml` by default (used by Ya menu 4). |
| `create_playlist()` | 114 | Demo: creates a "Test" playlist. |
| `add_tracks_to_playlist(kind)` | 119 | Demo: inserts liked tracks `[15:25]` via `Difference`. |
| `delete_tracks_from_playlist(kind)` | 133 | Deletes all tracks via `Difference.add_delete`. |
| `delete_playlist(kind)` | 139 | Deletes a playlist. |
| `download_tracks(tracks, name)` | 143 | Downloads to `<root>/downloads/<name>/`; sanitizes `"/:*?¿`; picks max bitrate (≥192 kbps). |
| `download_playist(playlist)` | 172 | Resolves short tracks to full tracks, then `download_tracks` (note: method name has a typo upstream). |
| `download_playlists()` | 179 | Loop over all playlists. |
| `download_like_tracks()` | 184 | Liked tracks → `<root>/downloads/Like/`. |
| `sync_playlists_from_yaml(file)` | 193 | See flow 6 below; defaults to `data/yamusic.yaml`. |
| `check_tracks()` | 310 | See flow 7 below. |

### src/ytmusic.py — `YTMusicClient`

Wraps `ytmusicapi.YTMusic` plus yt-dlp. **No import-time side effects.** The download log file is created per instance by `_setup_download_logger()` (src/ytmusic.py:72), which is called from `__init__`. `file_logger` writes file-only (no console handler). `EXCLUDED_PLAYLIST_IDS` (src/ytmusic.py:20) is a module-level `frozenset({"LM", "SE"})` used to skip special playlists. `YtdlpLogger` (src/ytmusic.py:27) is a small yt-dlp logger adapter that routes yt-dlp errors/warnings into `file_logger` and collects error strings for the caller.

| Method | Line | Purpose |
|--------|------|---------|
| `__init__(download_dir, auth=None, proxy=None)` | 55 | Calls `_setup_download_logger()`; Session with `trust_env=False`, proxied only when `proxy` is given (`None` = direct); `proxy` comes from `main._resolve_proxy()` (config → system proxy); exports `auth["cookie"]` into a 0600 Netscape cookie file under `logs/` for yt-dlp (`self.cookie_file`, removed at exit); `YTMusic(auth=<ytmusic.auth headers>)` (or `config/browser.json` when `auth` is omitted); calls `_check_auth()`. |
| `_setup_download_logger()` | 72 | Creates the per-run `logs/download_log_<ts>.log` and attaches it to `file_logger`. |
| `_check_auth()` | 89 | Startup probe of `get_account_info()`; warns (no abort) when auth is expired or unverifiable. |
| `import_liked_tracks(tracks)` | 120 | Search + `rate_song(..., "LIKE")` per track; returns `(not_found, errors)`. |
| `_get_best_result(results, track)` | 156 | Prefers "Top result", then exact title match, then first song. |
| `get_playlists(limit)` | 172 | `get_library_playlists`. |
| `print_playlists` / `create_playlist` / `get_playlist` / `get_playlist_artists` | 189-238 | Playlist CRUD helpers. |
| `add_playlist_items` / `delete_playlist` / `edit_playlist` / `get_playlist_tracks` | 240-283 | More CRUD; errors logged to `file_logger`. |
| `search_and_add_to_playlist` | 287 | Search + add, returns counts (not wired to the CLI). |
| `get_track_out_playlist()` | 334 | See flow 2 below. |
| `print_tracks(tracks)` | 374 | Writes `logs/tracks.txt` as `artist \t title \t videoId`. |
| `distribute_tracks()` | 389 | See flow 3 below. |
| `update_playlists_map(output_file)` | 407 | See flow 4 below; default output `data/playlists_map_updated.yaml`. |
| `load_playlist_tracks_map(yaml_file)` | 562 | Loads a track map (helper, not wired to CLI). |
| `fetch_lyrics(video_id, ...)` | 587 | Resolves the lyrics browseId via `get_watch_playlist`, then requests timed lyrics from a logged-out mobile client (`Lyrics`/`TimedLyrics`). Falls back to plain lyrics through the authenticated client. Returns LRC text or `None`. |
| `save_lyrics_for_file(audio_path, video_id, ...)` | 625 | Writes the `.lrc` sidecar next to a downloaded file (skips an existing non-empty one). Best effort: failures are logged, never fail the download. |
| `download_missing_lyrics(base_output_path)` | 654 | Backfills `.lrc` files for an existing library: walks `track_map_*.yaml`, skips present sidecars/missing audio, fetches the rest. Exposed as YT menu 9. |
| `download_track(video_id, ...)` | 731 | Single yt-dlp download. Embedded opts: format bestaudio→FFmpegExtractAudio, `concurrent_fragments: 6`, quiet + output suppression, `js_runtimes` (`node` ≥20 / `deno`) and `remote_components: ['ejs:github']` for YouTube's JS challenge, and a `YtdlpLogger` so failures are logged instead of silently swallowed. On success also writes the lyrics sidecar (`save_lyrics_for_file`). Returns the file path, or `None` when yt-dlp failed or the output file was not created (reason logged). |
| `download_all_playlists(...)` | 865 | See flow 5 below. |

### src/cli.py — `CLI`

Interactive curses menu loop. `self.mode` is `None` / `'ytmusic'` / `'yamusic'` / `'buildin'` / `'telegram_bot'` / `'telegram_user'` / `'gdrive'` / `'youtube_channel'` / `'bilibili_channel'` / `'xiaoheihe'`.

- **`_select(title, items, back_label)`** — full-screen curses menu (`curses.wrapper`): ↑/↓ or j/k navigate, Enter selects, q/esc goes back or quits, 1-N quick-pick. Returns the 0-based index or `-1` for back/quit. Color pairs: cyan title, white rules, green reverse-video selection, yellow footer.
- **`YT_MENU` / `YA_MENU` / `BUILDIN_MENU` / `TELEGRAM_BOT_MENU` / `TELEGRAM_USER_MENU` / `GOOGLE_DRIVE_MENU` / `YOUTUBE_CHANNEL_MENU` / `BILIBILI_MENU` / `XIAOHEIHE_MENU`** — class-level label lists; selection index maps directly to the action.
- **`_dispatch_yt(idx)` / `_dispatch_ya(idx)` / `_dispatch_buildin(idx)` / `_dispatch_telegram_bot(idx)` / `_dispatch_telegram_user(idx)` / `_dispatch_google_drive(idx)` / `_dispatch_youtube_channel(idx)` / `_dispatch_bilibili(idx)` / `_dispatch_xiaoheihe(idx)`** — index → callable, run, then `_pause()`.
- **`_pause()`** — `input("Press Enter to continue...")` so results stay on screen before the next menu appears.
- `move_tracks()` implements the transfer flow and JSON report; Buildin helpers (login/status/tools/call/logout/export/import) are thin wrappers around `BuildinClient` + `src/buildin_maps.py`; Google Drive helpers (`google_drive_*`) wrap `GoogleDriveClient` and start login on demand, and uploads push a Telegram notification when configured.

All output is color-coded via `src/color.py`. Contains hardcoded demo values — see Gotchas in AGENTS.md.

### src/color.py — ANSI color helpers

No-dependency color module. Auto-disabled by `NO_COLOR=1` or `TERM=dumb`.

| Function | Purpose |
|----------|---------|
| `bold`, `cyan`, `green`, `yellow`, `red`, `blue`, `magenta` | Single-color wrappers |
| `cyan_bold`, `green_bold`, `yellow_bold`, `red_bold` | Bold + color combos |

Usage in `src/cli.py`: titles/URLs → `cyan`, success → `green`, warnings/prompts → `yellow`, errors → `red`, summaries → `bold`.

### src/buildin.py — `BuildinClient`
   ├── TelegramClient  (src/telegram.py) ──►  Telegram Bot API (requests) / MTProto proxy (Telethon)

Self-contained Buildin.ai MCP client (no MCP SDK). It implements:

- **OAuth**: metadata discovery from `/.well-known/oauth-protected-resource` and `.well-known/oauth-authorization-server`, dynamic client registration (public client, `none` auth method), PKCE S256, a temporary `127.0.0.1` callback server (5-minute timeout), JSON token exchange with a form-encoded fallback, refresh-token grant, and credentials persisted in `config/config.yaml` under `buildin.auth` (mode 0600).
- **MCP Streamable HTTP**: `initialize` → `notifications/initialized`, `Mcp-Session-Id` / `MCP-Protocol-Version` headers, JSON *and* `text/event-stream` response parsing, one refresh on 401, one session re-init on 404.
- **Generic tools**: `list_tools()` → `tools/list`, `call_tool(name, arguments)` → `tools/call`.

| Method | Line | Purpose |
|--------|------|---------|
| `is_authorized()` / `status()` | 148 / 153 | Token presence + expiry info; no network |
| `login()` | 164 | Full OAuth flow; persists the needed credentials into `buildin.auth` |
| `logout()` | 223 | Removes `buildin.auth`, resets session |
| `list_tools()` | 227 | Returns the server's tool list |
| `call_tool(name, args)` | 231 | Invokes a tool; returns the MCP `result` dict |
| `_discover_metadata()` | 236 | OAuth resource + authorization-server discovery |
| `_register_client()` | 281 | RFC 7591 dynamic client registration |
| `_wait_for_callback()` | 317 | Waits for the local OAuth callback |
| `_token_request()` / `_refresh()` | 339 / 369 | Token exchange and refresh |
| `_ensure_session()` / `_rpc()` | 435 / 479 | MCP session lifecycle and JSON-RPC calls |
| `_read_response()` / `_read_sse()` | 506 / 529 | JSON and SSE response decoding |

`TokenStore` (src/buildin.py) reads and writes `config/config.yaml` → `buildin.auth`
between marker comments via `src/config.update_section()`, keeping only
`access_token`, `refresh_token`, `expires_at`, `client_id`, `client_secret`,
`resource` and `token_endpoint`. `BUILDIN_ACCESS_TOKEN` bypasses the stored token, which makes headless
integration and tests possible. The transport is protocol-version agnostic in
practice: it sends `2025-06-18` and adopts whatever version the server returns.

### src/buildin_maps.py — playlist maps ⇄ Buildin database

Syncs `data/playlists_map.yaml` + `data/yamusic.yaml` with a dedicated Buildin
page/database.

| Function | Line | Purpose |
|----------|------|---------|
| `export_maps(client)` | 53 | Seed/update the database from the local YAML maps; matches records by `(Platform, Title)`; batches creates/updates (50) with an idempotency key; reports orphaned records |
| `import_maps(client)` | 114 | Query the whole database (paginated), validate records, return the two maps plus per-platform diffs; no local writes |
| `write_imported_maps(result)` | 138 | Atomically rewrite the YAML files with `.bak` backups; skip a platform with zero records |
| `ensure_resources(client)` | 157 | Find/create the `Music Library` page and `Playlists` database; cache IDs in `config/buildin_music.json` |
| `query_all(client, db)` | 175 | Cursor pagination over `buildin_query_database` |
| `_records_to_maps` / `_record_properties` | 231 / 223 | Buildin record ⇄ `{id|kind, artists}` conversion |
| `_find_page` / `_find_database` / `_create_*` | 409-485 | Discovery and creation of the page/database |
| `_call` | 568 | `tools/call` wrapper that parses the JSON text payload and raises `MapSyncError` on `isError` |

Database schema: `Title` (title), `Platform` (select: YouTube/Yandex),
`External ID` (rich_text), `Artists` (rich_text, newline-separated). Titles are
normalized with `:` → ` -` on import, matching the YAML key convention.
Buildin records cannot be deleted through MCP, so removed playlists must be
deleted in the UI.

### src/googledrive.py — `GoogleDriveClient`

OAuth 2.0 (installed-app flow) plus the Google Drive v3 REST API through the
official `google-apiclient` / `google-auth-oauthlib` packages. Lazy: no network
calls and no Google-library imports until a Drive command runs, so startup is
unaffected when the integration is unused.

Config (`config/config.yaml`):

* `google_drive:` — user-managed `client_id`, `client_secret`, `folder`
  (default `Music`), optional `scopes` (default full
  `https://www.googleapis.com/auth/drive`), optional `credentials_file`,
  optional `proxy` (`URL | system | false`; absent = system proxy, resolved by
  `main._resolve_proxy` exactly like `ytmusic.proxy`).
  `GOOGLE_DRIVE_CLIENT_ID` / `GOOGLE_DRIVE_CLIENT_SECRET` override the first two.
* `google_drive_token:` — app-managed block written via
  `src/config.update_section()`; keeps only the fields Google's credentials
  object needs (`token`, `refresh_token`, `token_uri`, `client_id`,
  `client_secret`, `scopes`, `universe_domain`, `expiry`) plus `account`. The
  parsed block is cached per process (`GoogleDriveTokenStore.load`) because
  `config.yaml` also holds the large YouTube auth block.

Drive requests do not rely on `httplib2`'s environment-only proxy detection:
The shared `src/google_oauth.py` helpers convert the resolved URL
(HTTP/SOCKS4/SOCKS5) into an `httplib2.ProxyInfo` (`_build_service()` wraps
`httplib2.Http` in `AuthorizedHttp`) and apply the same proxy to the OAuth
token exchange (`InstalledAppFlow` session), refresh request and token
revocation. Revocation sends the token in the POST body (not the query string).

| Method | Purpose |
|--------|---------|
| `configured` / `is_authorized()` / `status()` | Local state only (no network) |
| `login()` | `InstalledAppFlow.run_local_server(port=0, access_type='offline', prompt='consent')`; reads the account email; persists the token |
| `logout()` | POST to `oauth2.googleapis.com/revoke`, then clears the managed block |
| `_credentials()` / `service()` | Load the stored token, refresh it when expired (writing the refreshed token back), build a cached Drive v3 service through the resolved proxy |
| `about()` | Account email/name + storage quota |
| `find_folder(name, parent_id)` / `find_folder_path(name)` | Lookup only (no creation); the path variant walks `A/B` segments |
| `ensure_folder(name, parent_id)` / `resolve_folder(name)` | Create when missing; `resolve_folder` accepts `A/B` paths and `''`/`None` = Drive root |
| `find_file(name, parent_id)` | First non-folder file with that name in the folder |
| `list_files(folder_name, folder_id, page_size, page_token, query, folders_only)` | Paginated listing, ordered folders-first by name; `A/B` paths resolved by lookup; `folder_found: False` distinguishes a wrong path from an empty folder; a raw `query` without a folder searches all of Drive |
| `upload_file(path, folder_id, name, mime_type)` | Resumable upload above 5 MB; a same-named file in the target folder is updated in place instead of duplicated |
| `upload_directory(local_dir, folder_name)` | Mirrors the local tree, creating sub-folders; updates existing names, collects per-file failures, skips transient `.tmp`/`.part` files |

### src/youtube.py — `YouTubeChannelClient`

Official YouTube Data API v3 integration (separate from the cookie-based
`YTMusicClient`). Lazy like `GoogleDriveClient`: no network calls or Google
library imports until a channel command runs. Reuses the `google_drive` OAuth
client when `youtube.client_id`/`client_secret` are absent; its token lives in
its own managed `youtube_token` block (`YouTubeTokenStore`, same KEEP fields as
Drive plus `channel_id`). Default scopes:
`https://www.googleapis.com/auth/youtube.upload` and
`https://www.googleapis.com/auth/youtube`. Proxy resolution mirrors Drive
(`youtube.proxy` / system proxy / `--no-proxy` / `--proxy-port`, wired into
`httplib2` via `AuthorizedHttp`).

| Method | Purpose |
|--------|---------|
| `configured` / `is_authorized()` / `status()` | Local state only (no network) |
| `login()` | Installed-app OAuth flow; reads channel title/id; persists token |
| `logout()` | Revoke token at Google, clear `youtube_token` |
| `channel_info()` | Channel snippet/statistics/contentDetails (`channels.list mine=True`) |
| `upload_video(path, title, description, tags, category_id, privacy, publish_at, thumbnail, playlist_id, notify_subscribers, made_for_kids, progress)` | Resumable `videos.insert` (8 MB chunks, progress callback), then optional `thumbnails.set` and `playlistItems.insert`; returns id/URL/status |
| `update_video(video_id, title, description, tags, category_id, privacy, made_for_kids)` | Fetches `videos.list(snippet,status)` then `videos.update` |
| `set_thumbnail(video_id, path)` | `thumbnails.set` (jpg/png ≤ 2 MB) |
| `create_playlist` / `list_playlists` / `add_to_playlist` | Channel playlist CRUD |
| `list_channel_videos(max_results, page_token)` | Newest uploads via the channel's uploads playlist; returns `{videos, next_page_token}` |

API failures are translated into `YouTubeChannelError` with hints for quota
(`quotaExceeded`/`dailyLimitExceeded`/`uploadLimitExceeded`), rate limits,
missing scope (403 `insufficientPermissions`) and expired auth (401).
Transient failures (429/5xx/rate-limit/network) are retried with bounded
exponential backoff by `_execute()` and inside the resumable upload loop. The
thumbnail is validated (exists, jpg/png, ≤ 2 MB) before `videos.insert`, and
post-upload thumbnail/playlist errors are returned as `thumbnail_error` /
`playlist_error` instead of failing the already-completed upload. Quota note:
default 10,000 units/day; one upload costs 1600.

### src/biliup.py — `BiliupClient`

Bilibili channel management for a personal account: wraps the external
`biliup` CLI (`https://github.com/biliup/biliup`, v1.5.1+ — `user videos --json`
requires the newer CLI) and adds lightweight
stats calls against the public Bilibili web endpoints. Lazy: no subprocess or
network calls at import or construction. Login is implemented in Python as an
English browser-link flow (Bilibili TV-app `qrcode/auth_code` + `qrcode/poll`
endpoints, signed with the BiliTV app key; opens the h5 confirmation page with
`webbrowser.open`) and writes a biliup-compatible `LoginInfo` cookie file (`biliup.cookies`, default
`config/biliup_cookies.json`, gitignored, mode 0600); upstream `biliup login`
prompts are Chinese and remain only as a manual fallback for other login
methods. All biliup commands receive the global `-p <proxy>`
(when resolved) and `-u <cookie file>` flags before the subcommand and run
with cwd anchored to the project root.

| Method | Purpose |
|--------|---------|
| `configured` / `binary_found` / `is_authorized()` / `status()` | Local state only: biliup binary discovery, cookie file + `SESSDATA` presence, UID from `token_info.mid`, defaults |
| `login()` / `login_with_browser_link()` / `renew()` / `logout()` | Browser-link login (`webbrowser.open` the TV-app h5 auth page and poll); writes biliup `LoginInfo` JSON with mode 0600. `biliup renew`, delete local cookie file |
| `upload_video(path, title, description, tags, tid, cover, copyright, source, no_reprint, submit)` | Validates metadata, runs `biliup upload` with progress inherited from the CLI (app/web submit interface) |
| `update_video(video_id, title, description, tags, tid, cover, copyright, source, no_reprint)` | Runs `biliup edit <BV…>` with only explicitly supplied fields |
| `list_videos(from_page, max_pages, status)` | Runs `biliup user videos --json <uid>` (public read-only), paginates at 1 s intervals and maps `items` to `{video_id, title, state_desc}`; falls back to legacy `biliup list` TSV parsing when `user videos` is unsupported |
| `show_video(video_id)` | Runs `biliup show <BV…>` and parses its JSON output |
| `comments(video_id, sort, page, page_size)` | Resolves the video aid via `/x/web-interface/view` and fetches public `/x/v2/reply` into `{rpid, uname, message}` (no login required) |
| `reply(video_id, rpid, message, execute)` | Runs `biliup reply` (dry-run by default; `--execute` only after CLI confirmation), forced `rpid`/message args, no shell interpolation |
| `user_info()` / `user_stats()` | Cookie-authenticated `GET /x/web-interface/nav` and public `/x/relation/stat?vmid=<uid>` |
| `video_info(video_id)` / `video_stats(video_id)` | Public `/x/web-interface/view?bvid=<BV…>` including `stat` (view/like/coin/favorite/reply/danmaku/share) |
| `recent_video_stats(limit)` | `list_videos(max_pages=1)` then view stats for the newest N videos, 0.5 s apart; per-video failures are returned as `error` |

Validation: title ≤80 chars, description ≤250, comma-joined tags ≤200,
copyright 1 or 2 (repost requires `source`); CLI upload optionally reads a
metadata sidecar (`<video>.yaml`/`<video>.json`, or `<stem>.yaml`/`<stem>.json`)
and uses it as prompt defaults. Web API errors map `-101` (login expired),
`-352`/`-412` (risk control) and `-509` (rate limit) to actionable messages;
transient HTTP/network errors retry with bounded backoff. Comment replies are
strictly human-in-the-loop in the CLI, with a configurable pause
(`biliup.reply_delay_seconds`, default 6 s) between consecutive replies.

### src/xiaoheihe.py — `XiaoheiheClient`

Xiaoheihe (小黑盒) integration wrapping the external `xiaoheihe-cli`
(`https://github.com/AaronZ345/xiaoheihe-cli`) in JSON mode
(`xiaoheihe-cli -f json <command>`). The upstream CLI is chosen over its MCP
server (a tool-calling layer for AI assistants, no extra capability) and over
raw HTTP (the CLI owns browser/QR login, request signing, session storage,
media uploads and read-back verification). Lazy: no subprocess or network call
at import or construction. The session is kept project-locally by setting
`XHH_OPERATOR_HOME=<xiaoheihe.session_home>` (default `config/xiaoheihe/`,
gitignored, mode 0700/0600); the CLI's own default user-wide session directory
is bypassed unless `session_home` points there. All commands run with cwd
anchored to `PROJECT_ROOT`; writes run a `--dry-run` preview first in the CLI
handler and require confirmation.

| Method | Purpose |
|--------|---------|
| `configured` / `binary_found` / `is_authorized()` / `status()` | Local state only: `xiaoheihe-cli` discovery, `session.json` presence + user id (never exposes cookies), session path, timeout/proxy |
| `login(method, browser, cookie_file, timeout, qr_file)` / `logout()` / `auth_status(offline)` | Interactive browser/QR/cookie-file login (stderr progress inherited); delete local session; `auth status [--offline]` |
| `games(offset, limit, query)` | `games` — personal game records |
| `reviews(platform, offset, limit, summary)` / `review(appid)` | `review list` / `review get` — personal scores and review text |
| `write_review(appid, score, content, edit, dry_run)` / `delete_review(appid, dry_run)` | `review create`/`edit`/`delete`; returns upstream `accepted`/`verified` receipt |
| `feed(offset, limit)` / `profile(limit)` | `feed` / `profile` — home feed and own profile + posts |
| `search(keyword, kind, offset, limit)` | `search` — post / game / topic / user |
| `post(post_id, offset, limit)` / `comments(post_id, sort, offset, limit)` / `posts(offset, limit)` | `post get` / `comment list` / `post list` |
| `comment(post_id, text, reply_id, root_id, target_text, images, dry_run)` | `comment create`/`reply` (text, images, explicit IDs or unique-text targeting) |
| `write_post(title, content, post_kind, tag, images, communities, hashtags, publish, dry_run, content_file, post_id)` / `delete_post(post_id, dry_run, draft)` | `post create`/`edit`/`delete` (draft unless `publish=True`) |

Errors from the CLI's `{"ok": false, "error": {"code", "message"}}` envelope are
turned into `XiaoheiheError(code, exit_code)` with hints for `auth`, `captcha`,
`rate_limit` and `network`. Proxy follows `_resolve_proxy` (`xiaoheihe.proxy` /
system proxy / `--no-proxy` / `--proxy-port`) and is exported to the subprocess
as `HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY` (cleared when direct).

### src/linkedin.py — `LinkedInClient`

Token-only LinkedIn integration (personal member account, no OAuth redirect
flow). The member access token is generated in the LinkedIn Developer Portal
(OAuth 2.0 tools → Create token) with the scopes
`openid profile email w_member_social` and stored in the app-managed
`linkedin_token` block of `config/config.yaml`. Standard self-serve apps get no
refresh token; tokens live ~60 days and are regenerated in the portal.
`LINKEDIN_ACCESS_TOKEN` overrides the stored token. Lazy: no network call or
`requests` import at import/construction.

| Method | Purpose |
|--------|---------|
| `is_authorized()` / `status()` | Local state only: token presence, account/sub/email metadata, scopes, API version, config path |
| `set_token(token)` | Validate a pasted token with `GET /v2/userinfo`, save it plus name/sub/email to `linkedin_token.auth` |
| `profile()` | `GET https://api.linkedin.com/v2/userinfo` — OIDC lite profile (`sub`, `name`, `email`, `picture`, …) |
| `post_text(text, visibility="PUBLIC")` | `POST https://api.linkedin.com/rest/posts` as `urn:li:person:{sub}` (text ≤ 3000 chars, `LinkedIn-Version` header, `x-restli-id` returned as the post URN) |
| `logout()` | Clear the managed `linkedin_token` block (no server-side revoke) |

The API has no public endpoints for reading the feed or searching jobs; both
features are intentionally absent. Proxy follows `_resolve_proxy` (`linkedin.proxy` /
system proxy / `--no-proxy` / `--proxy-port`).

### src/jobs.py — `JobMonitor`

Read-only vacancy monitor for safe public sources (no logins, no auto-apply).
Collects from Telegram public channel previews (`t.me/s/<channel>`),
RemoteOK (`remoteok.com/api`) and Greenhouse public boards
(`boards-api.greenhouse.io/v1/boards/<board>/jobs`), matches keyword regexes
(word-boundary, case-insensitive), dedupes by `source:id` in
`private/jobs/seen.json` and writes `private/jobs/latest.md` and
`private/jobs/latest.json` (full descriptions, for resume tailoring). Lazy: no
network call or `requests` import at construction. All settings come from the
`jobs:` section of `config/config.yaml` with profile-based defaults in code
(`DEFAULT_KEYWORDS`, `DEFAULT_TELEGRAM_CHANNELS`, `DEFAULT_GREENHOUSE_BOARDS`).

| Method | Purpose |
|--------|---------|
| `settings()` | Effective keywords/sources/limits/paths/proxy (local only) |
| `collect_telegram(session, patterns)` | Parse public channel previews; capped per channel (`limit_per_channel`) |
| `collect_remoteok(session, patterns)` | RemoteOK JSON; matches title + tags |
| `collect_greenhouse(session, patterns)` | Public Greenhouse boards; matches job title |
| `scan()` | Run enabled collectors, update `seen.json`, write `latest.md`/`latest.json`; returns `{new, counts, errors, digest_path, latest_json_path}` |

`parse_telegram_posts(html)` is a module-level HTML parser (regex + `html.unescape`)
for the preview markup. Proxy follows `_resolve_proxy` (`jobs.proxy` / system
proxy / `--no-proxy` / `--proxy-port`).

### src/telegram.py — `TelegramClient`

Telegram client with **two transports behind one API**, used for both
**notifications** (push messages to chats) and a **command listener** (Bot API
long-poll `getUpdates`, or Telethon `NewMessage` events). Configuration comes
from the `telegram:` section of `config/config.yaml`; chat ids and the user
allow-list persist in `config/telegram.json` (gitignored, mode 0600).

| Transport | Selected by | Wire |
|-----------|-------------|------|
| `bot-api` (default) | `telegram.transport` absent / `bot-api` | HTTPS to `api.telegram.org` via `requests`, through the **system proxy** (env vars → GNOME settings); `proxy: false` = direct, `proxy_url` = explicit |
| `mtproto` | `telegram.transport: mtproto` | Telethon through an MTProxy (`telegram.mtproto: {host, port, secret}`, e.g. `tg-ws-proxy` on `127.0.0.1:1443`); needs `telegram.api_id` / `api_hash`, session in `config/telegram_mtproto.session` (gitignored). A `mtproto` block without the `transport` opt-in is ignored. |

| Method | Purpose |
|--------|---------|
| `__init__(config, token_file)` | Read token (`TELEGRAM_BOT_TOKEN` env overrides config), `transport`, `api_base`, `api_id`/`api_hash` (`TELEGRAM_API_ID`/`TELEGRAM_API_HASH`), `chats`, `mtproto`; merge persisted state. Bot API: build a `requests.Session` proxied via `_proxy_for()` (system proxy by default). MTProto: store the proxy config only — the Telethon client and its background asyncio loop are created lazily on first use |
| `_call(method, _http_timeout=None, **params)` | Bot API only: POST to `api.telegram.org/bot<token>/<method>` with the supplied HTTP timeout (default 30s); handles `429` (honours `retry_after`, retries once) and non-ok responses (raises `TelegramError`) |
| `_ensure_tg()` / `_run(coro)` | MTProto only: connect the Telethon bot client (constructed **inside** the background loop so it binds to it), sign in with the bot token, and run coroutines on that loop from synchronous code |
| `send_message(chat_id, text)` | `sendMessage` (truncates to 4096 chars) over whichever transport is active |
| `broadcast(text)` | Send to every known chat; returns count sent |
| `is_authorized(user_id)` | True if the allow-list is empty (open) or contains the id |
| `add_chat` / `set_allow` | Persist chat list / allow-list to state |
| `run_commands(handler, echo=None, stop_event=None, poll_timeout=30)` | Blocking command loop; dispatches each authorized message to `handler(update, text)` and sends its return as a reply. `echo` prints a short terminal trace; `stop_event` + `poll_timeout` let the CLI stop the Bot API loop cleanly from another thread. Bot API: long-poll, transient errors back off and retry. MTProto: event handler; the (blocking) handler runs in an executor so the loop stays free |
| `_get_updates(offset, handler, echo=None, poll_timeout=30)` | Bot API only: long-poll `getUpdates` (HTTP timeout `poll_timeout + 10` so the client never wins the long-poll race); registers the first chat for notifications and echoes a trace to the CLI terminal |
| `stop_listener()` | Best-effort disconnect used when stopping an MTProto listener |
| `status()` | Summary for the CLI status screen (calls `getMe` / `get_me`) |

### src/telegram_commands.py — command handlers

`create_handler(yamusic, ytmusic, buildin, tg)` returns a callable command
dispatcher (and exposes `dispatch_local(text)` for the CLI `bot>` prompt). It
maps Telegram commands to the same client methods the curses CLI uses:
`/start`, `/help`, `/status`, `/playlists`, `/ya`, `/transfer`, `/download`,
`/yadownload`, `/liked`, `/maps`, `/notify <text>`. Only users in the allow-list
are served; long operations block the loop and report start + result to the
chat (or to the terminal for local CLI commands). A lock serialises local and
remote command execution.

### src/telegram_user.py — `TelegramUserClient`

A **second** Telethon session, logged in as the *user* rather than the bot. A
bot account has no Saved Messages and cannot enumerate a user's chats, so those
operations live here. It shares `telegram.api_id`/`api_hash` and the MTProto
proxy with the bot but keeps its own authorization in
`config/telegram_user.session` (gitignored); `telegram.phone` is optional
(prompted at login), `TELEGRAM_PHONE` overrides it.

| Method | Purpose |
|--------|---------|
| `configured` | True when `api_id`/`api_hash` are present (login may still be pending) |
| `is_authorized()` | True when the session file holds a logged-in account |
| `login(phone=None)` | Interactive: `send_code_request` → prompt code (empty input = request SMS) → `sign_in`; on `SessionPasswordNeededError` prompts the 2FA password via `getpass`; returns `{id, username, name}`. Flood/`SendCodeUnavailable` errors are translated into actionable `TelegramError` messages |
| `login_qr(timeout=180)` | QR login via `client.qr_login()`: renders the `tg://login` token as a terminal QR (`qrcode`, ASCII) and waits for the scan; asks the 2FA password if the session is still unauthorized afterwards. Best path when code delivery is rate-limited |
| `get_saved_messages(limit=20, offset_id=0)` | `client.get_messages('me', …)` → `[{id, date, text, media, out}]`, newest first; `offset_id=<last id>` pages back; limit capped at 200 |
| `logout()` | `log_out()` on Telegram's side, then removes the local session file |
| `status()` | Never-raising summary: `configured`, `authorized`, `phone`, `session`, `id`/`username`/`name`, `error` |

Both clients use `MTProtoSession` (src/telegram.py) — a background asyncio
loop plus one Telethon client constructed inside that loop. The two sessions
are independent: different session files, separate connections.

### Support modules

- `src/google_oauth.py` — shared Google OAuth 2.0 helpers used by Drive and YouTube: `GoogleTokenStore` (managed YAML token block, mode 0600, cached parse), installed-app loopback flow (`run_installed_flow`), credentials refresh request, `proxy_info`/proxy-bound sessions, credentials JSON reader and token revocation. Proxy applies to login, refresh and API requests.
- `src/paths.py` — project-wide path constants and helpers (`ensure_directories`, `resolve`, `resolve_config`, `browser_auth_file`). All paths anchor to the repo root; no module should use bare relative filenames.
- `src/lyrics.py` — LRC formatting only: `format_timestamp`, `lrc_path_for` (audio path → `.lrc` sidecar), `format_lrc` (metadata header + `[mm:ss.xx]` lines for `TimedLyrics`, untagged text for plain lyrics). No network access; fetching lives in `src/ytmusic.py`.
- `src/config.py:11` — `load_config(path)` → dict; resolves `config.yaml` in `config/` (bare name) or the given path; raises on missing file / YAML error. `update_section(path, key, value)` rewrites one top-level YAML section between `# >>> key …` / `# <<< key <<<` markers, preserving the rest of the file (used for managed `auth` token blocks such as `buildin`, `google_drive_token` and `youtube_token`).
- `src/args.py:4` — argparse; `--no-proxy`, `--proxy-port`, `--no-lyrics`, `--log-file` are defined; the proxy flags are used by `main._resolve_proxy()` (src/args.py:21,26), `--no-lyrics` overrides `ytmusic_download_lyrics`, `--log-file` is parsed but unused.
- `src/proxy.py` — `system_proxy()`: reads `HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY` (any case), then GNOME `org.gnome.system.proxy` settings; normalizes `socks://` and bare `host:port`. No network access.
- `src/config_tools.py` — `python -m src.config_tools inline-browser` writes `config/browser.json` into `config.yaml` as the managed `ytmusic.auth` block (idempotent, preserves the rest of the file).
- `src/logger.py:9` — `setup_logging(level, output_file)`; `get_logger(name)`. **File-only** logging: writes to `<root>/logs/music_api_<ts>.log`, nothing to stdout.
- `src/color.py` — ANSI color helpers (no dependencies); auto-disabled by `NO_COLOR=1` / `TERM=dumb`.

## Data flows

### 1. Transfer liked tracks (Ya → YT)
`CLI.transfer_tracks` (src/cli.py:189) → confirm → `move_tracks` (src/cli.py:146):
`export_liked_tracks()` → reverse order → `import_liked_tracks()` (search + LIKE each) → JSON `{liked_tracks, not_found, errors}` written to `args.output` (default `logs/tracks.json`).

### 2. Tracks out of playlist (YT)
`get_track_out_playlist` (src/ytmusic.py:327): fetch all library playlists; skip playlists in `EXCLUDED_PLAYLIST_IDS`; the playlist with id `LM` is the liked-music source; every other playlist contributes its `videoId`s to a skip set. Result = liked tracks whose `videoId` is not in the skip set.

### 3. Distribute tracks (YT)
`distribute_tracks` (src/ytmusic.py:389): load `data/playlists_map.yaml`; take flow 2's track list; for each mapped playlist, add tracks whose first artist is in the map's `artists` list via `add_playlist_items`.

### 4. Update playlist map (YT)
`update_playlists_map` (src/ytmusic.py:407): list playlists, drop `LM`/`SE`, for each fetch full playlist + artist set → `title(':'→' -') → {id, artists}` YAML written to `data/playlists_map_updated.yaml` (review, then replace `data/playlists_map.yaml`).

### 5. Download all playlists (YT)
`download_all_playlists` (src/ytmusic.py:865): per playlist (excluding `EXCLUDED_PLAYLIST_IDS`) → folder `<ytmusic_download_dir>/<safe_title>/` → load `track_map_<safe_title>.yaml` if present → skip tracks whose `videoId` is in the map **and** whose file still exists on disk → download via `download_track` (yt-dlp) → write the `.lrc` lyrics sidecar → update map (every 5 entries + at end) → aggregate stats printed and logged. A `None` return from `download_track` counts as a failure and the reason is in `logs/download_log_<ts>.log`. YT menu 9 runs `download_missing_lyrics`, which walks the same track maps and backfills sidecars for already-downloaded files.

### 6. Sync playlists from YAML (Ya, destructive)
`sync_playlists_from_yaml` (src/yamusic.py:193): read `data/yamusic.yaml` → index existing playlists by title → create missing ones (`users_playlists_create`) → **clear** each playlist (`delete_tracks_from_playlist`) → select liked tracks where `track artists ∩ playlist artists ≠ ∅` → insert in batches of 50 with the latest revision per batch (API limit workaround).

### 7. Check liked tracks (Ya, destructive)
`check_tracks` (src/yamusic.py:310): fetch each liked short track; if fetch raises, remove it from likes (`users_likes_tracks_remove`). Cleans up dead/region-blocked entries.

### 8. Buildin AI (MCP)
`CLI.buildin_login` (src/cli.py:204) → `BuildinClient.login` (src/buildin.py:164): discover OAuth metadata → dynamic client registration → browser consent (PKCE S256, `127.0.0.1` callback) → token exchange → `config/config.yaml` (`buildin.auth`, managed block). `CLI.buildin_tools` / `buildin_call_tool` (src/cli.py:239,261) → `list_tools()` / `call_tool()` (src/buildin.py:227,231) → MCP `initialize`/`notifications/initialized` on first use → `tools/list` / `tools/call`. A 401 triggers one refresh-token exchange; a 404 triggers one session re-initialization.
   ├── TelegramClient  (src/telegram.py) ──►  Telegram Bot API (requests) / MTProto proxy (Telethon)

### 9. Playlist maps ⇄ Buildin database
`export_maps` (src/buildin_maps.py:53): local YAML → desired records → ensure page/database → query existing records → create/update in batches of 50 via `buildin_mutate_database` (idempotency key per batch) → report unchanged/orphaned. `import_maps` (src/buildin_maps.py:114): `ensure_resources` → `buildin_query_database` paginated → validate platform/external id/kind → return maps + diffs → CLI confirmation → `write_imported_maps` writes both YAML files atomically with `.bak` backups (a platform with no Buildin records keeps its local file).

### 10. Google Drive backup
`CLI.google_drive_login` → `GoogleDriveClient.login`: `InstalledAppFlow` (Desktop-app client) → browser consent → local `127.0.0.1` callback → token saved to `config.yaml` (`google_drive_token`, managed block) with the account email. `google_drive_list` → `list_files` (folder path resolved by lookup; `folder_found=False` → "folder not found"). `google_drive_upload_file` → `resolve_folder` (creates `A/B` path segments as needed) → `upload_file` (resumable >5 MB; a same-named file is updated in place). `google_drive_upload_directory` → `upload_directory` mirrors `<ytmusic_download_dir>` with sub-folders, updates existing names, skips transient files, collects per-file errors, and sends a Telegram completion notice when configured. All Drive requests go through the proxy resolved by `main._resolve_proxy`. Expired access tokens are refreshed transparently and the refreshed token is written back; a revoked/expired refresh token raises `GoogleDriveError` telling the user to log in again.

### 11. YouTube channel uploads
`CLI.youtube_channel_login` → `YouTubeChannelClient.login`: `InstalledAppFlow` (Desktop-app client, optionally the same as Drive) → browser consent with `youtube.upload` + `youtube` scopes → token saved to `config.yaml` (`youtube_token`, managed block) with channel title/id. `youtube_channel_upload_video` → `upload_video` (resumable `videos.insert`; optional thumbnail and playlist add; Telegram notification on success). Other commands map to `update_video`, `set_thumbnail`, `create_playlist`/`list_playlists`/`add_to_playlist`, `list_channel_videos`, `channel_info`. Expired access tokens refresh transparently; revoked tokens raise `YouTubeChannelError` telling the user to log in again.

### 12. Bilibili channel via biliup
`CLI.bilibili_channel_login` → `BiliupClient.login` opens the TV-app confirmation page in the desktop browser (`passport.bilibili.com/x/passport-tv-login/qrcode/auth_code` then polling `qrcode/poll`; 86039 pending, 86090 scanned/pending, 86038 expired) and writes a biliup `LoginInfo` JSON (`platform: BiliTV`) with mode 0600. `bilibili_channel_upload_video` → `upload_video` validates metadata (with optional sidecar defaults), then runs `biliup upload --title … --desc … --tag … --tid … --cover … --copyright … --submit app|web <video>`; output/progress is inherited from the terminal and a Telegram notification is sent on success. `bilibili_channel_update_video` → `biliup edit <BV…>`; `list_videos` → `biliup user videos --json` parsed from the JSON envelope (legacy `biliup list` TSV fallback on older CLIs); `comments` → public `/x/v2/reply`; `reply` → `biliup reply [--execute]`; `renew` → `biliup renew`. Subprocess output is decoded as UTF-8 with replacement on all platforms. Stats: `user_info` calls `/x/web-interface/nav` with the cookie header, `user_stats` calls `/x/relation/stat`, `video_info`/`recent_video_stats` call `/x/web-interface/view?bvid=…`. The comment-reply command prints numbered comments, asks for one reply at a time, requires `[y/N]` confirmation, and sleeps `reply_delay_seconds` between sends. Logout deletes the local cookie file.

### 13. Xiaoheihe via xiaoheihe-cli
`CLI.xiaoheihe_login` → `XiaoheiheClient.login` runs `xiaoheihe-cli -f json login` with method-specific flags (`--browser` + optional browser name, plain `login` for QR, or `--cookie-file <path>`), inherits stderr so browser/QR prompts are visible, and stores the session under `config/xiaoheihe/session.json` via `XHH_OPERATOR_HOME`. Read commands (`games`, `review list/get`, `feed`, `profile`, `search`, `post get`, `comment list`) and writes (`review create/edit/delete`, `comment create/reply`, `post create/edit/delete`) map to the corresponding JSON CLI subcommands; the CLI handler previews every write with `--dry-run` and asks `[y/N]` before the real call. Post IDs/URLs are normalized (`.../link/<id>` → `<id>`). Replies target a comment either by explicit `reply-id` + `root-id` or by unique full comment text (`--target-text`). The result keeps the upstream `accepted`/`verified` distinction; a missing read-back verification is reported as a warning and never retried automatically. Successful writes send a Telegram notification when configured. Logout deletes the local session via `xiaoheihe-cli -f json logout`.

### 14. LinkedIn profile & posting
`CLI.linkedin_set_token` → `LinkedInClient.set_token` validates the pasted Token Generator token with `/v2/userinfo` and writes `linkedin_token.auth` in `config.yaml`; `linkedin_status` shows local metadata and queries the profile; `linkedin_profile` prints `/v2/userinfo` fields; `linkedin_post` previews the text, asks `[y/N]`, then `post_text` calls `/rest/posts` as `urn:li:person:{sub}` and prints the post URN/URL (Telegram notification on success); `linkedin_logout` clears the token block.

### 15. Job Monitor scan
`CLI.jobs_scan` → `JobMonitor.scan` runs enabled collectors (Telegram public channels, RemoteOK, Greenhouse), filters by keyword regexes, skips IDs already in `private/jobs/seen.json`, records new ones and writes `private/jobs/latest.md` + `latest.json`. Per-source errors are returned in `errors` without aborting the other sources; the CLI prints a summary and the first 20 new items. `jobs_show_digest` prints the last digest; `jobs_settings` prints effective settings. Read-only: no applications are sent.

## File schemas

| File | Written by | Schema |
|------|-----------|--------|
| `config/config.yaml` | user (+ app for `buildin.auth` / `ytmusic.auth` / `google_drive_token.auth` / `youtube_token.auth` / `linkedin_token.auth`) | optional `yamusic_token` (Yandex Music disabled when absent); optional `ytmusic_download_dir: <path>` (YT output root, relative to repo root, default `downloads`), optional `ytmusic:` (`proxy: <url> | system | false` — absent means auto-detect the system proxy, plus the managed `auth` block with the YouTube browser headers; YouTube Music disabled when `auth` is absent and no legacy `config/browser.json` exists), optional `buildin:` (`mcp_url`, managed `auth` with `{access_token, refresh_token, expires_at, client_id, client_secret?, resource, token_endpoint}`), optional `google_drive:` (`client_id`, `client_secret`, `folder`, optional `scopes`, `credentials_file`) plus the managed `google_drive_token:` block (`auth` with `{token, refresh_token, token_uri, client_id, client_secret, scopes, universe_domain, expiry, account}`), optional `telegram:` (`token`, `transport: bot-api | mtproto`, `api_id`, `api_hash`, `phone`, `chats`, `api_base`, `proxy: false | system | <url>`, `proxy_url`, `mtproto: {host, port, secret}`), optional `youtube:` (`client_id`/`client_secret` optional fallback to `google_drive`, `default_privacy`, `category_id`, `scopes`, `credentials_file`, `proxy`) plus managed `youtube_token:` (`auth` with `{token, refresh_token, token_uri, client_id, client_secret, scopes, universe_domain, expiry, account, channel_id}`), optional `biliup:` (`binary`, `cookies`, `default_tid`, `default_copyright`, `submit`, `reply_delay_seconds`, `timeout`, `proxy`), optional `xiaoheihe:` (`binary` default `xiaoheihe-cli`, `session_home` default `config/xiaoheihe`, `timeout` default 120, `login_timeout` default 300, `proxy`), optional `linkedin:` (`scopes`, `version`, `proxy`) plus managed `linkedin_token:` (`auth` with `{access_token, account, sub, email, scopes, obtained_at}`), optional `jobs:` (`keywords`, `telegram`, `telegram_channels`, `remoteok`, `greenhouse`, `greenhouse_boards`, `limit_per_source`, `limit_per_channel`, `timeout`, `proxy`); mode 0600; gitignored |
| `config/ex_config.yaml` | repo | template for the above |
| `config/browser.json` | `ytmusicapi browser --file config/browser.json` (optional) | legacy ytmusicapi headers-auth file (live cookies; sensitive); used only when `ytmusic.auth` is absent |
| `config/buildin_music.json` | Buildin menu 6 | `{page_id, database_id}` cache for the `Music Library` page and `Playlists` database; gitignored |
| `config/telegram.json` | Telegram listener / menu 4 | `{chats: [<chat id>], allow: [<user id>]}`; gitignored |
| `config/telegram_mtproto.session` | MTProto transport | Telethon SQLite session (auth key + DC); created on first connect; gitignored |
| `config/telegram_user.session` | Telegram User Account (API) → Log in | Telethon SQLite session for the **user account** (Saved Messages); gitignored |
| `config/biliup_cookies.json` | Bilibili menu → Log in (browser link; or manual `biliup login`) | biliup `LoginInfo` JSON: `cookie_info.cookies` (SESSDATA/bili_jct/…), `token_info` (mid/tokens), `sso`, `platform: BiliTV` (unsupported values such as `Web` are normalized to `BiliTV` before biliup commands); live session, mode 0600, gitignored |
| `config/xiaoheihe/session.json` | Xiaoheihe menu → Log in (via `xiaoheihe-cli`) | `xiaoheihe-cli` session: `{user_id, cookies: [{name, value, domain, path, secure}]}`; live session, dir 0700 / file 0600, gitignored |
| `data/playlists_map.yaml` | YT menu 5 / user | `Title: {id: PLxxxx, artists: [..]}` |
| `data/playlists_map_updated.yaml` | YT menu 5 | same schema; staging copy produced by the update command |
| `data/yamusic.yaml` | Ya menu 4 / user | `Title: {kind: 1084, artists: [..]}` |
| `data/temp_playlist_map.yaml` | Ya menu 4 | same schema as `data/yamusic.yaml` |
| `<ytmusic_download_dir>/<P>/track_map_<P>.yaml` | flow 5 | `<video_id>: {video_id, title, artist, file_path, filename, playlist, playlist_id, downloaded_at}` |
| `<ytmusic_download_dir>/<P>/<artist> - <title>.lrc` | flow 5 / YT menu 9 | LRC: `[ti:]`/`[ar:]`/`[al:]`/`[by:]`/`[re:]`/`[offset:]` header + `[mm:ss.xx]line` (timed) or bare lines (plain) |
| `logs/tracks.txt` | YT menu 4 | TSV: `artist \t title \t videoId` |
| `logs/tracks.json` | flow 1 | `{liked_tracks: [{artist,name}], not_found: [...], errors: [...]}` |
| `logs/music_api_<ts>.log` | src/logger.py | timestamped app log |
| `logs/download_log_<ts>.log` | src/ytmusic.py | download-only log |

All YAML in the repo uses UTF-8 with `allow_unicode=True` (Cyrillic/Georgian titles).

## External dependencies & services

- **Yandex Music** (`yandex-music` 2.2.0): OAuth token; always direct — `_DirectRequest` (src/yamusic.py) stops `requests` from merging the system proxy env vars (the proxy is for YouTube and causes TLS resets / a foreign content region on Yandex); used for likes, playlists, downloads.
- **YouTube Music** (`ytmusicapi` 1.11.5): browser-cookie auth via `ytmusic.auth` in `config/config.yaml` (legacy `config/browser.json` fallback); requests use the system proxy when one is configured, an explicit `ytmusic.proxy`, or `--proxy-port`, and go direct with `--no-proxy` / `ytmusic.proxy: false`.
- **yt-dlp** (2026.08.19, keep it current) + **ffmpeg**: download & MP3 transcode; uses the same resolved proxy as the API client (system proxy by default, `''` = direct) and the same account cookies (`ytmusic.auth.cookie` → temporary 0600 cookie file in `logs/`). Options are passed in code — the Python API does **not** read `~/.config/yt-dlp/config`. YouTube extraction additionally requires a JS runtime (`node` ≥20 or `deno`; default is `deno` only, the code enables both) plus the EJS solver script (`remote_components: ['ejs:github']`, fetched from GitHub once and then cached).
- **Buildin.ai MCP** (`https://mcp.buildin.ai/message`): optional; direct HTTPS (no SOCKS5), OAuth 2.1 with dynamic client registration and PKCE, no API key. Only used when a Buildin command is invoked.
- **Google Drive API** (`google-api-python-client` + `google-auth-oauthlib`): optional; OAuth 2.0 Desktop-app client, scope `https://www.googleapis.com/auth/drive` by default, token in `config/config.yaml` (`google_drive_token`). Only used when a Drive command is invoked. Drive traffic uses the same resolved route as YouTube (`main._resolve_proxy` → `google_drive.proxy` / system proxy / `--no-proxy` / `--proxy-port`), passed explicitly to `httplib2` (HTTP, SOCKS4 or SOCKS5); the token-revoke POST uses the same proxy.
- **YouTube Data API v3** (`google-api-python-client` + `google-auth-oauthlib`): optional; reuses the Google OAuth Desktop-app client (Google Cloud project with YouTube Data API v3 enabled and `youtube.upload`/`youtube` scopes on the consent screen), token in `youtube_token`. Only used when a YouTube Channel command is invoked. Same proxy mechanism as Drive; quota is 10,000 units/day by default (1600 per upload).
- **biliup CLI** (`https://github.com/biliup/biliup`, external binary): optional; used for Bilibili renew/upload/edit/list/show/comments/reply; login is an in-app English browser-link flow (TV-app auth/poll). Install the release binary (`biliupR-v*-x86_64-linux.tar.xz`) or `npm i -g @biliup/cli`, or point `biliup.binary` at it. Session cookies live in `config/biliup_cookies.json` (written by the English browser-link login or `biliup login`, mode 0600, gitignored). Statistics use `requests` against public endpoints `/x/web-interface/nav`, `/x/relation/stat`, `/x/web-interface/view`. Proxy follows `_resolve_proxy` (`biliup.proxy` / system proxy / `--no-proxy` / `--proxy-port`) and is passed to biliup as `-p` and to web requests. `bilibili-api-python` (`Nemo2011/bilibili-api`) is deliberately not used — it was shut down permanently in 2026.
- **xiaoheihe-cli** (`https://github.com/AaronZ345/xiaoheihe-cli`, external CLI): optional; install with `uv tool install git+https://github.com/AaronZ345/xiaoheihe-cli.git` (Python ≥3.11; not on PyPI) or point `xiaoheihe.binary` at it. Used through its JSON CLI mode (`xiaoheihe-cli -f json <command>`) for login, personal games/reviews, community feed/search/posts/comments, review writes, post draft/publish/edit/delete. Session cookies live in `config/xiaoheihe/session.json` (via `XHH_OPERATOR_HOME`; dir 0700 / file 0600, gitignored). Its MCP server (`xiaoheihe-cli mcp`) and REST server (`xiaoheihe-cli api`) are deliberately not used — the app is a deterministic CLI, not an LLM/remote client. Proxy follows `_resolve_proxy` (`xiaoheihe.proxy` / system proxy / `--no-proxy` / `--proxy-port`) and is exported to the subprocess as `HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY`.

## Known issues / tech debt

1. Hardcoded demo values in `cli.py` (playlist index 1, video id `9zhK-QaEYZY`).
2. `--no-proxy` / `--proxy-port` (src/args.py:21,26) override `ytmusic.proxy` and system-proxy detection for the YouTube clients; `--log-file` (src/args.py:39) is still parsed but unused.
3. `YTMusicClient.__init__` performs no lazy init and `main.py` initializes both clients unconditionally — a proxy/network failure blocks startup even for Yandex-only work.
4. `config/config.yaml` holds a plaintext token; security depends entirely on `.gitignore`.
5. YouTube auth cookies were committed historically (`config/browser.json`); the file is gitignored and untracked, and the cookies now live in `config/config.yaml` — the exposed ones should still be rotated (see AGENTS.md Security).
6. No tests, no CI, no non-interactive mode; verification is manual.
7. Broad `try/except` around library calls hides error details. yt-dlp failures are an exception: `download_track` logs the real reason via `YtdlpLogger` (src/ytmusic.py:27) and returns `None`.
8. `get_playlist_artists` (YT) assumes `track["artists"]` is present for every track; malformed entries raise.
9. **yt-dlp must be kept current.** The old build (2026.3.17) failed every YouTube download with a 403 on the media request; updating yt-dlp (2026.08.19) fixed it. When downloads suddenly 403 again, update yt-dlp first. Note: the `download_track` opts (`js_runtimes`, `remote_components`) are required on modern yt-dlp for YouTube extraction.
10. `make clean` removes `__pycache__` only; `downloads/` cleanup is manual.
11. **Buildin map sync has no record deletion.** `BuildinClient` is generic, and `src/buildin_maps.py` adds the playlist-map workflow; the Buildin MCP API exposes no record-deletion tool, so removing a playlist locally leaves an orphan in Buildin (export reports it) that must be deleted in the UI. Importing keeps a platform's local YAML file when Buildin has no records for that platform, to avoid accidental wipes.
12. **Google Drive scope trap.** Tokens minted with a narrower scope (e.g. the read-only `drive.metadata.readonly` from the quickstart example) authenticate fine but fail uploads with HTTP 403 `insufficientPermissions`. Log out and log in again after changing `google_drive.scopes`. Also, an OAuth consent screen left in *Testing* mode expires refresh tokens after 7 days — the CLI then asks for a new login.
13. **Drive uploads replace same-named files.** `upload_file` updates an existing file with the same name in the target folder (no duplicates on repeated backups), which also means a manually edited file with that name is overwritten — upload into a dedicated folder (`google_drive.folder`, default `Music`) to keep the blast radius small.
14. **Timed lyrics require a logged-out client.** `get_lyrics(..., timestamps=True)` switches `ytmusicapi` to the `ANDROID_MUSIC` context, and YouTube answers HTTP 400 when that request carries the browser auth headers from `ytmusic.auth`. `YTMusicClient._lyrics_client()` therefore uses a second, unauthenticated `YTMusic` sharing the same proxied session; the authenticated client is only a plain-text fallback. Timed lyrics are also not available for every track — the sidecar then contains the plain text. LRC generation itself lives in `src/lyrics.py`; write failures never fail a download.
