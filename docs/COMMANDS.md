# Command Reference

Full user-facing reference for the interactive CLI, with implementation mapping.
Implementation column points to `file:line` of the handler and the client method it calls.

## Startup

```bash
uv sync                        # first time / after dependency changes
uv run main.py [flags]         # or: make run
```

### Flags (src/args.py)

| Flag | Default | Status | Description |
|------|---------|--------|-------------|
| `--config PATH` | `config/config.yaml` | wired | YAML file with the Yandex token; a bare name is looked up in `config/` (then the legacy repo root) |
| `--output NAME` | `tracks.json` | wired | Transfer result JSON; relative paths are placed under `logs/` (main.py:30) |
| `--no-proxy` | off | wired | Forces a direct connection, ignoring the system proxy and `ytmusic.proxy` / `google_drive.proxy` / `youtube.proxy` / `biliup.proxy` / `xiaoheihe.proxy` |
| `--proxy-port N` | — | wired | Routes YouTube/Google calls through `socks5://127.0.0.1:N` (e.g. `9150` for Tor); wins over config and the system proxy |
| `--no-lyrics` | off | wired | Skips synced-lyrics (`.lrc`) fetching for YouTube Music downloads; overrides `ytmusic_download_lyrics` |
| `--log-level LEVEL` | `INFO` | wired | `DEBUG`–`CRITICAL` |
| `--log-file NAME` | — | **parsed, unused** | Not passed to `setup_logging` |

## Interaction model

`CLI.run()` (src/cli.py) is a curses-based interactive loop. Every menu is a full-screen arrow-key interface (`_select`):

**Key bindings (all menus):**

| Key | Action |
|-----|--------|
| `↑` / `↓` / `j` / `k` | Move highlight (wraps around) |
| `Enter` | Select highlighted item |
| `1`–`9` (or `0` for 10th) | Quick-pick without navigating |
| `q` / `Esc` | Go back to mode selection (top-level: quit) |

**Flow:**

1. **Mode selection** (curses): configured services only — YouTube Music / Yandex Music / Buildin AI / Telegram Bot (Bot API) / Telegram User Account (API) / Google Drive / YouTube Channel / Bilibili Channel / Xiaoheihe. YouTube Music and Yandex Music are hidden when their credentials are absent. `q`/`Esc` exits.
2. Inside a mode (curses sub-menu): navigate, select a command. `q`/`Esc` returns to mode selection.
3. After a command completes, `_pause()` prints `Press Enter to continue...` and waits — results stay on screen.
4. `Ctrl+C` quits gracefully; unexpected exceptions print a red `Error: ...` and return to the menu.

Output colors: cyan (titles/URLs), green (success), yellow (warnings/prompts), red (errors), bold (summaries). Set `NO_COLOR=1` to disable.

Quitting does not require confirmation; all commands act immediately on live accounts.

---

## YouTube Music mode

Handler: `_dispatch_yt(idx)` (src/cli.py). Menu items in `CLI.YT_MENU`.

| # | Action | Implementation | Side effects / notes |
|---|--------|----------------|----------------------|
| 1 | List playlists | `list_playlists` (src/cli.py) → `YTMusicClient.get_playlists` (src/ytmusic.py:172) | Prints `title: playlistId` (up to 100 playlists) |
| 2 | Playlist artists | `get_playlist_artists` (src/cli.py) → `get_playlist/get_playlist_artists` (src/ytmusic.py:227,235) | **Hardcoded to `playlists[1]`** — effectively a debug command |
| 3 | Tracks out of playlist | `_dispatch_yt[2]` → `get_track_out_playlist` (src/ytmusic.py:334) | Read-only; walks every library playlist (slow on big libraries) |
| 4 | Print tracks to file | `_dispatch_yt[3]` → `print_tracks` (src/ytmusic.py:374) | Writes `logs/tracks.txt` (artist/title/videoId, TSV) |
| 5 | Update playlist map | `_dispatch_yt[4]` → `update_playlists_map` (src/ytmusic.py:407) | Writes `data/playlists_map_updated.yaml`; excludes `LM`/`SE` |
| 6 | Distribute tracks | `_dispatch_yt[5]` → `distribute_tracks` (src/ytmusic.py:391) | **Mutates YouTube playlists** based on `data/playlists_map.yaml` artist match |
| 7 | Download all playlists | `_dispatch_yt[6]` → `download_all_playlists` (src/ytmusic.py:865) | yt-dlp (system proxy by default, or `ytmusic.proxy` / `--no-proxy`); writes `<ytmusic_download_dir>/<Playlist>/` and `track_map_*.yaml`; skips `LM`/`SE`; resumable; failed downloads return `None` and log the reason to `logs/download_log_*.log` |
| 8 | Download track | `_dispatch_yt[7]` → `download_track` (src/ytmusic.py:731) | **Hardcoded demo video id `9zhK-QaEYZY`**; saves to `<ytmusic_download_dir>/`; also writes the `.lrc` sidecar |
| 9 | Download lyrics for existing tracks | `_dispatch_yt[8]` → `download_missing_lyrics` (src/ytmusic.py:654) | Walks `track_map_*.yaml` under `<ytmusic_download_dir>`, fetches timed lyrics for MP3s without a `.lrc`; prints fetched/skipped/no-lyrics/missing counts |

## Yandex Music mode

Handler: `_dispatch_ya(idx)` (src/cli.py). Menu items in `CLI.YA_MENU`.

| # | Action | Implementation | Side effects / notes |
|---|--------|----------------|----------------------|
| 1 | Transfer to YouTube Music | `transfer_tracks` (src/cli.py) → `move_tracks` (src/cli.py) | Asks `y/n`; searches and **likes each track on YouTube**; writes result JSON (`--output`, default `logs/tracks.json`); slow (1 search per track) |
| 2 | Download playlists | `_dispatch_ya[1]` → `download_playlists` (src/yamusic.py:179) | MP3 via Yandex API into `downloads/<Playlist>/`; existing files skipped by filename |
| 3 | Download liked tracks | `_dispatch_ya[2]` → `download_like_tracks` (src/yamusic.py:184) | Into `downloads/Like/` |
| 4 | Get playlist map | `_dispatch_ya[3]` → `playlist_map` (src/yamusic.py:85) | Writes `data/temp_playlist_map.yaml` |
| 5 | Remove broken liked tracks | `_dispatch_ya[4]` → `check_tracks` (src/yamusic.py:308) | **Destructive**: unlikes tracks that fail to fetch (per-track error print) |
| 6 | Sync playlists from YAML | `_dispatch_ya[5]` → `sync_playlists_from_yaml` (src/yamusic.py:191) | **Destructive**: clears each playlist in the YAML, then refills from liked tracks by artist match; creates missing playlists; batches of 50 |

## Buildin AI mode

Handler: `_dispatch_buildin(idx)` (src/cli.py). Menu items in `CLI.BUILDIN_MENU`.
The client is `BuildinClient` (src/buildin.py:130); it speaks MCP Streamable HTTP
and uses the OAuth metadata advertised by the MCP endpoint. Startup performs no
Buildin network calls.

| # | Action | Implementation | Side effects / notes |
|---|--------|----------------|----------------------|
| 1 | Log in | `buildin_login` (src/cli.py) → `BuildinClient.login` (src/buildin.py:164) | Discovers OAuth metadata, dynamically registers a public client, opens the browser, waits up to 300s for a `127.0.0.1` callback, exchanges the code (PKCE S256); writes credentials to `config/config.yaml` (`buildin.auth`) |
| 2 | Status | `buildin_status` (src/cli.py) → `BuildinClient.status` (src/buildin.py:153) | Prints endpoint, token file, authorization state and expiry; no network |
| 3 | List MCP tools | `buildin_tools` (src/cli.py) → `BuildinClient.list_tools` (src/buildin.py:227) | Calls `tools/list`; auto-login if needed; prints names + descriptions |
| 4 | Call MCP tool | `buildin_call_tool` (src/cli.py) → `BuildinClient.call_tool` (src/buildin.py:231) | Prompts for tool name + JSON object; calls `tools/call`; prints text content or raw JSON |
| 5 | Log out | `buildin_logout` (src/cli.py) → `BuildinClient.logout` (src/buildin.py:223) | Deletes the token file and resets the MCP session |
| 6 | Export maps | `buildin_export_maps` (src/cli.py) → `export_maps` (src/buildin_maps.py:53) | Creates/reuses the *Music Library* page + *Playlists* database, then creates/updates one record per playlist (matched by Platform+Title); remote write |
| 7 | Import maps | `buildin_import_maps` (src/cli.py) → `import_maps` / `write_imported_maps` (src/buildin_maps.py:114,138) | Reads the database, prints a per-platform diff, asks `y/n`, then rewrites `data/playlists_map.yaml` and `data/yamusic.yaml` with `.bak` backups; keeps a file whose platform has no records |

Transport details (src/buildin.py:435-556): `initialize` +
`notifications/initialized`, `Mcp-Session-Id`/`MCP-Protocol-Version` headers,
JSON and `text/event-stream` responses, one automatic token refresh on HTTP
401, and one session re-initialization on HTTP 404. `BUILDIN_ACCESS_TOKEN`
overrides the stored access token (useful for scripts/tests).

Buildin map model (src/buildin_maps.py):

- Page `Music Library` (top-level, created on first export) → database `Playlists`.
- Record properties: `Title`, `Platform` (`YouTube`/`Yandex`), `External ID`
  (YouTube playlist id / Yandex kind), `Artists` (one name per line).
- Page/database IDs are cached in `config/buildin_music.json`; delete it to
  force rediscovery.
- Buildin has no record-deletion tool: locally removed playlists are reported
  as orphaned by export and must be deleted in the Buildin UI.

## Google Drive mode

Handler: `_dispatch_google_drive(idx)` (src/cli.py). Menu items in
`CLI.GOOGLE_DRIVE_MENU`. The client is `GoogleDriveClient` (src/googledrive.py);
startup performs no Drive network calls and imports no Google libraries.

| # | Action | Implementation | Side effects / notes |
|---|--------|----------------|----------------------|
| 1 | Log in | `google_drive_login` (src/cli.py) → `GoogleDriveClient.login` (src/googledrive.py) | Desktop-app OAuth: opens the browser, waits for a `127.0.0.1` callback; writes `config.yaml` → `google_drive_token` (managed block, mode 0600) with the account email |
| 2 | Status | `google_drive_status` → `status()` / `about()` | Local auth state (no network) plus account email and Drive storage usage when authorized |
| 3 | List files | `google_drive_list` → `list_files()` | Prompts for a folder name (blank = `google_drive.folder`; `A/B` paths supported); prints name, size, MIME type, id and modified time. Lookup only — a missing folder prints "folder not found" (`folder_found=False`) instead of an empty list |
| 4 | Upload a file | `google_drive_upload_file` → `resolve_folder()` + `upload_file()` | Prompts for a local file and Drive folder; creates missing folders; resumable above 5 MB; a same-named file is updated in place; prints the `webViewLink` |
| 5 | Upload downloads folder | `google_drive_upload_directory` → `upload_directory()` | Mirrors `<ytmusic_download_dir>` (sub-folders included) into the Drive folder after `y/N`; updates existing names instead of duplicating; skips `.tmp`/`.part`; reports per-file failures; Telegram notification when configured |
| 6 | Log out | `google_drive_logout` → `logout()` | Revokes the token at `oauth2.googleapis.com/revoke` (token in the POST body, through the resolved proxy) and clears the managed block |

Items 3–5 call `google_drive_ensure_login` and start the browser login when the
token is missing. Expired access tokens refresh automatically (written back to
the managed block); a dead refresh token raises a "log in again" error. The
default scope is the full `https://www.googleapis.com/auth/drive`; configure
`google_drive.scopes` before logging in to narrow it. Drive traffic uses the
same proxy resolution as YouTube: `google_drive.proxy` (URL | `system` |
`false`, absent = system proxy), with `--no-proxy` / `--proxy-port N` taking
precedence; HTTP and SOCKS4/SOCKS5 URLs are supported.

## YouTube Channel mode

Handler: `_dispatch_youtube_channel(idx)` (src/cli.py). Menu items in
`CLI.YOUTUBE_CHANNEL_MENU`. The client is `YouTubeChannelClient` (src/youtube.py,
YouTube Data API v3); it reuses the `google_drive` OAuth client when `youtube`
has no id/secret and stores its token in the managed `youtube_token` block.
Startup performs no YouTube network calls.

| # | Action | Implementation | Side effects / notes |
|---|--------|----------------|----------------------|
| 1 | Log in | `youtube_channel_login` → `YouTubeChannelClient.login` | Desktop-app OAuth with `youtube.upload` + `youtube` scopes; writes `youtube_token` with channel title/id |
| 2 | Status | `youtube_channel_status` → `status()` / `channel_info()` | Local auth state plus channel title, subscribers and video count |
| 3 | Upload video | `youtube_channel_upload_video` → `upload_video()` | Prompts for file/title/description/tags/privacy/category/optional thumbnail/playlist; resumable upload with progress; confirms before uploading; Telegram notification on success |
| 4 | Update video | `youtube_channel_update_video` → `update_video()` | Updates only the fields given (blank = keep) |
| 5 | Set thumbnail | `youtube_channel_set_thumbnail` → `set_thumbnail()` | jpg/png up to 2 MB |
| 6 | Create playlist | `youtube_channel_create_playlist` → `create_playlist()` | Channel playlist with privacy prompt |
| 7 | List playlists | `youtube_channel_list_playlists` → `list_playlists()` | Prints title, privacy, item count and id |
| 8 | Add video to playlist | `youtube_channel_add_to_playlist` → `add_to_playlist()` | Prompts for video id + playlist id |
| 9 | List channel videos | `youtube_channel_list_videos` → `list_channel_videos()` | Newest uploads from the uploads playlist |
| 10 | Log out | `youtube_channel_logout` → `logout()` | Revokes token and clears `youtube_token` |

Items 3–9 call `youtube_channel_ensure_login` and start login when needed.
Mutations (upload, update, thumbnail, playlist create/add) ask for `[y/N]`
confirmation; upload validates the thumbnail before uploading and reports any
post-upload thumbnail/playlist failure without hiding the uploaded video id.
List commands warn when `nextPageToken` indicates more pages. Transient API
errors (429/5xx/rate limits) are retried with bounded backoff, including inside
the resumable upload loop. Quota costs: upload 1600 units, metadata update 50,
thumbnail set 50, playlist insert 50, reads 1 (default quota 10,000 units/day).

## Bilibili Channel mode (biliup)

Handler: `_dispatch_bilibili(idx)` (src/cli.py). Menu items in
`CLI.BILIBILI_MENU`. The client is `BiliupClient` (src/biliup.py): login opens a browser
confirmation link (TV-app auth/poll) implemented in Python, the external
`biliup` CLI handles upload/edit/list/comments/reply/renew, and profile/video
stats use public Bilibili web endpoints with the same cookie file. Requires the
`biliup` binary in `PATH` (or `biliup.binary`); startup performs no subprocess
or network call.

| # | Action | Implementation | Side effects / notes |
|---|--------|----------------|----------------------|
| 1 | Log in (browser link) | `bilibili_channel_login` → `BiliupClient.login` | Opens the TV-app confirmation page in the desktop browser and polls until confirmed; writes a biliup-compatible `config/biliup_cookies.json` (mode 0600). `biliup login` remains a manual fallback for SMS/QR/password (Chinese prompts) |
| 2 | Status | `bilibili_channel_status` → `status()` / `user_info()` / `user_stats()` | Local binary/cookie state, UID, defaults; then profile name/mid from `/x/web-interface/nav` and followers/following from `/x/relation/stat` |
| 3 | Upload video | `bilibili_channel_upload_video` → `upload_video()` | Prompts file/title/description/tags/tid/copyright/source/no_reprint/cover (optional metadata sidecar as defaults); confirms; runs `biliup upload` with live progress; Telegram notification on success |
| 4 | Update video | `bilibili_channel_update_video` → `update_video()` | Blank = keep; runs `biliup edit <BV…>` with only supplied fields |
| 5 | List channel videos | `bilibili_channel_list_videos` → `list_videos()` | Runs `biliup user videos --json` (falls back to legacy `biliup list`); prints BV id and title |
| 6 | Recent video stats | `bilibili_channel_recent_stats` → `recent_video_stats()` | Prompts count (default 5); fetches `/x/web-interface/view` for newest videos (0.5 s apart); prints views/likes/coins/favorites/replies/danmaku |
| 7 | Video details / stats | `bilibili_channel_video_details` → `video_info()` | Shows title/owner/duration/description/URL and view/like/coin/favorite/reply/danmaku/share stats |
| 8 | Comments & reply | `bilibili_channel_comments_reply` → `comments()` / `reply(..., execute=True)` | Lists comments with rpid/uname via public `/x/v2/reply`; asks for comment number + reply text; requires `[y/N]` confirmation; calls `biliup reply --execute`; sleeps `biliup.reply_delay_seconds` (default 6 s) between consecutive replies; Telegram notification per reply |
| 9 | Renew login (biliup) | `bilibili_channel_renew` → `renew()` | Runs `biliup renew` to refresh cookies |
| 10 | Log out (delete cookies) | `bilibili_channel_logout` → `logout()` | Deletes the local `config/biliup_cookies.json` after confirmation (no server-side revoke) |

Items 3–9 call `bilibili_channel_ensure_login` and start the browser-link login
when the cookie file is missing. Upload limits: title ≤80 chars, description ≤250,
tags total ≤200; `copyright=2` requires a source. Stats endpoint errors are
mapped with hints (`-101` login expired, `-352`/`-412` risk control, `-509`
rate limit) and transient HTTP errors retry with bounded backoff. `biliup.proxy`
uses the same proxy rules as `ytmusic.proxy`; `--no-proxy` / `--proxy-port N`
also apply. Keep comment replies human-confirmed and infrequent; use a stable
IP and pauses to avoid anti-spam filters.

## Xiaoheihe mode (xiaoheihe-cli)

Handler: `_dispatch_xiaoheihe(idx)` (src/cli.py). Menu items in
`CLI.XIAOHEIHE_MENU`. The client is `XiaoheiheClient` (src/xiaoheihe.py): it
shells out to `xiaoheihe-cli -f json <command>` and parses the JSON envelope.
The upstream CLI owns browser/QR login, request signing and session storage
(project-local `config/xiaoheihe/session.json` via `XHH_OPERATOR_HOME`).
Requires the `xiaoheihe-cli` executable in `PATH` (or `xiaoheihe.binary`);
startup performs no subprocess or network call.

| # | Action | Implementation | Side effects / notes |
|---|--------|----------------|----------------------|
| 1 | Log in (browser / QR / cookie) | `xiaoheihe_login` → `XiaoheiheClient.login` | Prompts method: browser (optional browser name, e.g. `chrome`/`chromium`/`firefox`/`brave`), QR code (scan with the Xiaoheihe app), or cookie-file import; runs `xiaoheihe-cli -f json login …`; writes session to `config/xiaoheihe/session.json` (mode 0700 dir / 0600 file) |
| 2 | Status | `xiaoheihe_status` → `status()` / `auth_status()` | Local binary/session state + user id + proxy; if a session exists, verifies it online via `auth status` |
| 3 | My games | `xiaoheihe_games` → `games()` | Prompts limit/offset/name filter; runs `games` |
| 4 | My reviews | `xiaoheihe_reviews` → `reviews()` | Prompts limit/offset/platform/summary; runs `review list` (summary avoids one request per game) |
| 5 | Get review | `xiaoheihe_review_get` → `review()` | Prompts appid; runs `review get`, prints score and full review text |
| 6 | Create / edit / delete review | `xiaoheihe_review_write` → `write_review()` / `delete_review()` | Runs a `--dry-run` preview, shows the plan, requires `[y/N]`, then executes; prints `accepted` / `verified` |
| 7 | Home feed | `xiaoheihe_feed` → `feed()` | Prompts limit/offset; runs `feed` |
| 8 | Profile & my posts | `xiaoheihe_profile` → `profile()` | Prompts recent post count; runs `profile` |
| 9 | Search | `xiaoheihe_search` → `search()` | Prompts keyword/type (post/game/topic/user)/limit/offset; runs `search` |
| 10 | Get post & comments | `xiaoheihe_post` → `post()` | Accepts post id or URL; runs `post get --offset --limit`, prints decoded post text and comment floors |
| 11 | Comment / reply on a post | `xiaoheihe_comment` → `comment()` | Comment or reply (by explicit reply-id + root-id, or unique full comment text), optional local images; dry-run plan + `[y/N]` confirmation; Telegram notification on accepted write |
| 12 | Publish / edit / delete post | `xiaoheihe_post_write` → `write_post()` / `delete_post()` | Article or image_text, optional content file/images/communities/hashtags/tag; draft unless confirmed publish; delete supports drafts; dry-run plan + `[y/N]` confirmation |
| 13 | Log out (delete session) | `xiaoheihe_logout` → `logout()` | Asks `[y/N]`, then deletes the local session via `xiaoheihe-cli logout` (no server-side revoke) |

Items 3–12 call `xiaoheihe_ensure_login` and start the login flow when no
local session is present. Error envelopes map `auth`, `captcha`, `rate_limit`
and `network` to actionable hints (`XiaoheiheError`). Writes are never retried
automatically; when the platform accepts a write but read-back verification
fails (`accepted=true, verified=false`), the CLI warns and tells you to check
before resubmitting. `xiaoheihe.proxy` uses the same proxy rules as
`ytmusic.proxy` (`--no-proxy` / `--proxy-port N` also apply) and is exported to
the subprocess as `HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY`.

## LinkedIn mode

Handler: `_dispatch_linkedin(idx)` (src/cli.py). Menu items in
`CLI.LINKEDIN_MENU`. The client is `LinkedInClient` (src/linkedin.py): a
token-only member API client (no OAuth redirect flow). The access token is
generated in the LinkedIn Developer Portal → OAuth 2.0 tools with scopes
`openid profile email w_member_social` and stored in the managed
`linkedin_token` block of `config/config.yaml` (gitignored). Startup makes no
network call.

| # | Action | Implementation | Side effects / notes |
|---|--------|----------------|----------------------|
| 1 | Set access token | `linkedin_set_token` → `set_token()` | Prompts for the pasted token, validates it with `/v2/userinfo`, stores `linkedin_token.auth` |
| 2 | Status | `linkedin_status` → `status()` / `profile()` | Local token metadata + online profile check |
| 3 | Profile | `linkedin_profile` → `profile()` | Prints OIDC userinfo (`sub`, `name`, `email`, `picture`, …) |
| 4 | Post text | `linkedin_post` → `post_text()` | Shows preview, requires `[y/N]`, then publishes via `/rest/posts` as `urn:li:person:{sub}` (≤ 3000 chars); Telegram notification on success |
| 5 | Log out | `linkedin_logout` → `logout()` | Asks `[y/N]`, then clears the local `linkedin_token` block |

Reading the feed or searching jobs is not supported — LinkedIn has no public
API for that. `linkedin.proxy` uses the same proxy rules as `ytmusic.proxy`
(`--no-proxy` / `--proxy-port N` also apply).

## Job Monitor mode

Handler: `_dispatch_jobs(idx)` (src/cli.py). Menu items in `CLI.JOBS_MENU`.
The client is `JobMonitor` (src/jobs.py): read-only scanning of safe public
sources — Telegram public channels (`t.me/s/<channel>`), RemoteOK API and
Greenhouse public boards; no logins, no auto-apply. Settings live in the
`jobs:` section of `config/config.yaml` with profile-based defaults in code
(keywords, channels, boards, limits, timeout, proxy). State is stored under
`private/jobs/` (gitignored).

| # | Action | Implementation | Side effects / notes |
|---|--------|----------------|----------------------|
| 1 | Scan all sources | `jobs_scan` → `JobMonitor.scan()` | Fetches enabled sources, filters by keywords, dedupes against `private/jobs/seen.json`, writes `private/jobs/latest.md` + `latest.json` |
| 2 | Show last digest | `jobs_show_digest` → prints `latest.md` | Read-only |
| 3 | Show settings | `jobs_settings` → `settings()` | Read-only: effective keywords, sources, limits, paths |

Per-source failures are reported without aborting other sources. `jobs.proxy`
uses the same proxy rules as `ytmusic.proxy` (`--no-proxy` / `--proxy-port N`
also apply).

## Direct file outputs

All paths are relative to the repository root (see `src/paths.py`).

| Command | Output |
|---------|--------|
| YT 4 | `logs/tracks.txt` |
| YT 5 | `data/playlists_map_updated.yaml` |
| YT 7 | `<ytmusic_download_dir>/<Playlist>/*.mp3`, `<ytmusic_download_dir>/<Playlist>/*.lrc`, `<ytmusic_download_dir>/<Playlist>/track_map_<Playlist>.yaml`, `logs/download_log_*.log`, `logs/music_api_*.log` |
| YT 8 | `<ytmusic_download_dir>/<artist> - <title>.mp3` (+ `.lrc`) |
| YT 9 | `.lrc` sidecars next to existing files under `<ytmusic_download_dir>` |
| Ya 1 | `logs/tracks.json` (or `--output`) |
| Ya 2/3 | `downloads/<Playlist>/*.mp3` |
| Ya 4 | `data/temp_playlist_map.yaml` |
| Buildin 1 | `config/config.yaml` (`buildin.auth` block) |
| Buildin 6 | Buildin page/database; `config/buildin_music.json` (ID cache) |
| Buildin 7 | `data/playlists_map.yaml`, `data/yamusic.yaml` (+ `.bak` copies) |
| Google Drive 1 | `config/config.yaml` (`google_drive_token` block) |
| YouTube Channel 1 | `config/config.yaml` (`youtube_token` block) |
| Bilibili Channel 1 | `config/biliup_cookies.json` (biliup session cookies, mode 0600, gitignored) |
| Xiaoheihe 1 | `config/xiaoheihe/session.json` (xiaoheihe-cli session cookies, mode 0700 dir / 0600 file, gitignored) |
| LinkedIn 1 | `config/config.yaml` (`linkedin_token` block) |
| Job Monitor 1 | `private/jobs/seen.json`, `private/jobs/latest.md`, `private/jobs/latest.json` (gitignored) |
| Google Drive 5 | Files/folders in the configured Google Drive folder (remote) |
| every run | `logs/music_api_<timestamp>.log` |

## Makefile targets

| Target | Effect |
|--------|--------|
| `make run` | `uv run main.py` |
| `make sync` | `uv sync` — creates/updates `.venv` from `uv.lock` |
| `make clean` | Removes `__pycache__` directories (skips `venv/`, `.venv/`) |
