import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from . import color, paths
from .yamusic import YaMusicHandle
from .ytmusic import YTMusicClient
from .buildin import BuildinClient, BuildinError
from .buildin_maps import MapSyncError, export_maps, import_maps, write_imported_maps
from .googledrive import FOLDER_MIME, GoogleDriveClient, GoogleDriveError
from .youtube import YouTubeChannelClient, YouTubeChannelError
from .biliup import BiliupClient, BiliupError
from .telegram import TelegramClient, TelegramError
from .telegram_user import TelegramUserClient
from .telegram_commands import create_handler


class CLI:
    # Menu items — labels only, order = selection index
    YT_MENU = [
        "List playlists",
        "Playlist artists",
        "Tracks out of playlist",
        "Print tracks to file",
        "Update playlist map",
        "Distribute tracks",
        "Download all playlists",
        "Download track (demo)",
        "Download lyrics for existing tracks",
    ]
    YA_MENU = [
        "Transfer to YouTube Music",
        "Download playlists",
        "Download liked tracks",
        "Get playlist map",
        "Remove broken liked tracks (destructive)",
        "Sync playlists from YAML (destructive)",
    ]
    BUILDIN_MENU = [
        "Log in",
        "Status",
        "List MCP tools",
        "Call MCP tool",
        "Log out",
        "Export maps",
        "Import maps",
    ]
    TELEGRAM_MENU = [
        "Status",
        "Send test message",
        "Broadcast message",
        "Allow users (whitelist)",
        "Start command listener",
        "User: status (account session)",
        "User: log in (code or QR)",
        "User: Saved Messages",
        "User: log out",
    ]
    GOOGLE_DRIVE_MENU = [
        "Log in",
        "Status",
        "List files",
        "Upload a file",
        "Upload downloads folder",
        "Log out",
    ]
    YOUTUBE_CHANNEL_MENU = [
        "Log in",
        "Status",
        "Upload video",
        "Update video",
        "Set thumbnail",
        "Create playlist",
        "List playlists",
        "Add video to playlist",
        "List channel videos",
        "Log out",
    ]
    BILIBILI_MENU = [
        "Log in (browser link)",
        "Status",
        "Upload video",
        "Update video",
        "List channel videos",
        "Recent video stats",
        "Video details / stats",
        "Comments & reply",
        "Renew login (biliup)",
        "Log out (delete cookies)",
    ]
    def __init__(self, yamusic: YaMusicHandle, ytmusic: YTMusicClient,
                 buildin: BuildinClient, args,
                 telegram: Optional[TelegramClient] = None,
                 telegram_user: Optional[TelegramUserClient] = None,
                 google_drive: Optional[GoogleDriveClient] = None,
                 youtube_channel: Optional[YouTubeChannelClient] = None,
                 bilibili_channel: Optional[BiliupClient] = None) -> None:
        self.yamusic = yamusic
        self.ytmusic = ytmusic
        self.buildin = buildin
        self.args = args
        self.telegram = telegram
        self.telegram_user = telegram_user
        self.google_drive = google_drive
        self.youtube_channel = youtube_channel
        self.bilibili_channel = bilibili_channel
        self.running = True
        self.mode: Optional[str] = None  # 'ytmusic', 'yamusic', 'buildin', 'telegram', 'gdrive', 'youtube_channel' or 'bilibili_channel'

    @staticmethod
    def _select(title: str, items: list[str],
               back_label: str = "Back") -> int:
        """Interactive curses menu. Returns 0-based index, or -1 for back/quit."""
        import curses  # lazy: curses is only needed when the menu actually runs

        footer = [f"{back_label}  ·  q / esc to {back_label.lower()}",
                  "↑/↓ move  ·  enter select  ·  1-N quick pick"]

        def _run(stdscr) -> int:
            curses.curs_set(0)
            stdscr.keypad(True)
            curses.mousemask(curses.ALL_MOUSE_EVENTS | curses.REPORT_MOUSE_POSITION)
            curses.use_default_colors()
            #  1=title  2=separator  3=selected-item  4=footer
            curses.init_pair(1, curses.COLOR_CYAN,   -1)
            curses.init_pair(2, curses.COLOR_WHITE,  -1)
            curses.init_pair(3, curses.COLOR_GREEN,  -1)
            curses.init_pair(4, curses.COLOR_YELLOW, -1)

            selected = [0]
            n = len(items)

            def frame() -> None:
                stdscr.erase()
                max_y, max_x = stdscr.getmaxyx()
                stdscr.addnstr(0, 2, title, max_x - 4,
                               curses.A_BOLD | curses.color_pair(1))
                stdscr.addnstr(1, 2, "─" * (max_x - 4), max_x - 4,
                               curses.color_pair(2))
                for i, label in enumerate(items):
                    y = 2 + i
                    if y >= max_y:
                        break
                    if i == selected[0]:
                        stdscr.addnstr(y, 2, "▸ " + label, max_x - 4,
                                       curses.A_REVERSE | curses.A_BOLD
                                       | curses.color_pair(3))
                    else:
                        stdscr.addnstr(y, 2, "  " + label, max_x - 4)
                fy = 2 + n + 1
                for line in footer:
                    if fy >= max_y:
                        break
                    stdscr.addnstr(fy, 2, line, max_x - 4, curses.color_pair(4))
                    fy += 1
                stdscr.refresh()

            frame()

            while True:
                key = stdscr.getch()
                # Mouse events are multi-byte: consume the rest of the packet so
                # its bytes (which begin with an ESC) are not mistaken for "esc".
                if key == curses.KEY_MOUSE:
                    mx, my, _, _, _ = curses.getmouse()
                    if 2 + selected[0] == my:  # row of the highlighted item
                        selected[0] = my - 2
                    elif 2 <= my < 2 + n:  # click another item
                        selected[0] = my - 2
                    frame()
                    continue
                if key in (ord('q'), ord('Q')) or key == 27:
                    selected[0] = -1
                    break
                elif key in (curses.KEY_UP, ord('k')):
                    selected[0] = (selected[0] - 1) % n
                    frame()
                elif key in (curses.KEY_DOWN, ord('j')):
                    selected[0] = (selected[0] + 1) % n
                    frame()
                elif key in (curses.KEY_ENTER, 10, 13):
                    break
                elif 49 <= key <= 57:  # '1'..'9'
                    idx = key - 49
                    if idx < n:
                        selected[0] = idx
                        break
                elif key == ord('0'):  # '0' quick-picks the 10th item
                    if 9 < n:
                        selected[0] = 9
                        break
            return selected[0]

        return curses.wrapper(_run)
    
    def list_playlists(self) -> None:
        """List all playlists"""
        try:
            playlists = self.ytmusic.get_playlists()
            for p in playlists:
                print(f"  {color.cyan(p['title'])}: {p['playlistId']}")
        except Exception as e:
            print(color.red(f"Error listing playlists: {e}"))
    
    def get_playlist_artists(self) -> None:
        """Get artists from a specific playlist"""
        if len(playlists := self.ytmusic.get_playlists()) < 2:
            print(color.red("Need at least 2 playlists to pick from."))
            return
        try:
            playlist = self.ytmusic.get_playlist(playlists[1]["playlistId"])
            artists = self.ytmusic.get_playlist_artists(playlist)
            print(color.cyan_bold(playlist["title"]))
            for artist in artists:
                print(f"  {artist}")
        except Exception as e:
            print(color.red(f"Error getting playlist artists: {e}"))

    def move_tracks(self, out_path: str) -> None:
        data = {
            'liked_tracks': [],
            'not_found': [],
            'errors': [],
        }
        
        print(color.cyan('Exporting liked tracks from Yandex Music...'))
        tracks = self.yamusic.export_liked_tracks()
        tracks.reverse()

        for track in tracks:
            data['liked_tracks'].append({
                'artist': track.artist,
                'name': track.name
            })

        print(color.cyan('Importing liked tracks to YouTube Music...'))
        not_found, errors = self.ytmusic.import_liked_tracks(tracks)

        for track in not_found:
            data['not_found'].append({
                'artist': track.artist,
                'name': track.name
            })
            print(color.yellow(f'  Not found: {track.artist} - {track.name}'))

        for track in errors:
            data['errors'].append({
                'artist': track.artist,
                'name': track.name
            })
            print(color.red(f'  Error: {track.artist} - {track.name}'))

        print(color.bold(f'\nSummary: {len(tracks)} total tracks'))
        print(color.green(f'  Successfully imported: {len(tracks) - len(not_found) - len(errors)}'))
        print(color.yellow(f'  Not found: {len(not_found)}'))
        print(color.red(f'  Errors: {len(errors)}'))

        self._notify_telegram(
            f"🎵 Yandex → YouTube transfer: {len(tracks) - len(not_found) - len(errors)} "
            f"imported / {len(not_found)} not found / {len(errors)} errors (of {len(tracks)})"
        )

        str_data = json.dumps(data, indent=2, ensure_ascii=False)
        with open(out_path, 'w', encoding='utf-8') as f:
            f.write(str_data)
    
    def transfer_tracks(self) -> None:
        """Transfer tracks from Yandex Music to YouTube Music"""
        confirm = input("\nThis will transfer liked tracks from Yandex Music to YouTube Music. Continue? (y/n): ")
        if confirm.lower() in ['y', 'yes']:
            self.move_tracks(self.args.output)
        else:
            print("Transfer cancelled.")
    
    def buildin_ensure_login(self) -> bool:
        """Log in on demand before running a command that needs Buildin auth."""
        if self.buildin.is_authorized():
            return True
        print(color.yellow("Buildin authorization is required for this command."))
        return self.buildin_login()
    
    def buildin_login(self) -> bool:
        try:
            data = self.buildin.login()
        except BuildinError as e:
            print(color.red(f"Buildin login failed: {e}"))
            return False
        except Exception as e:
            print(color.red(f"Buildin login failed: {type(e).__name__}: {e}"))
            return False

        expires_at = data.get("expires_at")
        if expires_at:
            expires = datetime.fromtimestamp(float(expires_at)).strftime("%Y-%m-%d %H:%M:%S")
            print(color.green(f"Logged in to Buildin MCP. Token expires at {expires} (auto-refreshed)."))
        else:
            print(color.green("Logged in to Buildin MCP."))
        return True
    
    def buildin_status(self) -> None:
        status = self.buildin.status()
        print(f"  MCP endpoint: {color.cyan(status['mcp_url'])}")
        print(f"  Config file:  {status['config_file']}")
        print(f"  Credentials:  {color.cyan('buildin.auth')} (written by the app)")
        if not status["authorized"]:
            print(f"  Status:       {color.red('not authorized')} (run Log in first)")
            return
        if os.environ.get("BUILDIN_ACCESS_TOKEN"):
            print(f"  Status:       {color.green('authorized')} via BUILDIN_ACCESS_TOKEN")
            return
        expires_at = status.get("expires_at")
        if expires_at:
            expires = datetime.fromtimestamp(float(expires_at)).strftime("%Y-%m-%d %H:%M:%S")
            print(f"  Status:       {color.green('authorized')} (token expires at {expires})")
        else:
            print(f"  Status:       {color.green('authorized')}")
    
    def buildin_tools(self) -> None:
        if not self.buildin_ensure_login():
            return
        try:
            tools = self.buildin.list_tools()
        except BuildinError as e:
            print(color.red(f"Could not list Buildin tools: {e}"))
            return

        if not tools:
            print(color.yellow("The Buildin MCP server exposes no tools."))
            return

        print(color.bold(f"\n{len(tools)} Buildin MCP tools:"))
        for tool in tools:
            name = color.cyan(tool.get("name", "?"))
            description = " ".join((tool.get("description") or "").split())
            if description:
                print(f"  {name}  {description[:140]}")
            else:
                print(f"  {name}")
    
    def buildin_call_tool(self) -> None:
        if not self.buildin_ensure_login():
            return
        
        name = input("Tool name: ").strip()
        if not name:
            print("No tool name given.")
            return
        
        raw_arguments = input("Arguments as JSON (empty for {}): ").strip()
        try:
            arguments = json.loads(raw_arguments) if raw_arguments else {}
        except json.JSONDecodeError as e:
            print(f"Invalid JSON arguments: {e}")
            return
        if not isinstance(arguments, dict):
            print("Arguments must be a JSON object.")
            return
        
        try:
            result = self.buildin.call_tool(name, arguments)
        except BuildinError as e:
            print(color.red(f"Buildin tool call failed: {e}"))
            return

        self.print_tool_result(result)
    
    def print_tool_result(self, result: dict) -> None:
        content = result.get("content") if isinstance(result, dict) else None
        if isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    print(item.get("text", ""))
                else:
                    print(json.dumps(item, indent=2, ensure_ascii=False))
        else:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        
        if isinstance(result, dict) and result.get("isError"):
            print("(the tool reported an error)")
    
    def buildin_logout(self) -> None:
        self.buildin.logout()
        print(color.green("Buildin tokens removed."))
    
    def buildin_export_maps(self) -> None:
        if not self.buildin_ensure_login():
            return
        print(color.cyan("Exporting local playlist maps to Buildin..."))
        try:
            result = export_maps(self.buildin)
        except MapSyncError as e:
            print(color.red(f"Buildin export failed: {e}"))
            return

        print(f"  Page:     {color.cyan(result['page_id'])}")
        print(f"  Database: {color.cyan(result['database_id'])}")
        print(
            f"  Records:  {color.green(str(result['created']))} created, "
            f"{color.yellow(str(result['updated']))} updated, "
            f"{result['unchanged']} unchanged (total {result['total']})"
        )
        if result["orphaned"]:
            print(color.yellow("\nOrphaned in Buildin (delete manually in the UI):"))
            for platform, title in result["orphaned"]:
                print(f"  {color.yellow(platform)}: {title}")
    
    def buildin_import_maps(self) -> None:
        if not self.buildin_ensure_login():
            return
        print(color.cyan("Reading playlist maps from Buildin..."))
        try:
            result = import_maps(self.buildin)
        except MapSyncError as e:
            print(color.red(f"Buildin import failed: {e}"))
            return

        print(
            f"  Records: {result['records']}  |  "
            f"YouTube: {color.cyan(str(len(result['youtube'])))}  |  "
            f"Yandex: {color.cyan(str(len(result['yandex'])))}"
        )
        for platform, key in (("YouTube", "youtube_diff"), ("Yandex", "yandex_diff")):
            diff = result[key]
            print(
                f"  {platform} changes: "
                f"+{color.green(str(len(diff['added'])))} "
                f"-{color.red(str(len(diff['removed'])))} "
                f"~{color.yellow(str(len(diff['changed'])))}"
            )
            for label in ("added", "removed", "changed"):
                colors = {"added": color.green, "removed": color.red, "changed": color.yellow}
                c = colors[label]
                values = diff[label]
                for value in values[:10]:
                    print(f"    {c(label)}: {value}")
                if len(values) > 10:
                    print(f"    ... {len(values) - 10} more {label}")

        if not result["youtube"]:
            print(color.yellow("No YouTube records — data/playlists_map.yaml will be kept."))
        if not result["yandex"]:
            print(color.yellow("No Yandex records — data/yamusic.yaml will be kept."))
        if not result["youtube"] and not result["yandex"]:
            return

        confirm = input(color.bold("\nOverwrite local YAML maps with the Buildin data? (y/n): "))
        if confirm.strip().lower() not in ("y", "yes"):
            print(color.yellow("Import cancelled."))
            return

        written = write_imported_maps(result)
        print(color.green("Written:"))
        for path in written:
            print(f"  {path}  (backup: {path}.bak)")

    # ------------------------------------------------------------------ Telegram
    def _notify_telegram(self, text: str) -> None:
        """Best-effort broadcast to Telegram after a CLI operation. Silent if
        Telegram is unconfigured or the send fails — never interrupts the CLI."""
        if self.telegram is None or not self.telegram.token:
            return
        try:
            self.telegram.broadcast(text)
        except Exception as e:
            print(color.yellow(f"(Telegram notification failed: {e})"))

    def _download(self, fn, message: str, *args):
        """Run a download callable, then broadcast a Telegram completion message."""
        fn(*args)
        self._notify_telegram(message)

    def _need_telegram(self) -> Optional[TelegramClient]:
        """Return the Telegram client, or None with a message if unconfigured."""
        if self.telegram is None:
            print(color.red("Telegram is not configured (no telegram.token in config/config.yaml)."))
            return None
        return self.telegram

    def telegram_status(self) -> None:
        tg = self._need_telegram()
        if tg is None:
            return
        try:
            info = tg.status()
        except TelegramError as e:
            print(color.red(f"Telegram status failed: {e}"))
            return
        if not info["configured"]:
            print(color.red("Not configured (missing token)."))
            return
        print(f"  Bot:        {color.cyan('@' + (info.get('bot_username') or 'unknown'))}")
        if info.get("transport") == "mtproto":
            print(f"  Transport:  {color.cyan('MTProto')} via {info['endpoint']}")
        else:
            print(f"  API base:   {info['api_base']}")
            if info["proxy"]:
                print(f"  Proxy:      {color.green('on')} ({info.get('proxy_url') or 'configured'})")
            else:
                print(f"  Proxy:      {color.red('off')} (direct)")
        print(f"  Chats:      {info['chats'] or color.yellow('(none — run Start listener to auto-capture)')}")
        allowed = info["allow"] if info["allow"] else "anyone (open)"
        print(f"  Allowed:    {allowed}")
        if info.get("error"):
            print(color.yellow(f"  Note: {info['error']}"))
            if info.get("transport") == "mtproto":
                print(color.yellow("  → MTProto connect failed. Check telegram.api_id / api_hash (my.telegram.org)"))
                print(color.yellow("    and telegram.mtproto (host/port/secret, proxy running)."))
            else:
                print(color.yellow("  → Can't reach api.telegram.org. Check the system proxy, or set"))
                print(color.yellow("    telegram.proxy_url / transport: mtproto if this network blocks Telegram."))

    def telegram_test(self) -> None:
        tg = self._need_telegram()
        if tg is None:
            return
        if not tg.chats:
            print(color.yellow("No chats known. Run 'Start command listener' first (auto-capture), or add chats to config/telegram.json."))
            return
        try:
            sent = tg.broadcast("🎵 Music bot: test message")
        except TelegramError as e:
            print(color.red(f"Send failed: {e}"))
            return
        print(color.green(f"Test message sent to {sent} chat(s)."))

    def telegram_broadcast(self) -> None:
        tg = self._need_telegram()
        if tg is None:
            return
        if not tg.chats:
            print(color.yellow("No chats known — nothing to broadcast to."))
            return
        text = input("Message to broadcast: ").strip()
        if not text:
            print("No message given.")
            return
        try:
            sent = tg.broadcast(text)
        except TelegramError as e:
            print(color.red(f"Broadcast failed: {e}"))
            return
        print(color.green(f"Sent to {sent} chat(s)."))

    def telegram_allow(self) -> None:
        tg = self._need_telegram()
        if tg is None:
            return
        current = ", ".join(map(str, tg.allow)) if tg.allow else "(open — anyone)"
        print(f"  Currently allowed: {current}")
        raw = input("Allowed user ids, comma-separated (empty = open): ").strip()
        try:
            ids = [int(x) for x in raw.replace(" ", "").split(",") if x] if raw else []
        except ValueError:
            print(color.red("Invalid ids — use numbers only, comma-separated."))
            return
        tg.set_allow(ids)
        print(color.green("Allow-list saved."))

    def telegram_listen(self) -> None:
        tg = self._need_telegram()
        if tg is None:
            return
        print(color.cyan("Starting Telegram command listener (Ctrl+C to stop)…"))
        print(color.yellow("Commands run here block until each finishes; long downloads take a while."))
        handler = create_handler(self.yamusic, self.ytmusic, self.buildin, tg)
        try:
            tg.run_commands(handler)
        except TelegramError as e:
            print(color.red(f"Listener stopped: {e}"))
        except KeyboardInterrupt:
            print(color.cyan("\nListener stopped."))

    # ------------------------------------------------- Telegram user account
    def _need_telegram_user(self) -> Optional[TelegramUserClient]:
        """Return the user-account client, or None with a message if unusable."""
        if self.telegram_user is None:
            print(color.red("Telegram user session is not configured (no telegram.api_id/api_hash)."))
            return None
        if not self.telegram_user.configured:
            print(color.red("Telegram user session needs telegram.api_id and telegram.api_hash (my.telegram.org)."))
            return None
        return self.telegram_user

    def telegram_user_status(self) -> None:
        tu = self._need_telegram_user()
        if tu is None:
            return
        try:
            info = tu.status()
        except TelegramError as e:
            print(color.red(f"User session status failed: {e}"))
            return
        print(f"  Session:    {info['session']}")
        phone = info["phone"] or color.yellow("(not set — you will be asked at login)")
        print(f"  Phone:      {phone}")
        if info["authorized"]:
            who = info.get("name") or "unknown"
            if info.get("username"):
                who += f" (@{info['username']})"
            print(f"  Account:    {color.cyan(who)}  id {info.get('id')}")
        else:
            print(f"  Account:    {color.yellow('not logged in — run User: log in')}")
        if info.get("error"):
            print(color.yellow(f"  Note: {info['error']}"))

    def telegram_user_login(self) -> None:
        tu = self._need_telegram_user()
        if tu is None:
            return
        print("  Login method:")
        print("    1) QR code — scan with your phone (recommended, no code)")
        print("    2) login code sent by Telegram (app/SMS)")
        print("    3) SMS code (forced)")
        choice = input("Choose [1/2/3] (default 1): ").strip() or "1"
        try:
            if choice == "2":
                me = tu.login()
            elif choice == "3":
                me = tu.login(force_sms=True)
            else:
                me = tu.login_qr()
        except TelegramError as e:
            print(color.red(f"Login failed: {e}"))
            return
        except KeyboardInterrupt:
            print(color.cyan("\nLogin cancelled."))
            return
        who = me.get("name") or "unknown"
        if me.get("username"):
            who += f" (@{me['username']})"
        print(color.green(f"Logged in as {who} (id {me.get('id')})."))

    def telegram_saved(self) -> None:
        """Print the newest messages from the account's Saved Messages."""
        tu = self._need_telegram_user()
        if tu is None:
            return
        raw = input("How many messages (default 20): ").strip()
        limit = int(raw) if raw.isdigit() and int(raw) > 0 else 20
        try:
            messages = tu.get_saved_messages(limit=limit)
        except TelegramError as e:
            print(color.red(f"Could not read Saved Messages: {e}"))
            return
        if not messages:
            print(color.yellow("Saved Messages is empty."))
            return
        print(color.cyan(f"  Saved Messages — {len(messages)} message(s), newest first:"))
        for m in messages:
            text = " ".join((m["text"] or "").split())
            if len(text) > 200:
                text = text[:197] + "…"
            media = f" [{m['media']}]" if m["media"] else ""
            print(f"  #{m['id']}  {m['date']}{media}")
            print(f"    {text or '(no text)'}")

    def telegram_user_logout(self) -> None:
        tu = self._need_telegram_user()
        if tu is None:
            return
        if input("Log out the Telegram user session? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return
        tu.logout()
        print(color.green("User session logged out and session file removed."))

    # ------------------------------------------------------------------ Google Drive
    @staticmethod
    def _fmt_size(size: Any) -> str:
        """Format a byte count from the Drive API for display."""
        try:
            value = float(size)
        except (TypeError, ValueError):
            return "—"
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if value < 1024 or unit == "TB":
                return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
            value /= 1024
        return f"{value:.1f} TB"

    def _need_google_drive(self) -> Optional[GoogleDriveClient]:
        """Return the Google Drive client, or None with a message if missing."""
        if self.google_drive is None:
            print(color.red("Google Drive is not available (not initialized)."))
            return None
        return self.google_drive

    def google_drive_ensure_login(self) -> bool:
        """Log in on demand before running a command that needs Drive auth."""
        gd = self._need_google_drive()
        if gd is None:
            return False
        if not gd.configured:
            print(color.red(
                "Google Drive is not configured — add `google_drive.client_id` and "
                "`google_drive.client_secret` to config/config.yaml"
            ))
            return False
        if gd.is_authorized():
            return True
        print(color.yellow("Google Drive authorization is required for this command."))
        return self.google_drive_login()

    def google_drive_login(self) -> bool:
        gd = self._need_google_drive()
        if gd is None:
            return False
        try:
            data = gd.login()
        except GoogleDriveError as e:
            print(color.red(f"Google Drive login failed: {e}"))
            return False
        except Exception as e:
            print(color.red(f"Google Drive login failed: {type(e).__name__}: {e}"))
            return False

        account = data.get("account") or "your Google account"
        print(color.green(f"Logged in to Google Drive as {account}."))
        if not data.get("refresh_token"):
            print(color.yellow(
                "Google did not issue a refresh token; you may need to log in again "
                "when the access token expires."
            ))
        return True

    def google_drive_status(self) -> None:
        gd = self._need_google_drive()
        if gd is None:
            return
        info = gd.status()
        print(color.cyan_bold("Google Drive"))
        print(f"  OAuth client configured: {color.green('yes') if info['configured'] else color.red('no')}")
        print(f"  Authorized: {color.green('yes') if info['authorized'] else color.yellow('no')}")
        if info.get("account"):
            print(f"  Account: {info['account']}")
        if info.get("expiry"):
            print(f"  Access token expires: {info['expiry']}")
        print(f"  Default folder: {info['folder']}")
        print(f"  Config file: {info['config_file']}")
        if not info["authorized"]:
            return
        try:
            about = gd.about()
        except Exception as e:
            print(color.yellow(f"  (could not query Drive: {e})"))
            return
        user = about.get("user") or {}
        quota = about.get("storageQuota") or {}
        used, limit = quota.get("usage"), quota.get("limit")
        if user:
            print(f"  Drive user: {user.get('emailAddress') or user.get('displayName') or '?'}")
        if used is not None and limit:
            pct = (float(used) / float(limit)) * 100 if float(limit) else 0.0
            print(f"  Storage: {self._fmt_size(used)} of {self._fmt_size(limit)} ({pct:.0f}%)")

    def google_drive_list(self) -> None:
        gd = self._need_google_drive()
        if gd is None or not self.google_drive_ensure_login():
            return
        folder = input(
            color.bold(f"Drive folder name [{gd.folder or 'root'}]: ")
        ).strip()
        if not folder:
            folder = gd.folder
        try:
            result = gd.list_files(folder_name=folder, page_size=50)
        except GoogleDriveError as e:
            print(color.red(f"Listing failed: {e}"))
            return
        except Exception as e:
            print(color.red(f"Listing failed: {type(e).__name__}: {e}"))
            return

        files = result.get("files") or []
        if not result.get("folder_found", True):
            print(color.red(f"Drive folder not found: '{folder}'"))
            return
        if not files:
            print(color.yellow(f"No files in '{folder or 'My Drive root'}'."))
            return
        print(color.cyan(f"  Files in '{folder or 'My Drive root'}' — {len(files)} shown:"))
        for item in files:
            kind = "folder" if item.get("mimeType") == FOLDER_MIME else item.get("mimeType", "")
            size = "" if kind == "folder" else self._fmt_size(item.get("size"))
            print(f"  {color.bold(item.get('name', '?'))}  {size}  {kind}")
            print(f"    id: {item.get('id')}  modified: {item.get('modifiedTime', '')}")
        if result.get("nextPageToken"):
            print(color.yellow("  (more files available — narrow the folder or raise the page size)"))

    def google_drive_upload_file(self) -> None:
        gd = self._need_google_drive()
        if gd is None or not self.google_drive_ensure_login():
            return
        default = str(self.ytmusic.download_dir)
        raw = input(color.bold(f"Local file to upload [{default}]: ")).strip()
        if not raw:
            print(color.yellow("No file given."))
            return
        folder = input(color.bold(f"Drive folder [{gd.folder or 'root'}]: ")).strip()
        try:
            folder_id = gd.resolve_folder(folder or gd.folder)
            result = gd.upload_file(paths.resolve(raw), folder_id)
        except GoogleDriveError as e:
            print(color.red(f"Upload failed: {e}"))
            return
        except Exception as e:
            print(color.red(f"Upload failed: {type(e).__name__}: {e}"))
            return
        print(color.green(f"Uploaded as '{result.get('name')}' ({self._fmt_size(result.get('size'))})"))
        if result.get("webViewLink"):
            print(f"  {result['webViewLink']}")
        self._notify_telegram(f"☁️ Google Drive: uploaded {result.get('name')}")

    def google_drive_upload_directory(self) -> None:
        gd = self._need_google_drive()
        if gd is None or not self.google_drive_ensure_login():
            return
        default = str(self.ytmusic.download_dir)
        raw = input(color.bold(f"Local folder to upload [{default}]: ")).strip()
        local = paths.resolve(raw or default)
        if not local.is_dir():
            print(color.red(f"Not a directory: {local}"))
            return
        folder = input(color.bold(f"Drive folder [{gd.folder}]: ")).strip()
        folder = folder or gd.folder
        if input(f"Upload everything under {local} to Drive '{folder}'? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return
        try:
            result = gd.upload_directory(local, folder_name=folder)
        except GoogleDriveError as e:
            print(color.red(f"Upload failed: {e}"))
            return
        except Exception as e:
            print(color.red(f"Upload failed: {type(e).__name__}: {e}"))
            return

        uploaded, errors = result["uploaded"], result["errors"]
        print(color.green(f"\nUploaded {len(uploaded)} file(s) to Drive '{folder}'."))
        for item in uploaded:
            print(f"  {item.get('name')}")
        if errors:
            print(color.red(f"{len(errors)} file(s) failed:"))
            for path, message in errors:
                print(f"  {path}: {message}")
        self._notify_telegram(
            f"☁️ Google Drive: uploaded {len(uploaded)} file(s) from "
            f"{local.name} ({len(errors)} errors)"
        )

    def google_drive_logout(self) -> None:
        gd = self._need_google_drive()
        if gd is None:
            return
        if input("Log out of Google Drive and revoke the token? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return
        gd.logout()
        print(color.green("Google Drive token revoked and cleared from config."))

    # ------------------------------------------------------------------ YouTube Channel
    def _need_youtube_channel(self) -> Optional[YouTubeChannelClient]:
        """Return the YouTube channel client, or None with a message."""
        if self.youtube_channel is None:
            print(color.red(
                "YouTube Channel is not available (not initialized)."
            ))
            return None
        return self.youtube_channel

    def youtube_channel_ensure_login(self) -> bool:
        """Log in on demand before running a command that needs YouTube auth."""
        yt = self._need_youtube_channel()
        if yt is None:
            return False
        if not yt.configured:
            print(color.red(
                "YouTube is not configured — add `youtube.client_id`/"
                "`youtube.client_secret` (or reuse `google_drive.client_id`/"
                "`google_drive.client_secret`) to config/config.yaml"
            ))
            return False
        if yt.is_authorized():
            return True
        print(color.yellow(
            "YouTube channel authorization is required for this command."
        ))
        return self.youtube_channel_login()

    def youtube_channel_login(self) -> bool:
        yt = self._need_youtube_channel()
        if yt is None:
            return False
        try:
            data = yt.login()
        except YouTubeChannelError as e:
            print(color.red(f"YouTube login failed: {e}"))
            return False
        except Exception as e:
            print(color.red(
                f"YouTube login failed: {type(e).__name__}: {e}"
            ))
            return False

        account = data.get("account") or "your YouTube channel"
        channel_id = data.get("channel_id")
        suffix = f" ({channel_id})" if channel_id else ""
        print(color.green(f"Logged in to YouTube channel: {account}{suffix}"))
        if not data.get("refresh_token"):
            print(color.yellow(
                "Google did not issue a refresh token; you may need to log in "
                "again when the access token expires."
            ))
        return True

    def youtube_channel_status(self) -> None:
        yt = self._need_youtube_channel()
        if yt is None:
            return
        info = yt.status()
        print(color.cyan_bold("YouTube Channel"))
        print(f"  OAuth client configured: {color.green('yes') if info['configured'] else color.red('no')}")
        print(f"  Authorized: {color.green('yes') if info['authorized'] else color.yellow('no')}")
        if info.get("account"):
            print(f"  Channel: {info['account']}")
        if info.get("channel_id"):
            print(f"  Channel ID: {info['channel_id']}")
        if info.get("expiry"):
            print(f"  Access token expires: {info['expiry']}")
        print(f"  Default privacy: {info['default_privacy']}")
        print(f"  Config file: {info['config_file']}")
        if not info["authorized"]:
            return
        try:
            channel = yt.channel_info()
        except Exception as e:
            print(color.yellow(f"  (could not query YouTube: {e})"))
            return
        snippet = channel.get("snippet") or {}
        stats = channel.get("statistics") or {}
        print(f"  Channel title: {snippet.get('title') or '?'}")
        print(
            f"  Subscribers: {stats.get('subscriberCount', 'hidden')}  "
            f"Videos: {stats.get('videoCount', '?')}"
        )

    @staticmethod
    def _parse_tags(raw: str) -> list[str]:
        return [t.strip() for t in raw.split(",") if t.strip()]

    def youtube_channel_upload_video(self) -> None:
        yt = self._need_youtube_channel()
        if yt is None or not self.youtube_channel_ensure_login():
            return
        default_dir = str(self.ytmusic.download_dir)
        raw = input(
            color.bold(f"Local video file (path, or name inside {default_dir}): ")
        ).strip()
        if not raw:
            print(color.yellow("No file given."))
            return
        candidate = paths.resolve(raw)
        local = candidate
        if not candidate.is_file() and not Path(raw).expanduser().is_absolute():
            inside_downloads = paths.resolve(default_dir) / raw
            if inside_downloads.is_file():
                local = inside_downloads
        if not local.is_file():
            print(color.red(f"Not a file: {local}"))
            return
        title = input(color.bold(f"Title [{local.stem}]: ")).strip() or local.stem
        description = input(color.bold("Description: ")).strip()
        tags = self._parse_tags(input(color.bold("Tags (comma-separated): ")).strip())
        privacy = input(
            color.bold(f"Privacy (private/unlisted/public) [{yt.default_privacy}]: ")
        ).strip() or yt.default_privacy
        category = input(
            color.bold(f"Category ID [{yt.default_category_id}]: ")
        ).strip() or yt.default_category_id
        thumbnail = input(
            color.bold("Thumbnail path (optional, jpg/png <= 2MB): ")
        ).strip()
        playlist_id = input(
            color.bold("Add to playlist ID (optional): ")
        ).strip()
        notify = input(
            color.bold("Notify subscribers? [y/N]: ")
        ).strip().lower() in ("y", "yes")
        if input(
            f"Upload '{title}' ({privacy}) from {local.name}? [y/N] "
        ).strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return

        def _progress(done: int, total: int) -> None:
            if total:
                pct = min(100.0, done * 100.0 / total)
                print(f"\r  Uploading… {pct:5.1f}%", end="", flush=True)

        try:
            result = yt.upload_video(
                local,
                title=title,
                description=description,
                tags=tags,
                category_id=category,
                privacy=privacy,
                thumbnail=paths.resolve(thumbnail) if thumbnail else None,
                playlist_id=playlist_id or None,
                notify_subscribers=notify,
                progress=_progress,
            )
        except YouTubeChannelError as e:
            print()
            print(color.red(f"Upload failed: {e}"))
            return
        except Exception as e:
            print()
            print(color.red(f"Upload failed: {type(e).__name__}: {e}"))
            return
        print()
        print(color.green(
            f"Uploaded '{result.get('title')}' ({result.get('privacy')}): "
            f"{result.get('url')}"
        ))
        if result.get("thumbnail_set"):
            print(color.green("  Thumbnail set."))
        if result.get("thumbnail_error"):
            print(color.yellow(
                f"  Video uploaded, but thumbnail failed: {result['thumbnail_error']}"
            ))
        if result.get("playlist_added"):
            print(color.green(f"  Added to playlist {playlist_id}."))
        if result.get("playlist_error"):
            print(color.yellow(
                f"  Video uploaded, but playlist add failed: "
                f"{result['playlist_error']}"
            ))
        self._notify_telegram(
            f"📺 YouTube: uploaded '{result.get('title')}' ({result.get('privacy')}) "
            f"{result.get('url')}"
        )

    def youtube_channel_update_video(self) -> None:
        yt = self._need_youtube_channel()
        if yt is None or not self.youtube_channel_ensure_login():
            return
        video_id = input(color.bold("Video ID to update: ")).strip()
        if not video_id:
            print(color.yellow("No video ID given."))
            return
        title = input(color.bold("New title (blank = keep): ")).strip()
        description = input(color.bold("New description (blank = keep): ")).strip()
        tags_raw = input(
            color.bold("New tags (comma-separated, blank = keep): ")
        ).strip()
        privacy = input(
            color.bold("New privacy (private/unlisted/public, blank = keep): ")
        ).strip().lower()
        if not (title or description or tags_raw or privacy):
            print(color.yellow("Nothing to update."))
            return
        if input(
            f"Apply changes to video {video_id}? [y/N] "
        ).strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return
        try:
            updated = yt.update_video(
                video_id,
                title=title or None,
                description=description or None,
                tags=self._parse_tags(tags_raw) if tags_raw else None,
                privacy=privacy or None,
            )
        except YouTubeChannelError as e:
            print(color.red(f"Update failed: {e}"))
            return
        except Exception as e:
            print(color.red(f"Update failed: {type(e).__name__}: {e}"))
            return
        snippet = updated.get("snippet") or {}
        status = updated.get("status") or {}
        print(color.green(
            f"Updated '{snippet.get('title', video_id)}' "
            f"(privacy: {status.get('privacyStatus', '?')})"
        ))

    def youtube_channel_set_thumbnail(self) -> None:
        yt = self._need_youtube_channel()
        if yt is None or not self.youtube_channel_ensure_login():
            return
        video_id = input(color.bold("Video ID: ")).strip()
        raw = input(color.bold("Thumbnail image path: ")).strip()
        if not video_id or not raw:
            print(color.yellow("Video ID and image path are required."))
            return
        if input(
            f"Set thumbnail {raw} for video {video_id}? [y/N] "
        ).strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return
        try:
            yt.set_thumbnail(video_id, paths.resolve(raw))
        except YouTubeChannelError as e:
            print(color.red(f"Thumbnail failed: {e}"))
            return
        except Exception as e:
            print(color.red(f"Thumbnail failed: {type(e).__name__}: {e}"))
            return
        print(color.green(f"Thumbnail set for video {video_id}."))

    def youtube_channel_create_playlist(self) -> None:
        yt = self._need_youtube_channel()
        if yt is None or not self.youtube_channel_ensure_login():
            return
        title = input(color.bold("Playlist title: ")).strip()
        if not title:
            print(color.yellow("No title given."))
            return
        description = input(color.bold("Description: ")).strip()
        privacy = input(
            color.bold(f"Privacy (private/unlisted/public) [{yt.default_privacy}]: ")
        ).strip() or yt.default_privacy
        if input(
            f"Create playlist '{title}' ({privacy})? [y/N] "
        ).strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return
        try:
            result = yt.create_playlist(title, description=description, privacy=privacy)
        except YouTubeChannelError as e:
            print(color.red(f"Playlist creation failed: {e}"))
            return
        except Exception as e:
            print(color.red(
                f"Playlist creation failed: {type(e).__name__}: {e}"
            ))
            return
        print(color.green(
            f"Created playlist '{title}' ({result.get('id')})"
        ))

    def youtube_channel_list_playlists(self) -> None:
        yt = self._need_youtube_channel()
        if yt is None or not self.youtube_channel_ensure_login():
            return
        try:
            result = yt.list_playlists()
        except YouTubeChannelError as e:
            print(color.red(f"Listing failed: {e}"))
            return
        except Exception as e:
            print(color.red(f"Listing failed: {type(e).__name__}: {e}"))
            return
        items = result.get("items") or []
        if not items:
            print(color.yellow("No channel playlists found."))
            return
        print(color.cyan(f"  {len(items)} playlist(s):"))
        for item in items:
            snippet = item.get("snippet") or {}
            status = item.get("status") or {}
            details = item.get("contentDetails") or {}
            print(
                f"  {color.bold(snippet.get('title', '?'))}  "
                f"[{status.get('privacyStatus', '?')}]  "
                f"({details.get('itemCount', '?')} items)"
            )
            print(f"    id: {item.get('id')}")
        if result.get("nextPageToken"):
            print(color.yellow(
                "  (more playlists available — run the command again or "
                "narrow max_results)"
            ))

    def youtube_channel_add_to_playlist(self) -> None:
        yt = self._need_youtube_channel()
        if yt is None or not self.youtube_channel_ensure_login():
            return
        video_id = input(color.bold("Video ID: ")).strip()
        playlist_id = input(color.bold("Playlist ID: ")).strip()
        if not video_id or not playlist_id:
            print(color.yellow("Video ID and playlist ID are required."))
            return
        if input(
            f"Add video {video_id} to playlist {playlist_id}? [y/N] "
        ).strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return
        try:
            yt.add_to_playlist(playlist_id, video_id)
        except YouTubeChannelError as e:
            print(color.red(f"Add failed: {e}"))
            return
        except Exception as e:
            print(color.red(f"Add failed: {type(e).__name__}: {e}"))
            return
        print(color.green(f"Added video {video_id} to playlist {playlist_id}."))

    def youtube_channel_list_videos(self) -> None:
        yt = self._need_youtube_channel()
        if yt is None or not self.youtube_channel_ensure_login():
            return
        try:
            result = yt.list_channel_videos()
        except YouTubeChannelError as e:
            print(color.red(f"Listing failed: {e}"))
            return
        except Exception as e:
            print(color.red(f"Listing failed: {type(e).__name__}: {e}"))
            return
        videos = result.get("videos") or []
        if not videos:
            print(color.yellow("No videos on the channel."))
            return
        print(color.cyan(f"  {len(videos)} newest video(s):"))
        for video in videos:
            print(
                f"  {color.bold(video.get('title') or '?')}  "
                f"{video.get('published_at', '')}"
            )
            print(f"    video id: {video.get('video_id')}")
        if result.get("next_page_token"):
            print(color.yellow(
                "  (more videos available — pass page_token in code or "
                "increase max_results)"
            ))

    def youtube_channel_logout(self) -> None:
        yt = self._need_youtube_channel()
        if yt is None:
            return
        if input("Log out of YouTube channel and revoke the token? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return
        yt.logout()
        print(color.green("YouTube token revoked and cleared from config."))

    # ------------------------------------------------------------------ Bilibili Channel (biliup)
    def _need_bilibili_channel(self) -> Optional[BiliupClient]:
        """Return the biliup client, or None with a message."""
        if self.bilibili_channel is None:
            print(color.red(
                "Bilibili Channel is not available (not initialized)."
            ))
            return None
        return self.bilibili_channel

    def bilibili_channel_ensure_login(self) -> bool:
        """Log in on demand before running a command that needs Bilibili auth."""
        bili = self._need_bilibili_channel()
        if bili is None:
            return False
        if not bili.configured:
            print(color.red(
                "biliup CLI not found — install it from "
                "https://github.com/biliup/biliup/releases (or "
                "`npm i -g @biliup/cli`) or set `biliup.binary` in "
                "config/config.yaml"
            ))
            return False
        if bili.is_authorized():
            return True
        print(color.yellow(
            "Bilibili channel authorization is required for this command."
        ))
        return self.bilibili_channel_login()

    def bilibili_channel_login(self) -> bool:
        bili = self._need_bilibili_channel()
        if bili is None:
            return False
        try:
            info = bili.login(
                on_status=lambda text: print(color.cyan(text))
            )
        except BiliupError as e:
            print(color.red(f"Bilibili login failed: {e}"))
            return False
        except (OSError, ValueError) as e:
            print(color.red(
                f"Bilibili login failed: {type(e).__name__}: {e}"
            ))
            return False
        suffix = f" (uid {info['uid']})" if info.get("uid") else ""
        print(color.green(f"Logged in to Bilibili{suffix}."))
        print(f"  Cookie file: {info.get('cookie_file')}")
        return True

    def bilibili_channel_status(self) -> None:
        bili = self._need_bilibili_channel()
        if bili is None:
            return
        info = bili.status()
        print(color.cyan_bold("Bilibili Channel (biliup)"))
        print(
            "  biliup binary: "
            + (color.green(info.get("binary") or "?")
               if info.get("binary_found")
               else color.red("not found "))
        )
        print(
            "  Authorized: "
            + (color.green("yes") if info["authorized"] else color.yellow("no"))
        )
        print(f"  Cookie file: {info['cookie_file']}")
        if info.get("uid"):
            print(f"  UID: {info['uid']}")
        print(
            f"  Defaults: tid={info['default_tid']}  "
            f"copyright={info['default_copyright']}  submit={info['submit']}"
        )
        print(f"  Reply delay: {info['reply_delay_seconds']:g}s")
        if info.get("proxy"):
            print(f"  Proxy: {info['proxy']}")
        if not info["authorized"]:
            return
        try:
            user = bili.user_info()
        except BiliupError as e:
            print(color.yellow(f"  (could not query Bilibili profile: {e})"))
            user = {}
        if user:
            print(f"  Account: {user.get('uname') or '?'}  (mid {user.get('mid', '?')})")
        try:
            stats = bili.user_stats()
        except BiliupError as e:
            print(color.yellow(f"  (could not query Bilibili stats: {e})"))
            return
        if stats:
            print(
                f"  Followers: {stats.get('follower', '?')}  "
                f"Following: {stats.get('following', '?')}"
            )

    @staticmethod
    def _load_video_metadata(local: Path) -> dict:
        """Load optional sidecar metadata next to a video file."""
        import yaml

        candidates = (
            local.with_suffix(local.suffix + ".yaml"),
            local.with_suffix(local.suffix + ".yml"),
            local.with_suffix(local.suffix + ".json"),
            local.with_suffix(".yaml"),
            local.with_suffix(".yml"),
            local.with_suffix(".json"),
        )
        for candidate in candidates:
            if not candidate.is_file():
                continue
            try:
                data = yaml.safe_load(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError, yaml.YAMLError) as e:
                print(color.yellow(f"(ignoring unreadable metadata {candidate}: {e})"))
                continue
            if isinstance(data, dict):
                return data
        return {}

    @staticmethod
    def _metadata_tags(value) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, (list, tuple)):
            return ", ".join(str(v).strip() for v in value if str(v).strip())
        return str(value)

    def bilibili_channel_upload_video(self) -> None:
        bili = self._need_bilibili_channel()
        if bili is None or not self.bilibili_channel_ensure_login():
            return
        default_dir = str(self.ytmusic.download_dir)
        raw = input(
            color.bold(f"Local video file (path, or name inside {default_dir}): ")
        ).strip()
        if not raw:
            print(color.yellow("No file given."))
            return
        candidate = paths.resolve(raw)
        local = candidate
        if not candidate.is_file() and not Path(raw).expanduser().is_absolute():
            inside_downloads = paths.resolve(default_dir) / raw
            if inside_downloads.is_file():
                local = inside_downloads
        if not local.is_file():
            print(color.red(f"Not a file: {local}"))
            return

        meta = self._load_video_metadata(local)
        if meta:
            print(color.cyan(
                f"  Loaded metadata sidecar for {local.name}; press Enter to accept defaults."
            ))
        default_title = str(meta.get("title") or local.stem)
        title = input(color.bold(f"Title [{default_title}]: ")).strip() or default_title

        default_desc = str(meta.get("description") or meta.get("desc") or "")
        desc_prompt = "Description (max 250 chars"
        if default_desc:
            desc_prompt += f" [{default_desc}]"
        desc_prompt += "): "
        description = input(color.bold(desc_prompt)).strip() or default_desc

        default_tags = self._metadata_tags(
            meta.get("tags") if meta.get("tags") is not None else meta.get("tag")
        )
        tags_prompt = "Tags (comma-separated, required"
        if default_tags:
            tags_prompt += f" [{default_tags}]"
        tags_prompt += "): "
        tags_raw = input(color.bold(tags_prompt)).strip()
        tags = self._parse_tags(tags_raw or default_tags)
        if not tags:
            print(color.yellow("At least one tag is required."))
            return

        default_tid = meta.get("tid") or bili.default_tid
        tid_raw = input(
            color.bold(f"Partition ID (tid) [{default_tid}]: ")
        ).strip()
        try:
            tid = int(tid_raw) if tid_raw else int(default_tid)
        except (TypeError, ValueError):
            print(color.red("Partition ID must be an integer."))
            return

        try:
            default_copyright = int(meta.get("copyright") or bili.default_copyright)
        except (TypeError, ValueError):
            print(color.red("Invalid metadata sidecar: copyright must be 1 or 2."))
            return
        if default_copyright not in (1, 2):
            print(color.red("Invalid metadata sidecar: copyright must be 1 or 2."))
            return
        copyright_raw = input(
            color.bold(
                f"Copyright (1=original, 2=repost) [{default_copyright}]: "
            )
        ).strip()
        try:
            copyright = int(copyright_raw) if copyright_raw else default_copyright
        except ValueError:
            print(color.red("Copyright must be 1 or 2."))
            return
        if copyright not in (1, 2):
            print(color.red("Copyright must be 1 or 2."))
            return
        source = ""
        if copyright == 2:
            source_default = str(meta.get("source") or "")
            source_prompt = "Repost source"
            if source_default:
                source_prompt += f" [{source_default}]"
            source_prompt += ": "
            source = input(color.bold(source_prompt)).strip() or source_default
            if not source:
                print(color.yellow("Reposted videos require a source."))
                return

        try:
            default_no_reprint = int(meta.get("no_reprint") or 0)
        except (TypeError, ValueError):
            print(color.red("Invalid metadata sidecar: no_reprint must be 0 or 1."))
            return
        if default_no_reprint not in (0, 1):
            print(color.red("Invalid metadata sidecar: no_reprint must be 0 or 1."))
            return
        no_reprint_str = input(
            color.bold(f"Disallow reprint? (1/0) [{default_no_reprint}]: ")
        ).strip()
        try:
            no_reprint = int(no_reprint_str) if no_reprint_str else default_no_reprint
        except ValueError:
            print(color.red("no_reprint must be 0 or 1."))
            return
        if no_reprint not in (0, 1):
            print(color.red("no_reprint must be 0 or 1."))
            return

        default_cover = str(meta.get("cover") or meta.get("thumbnail") or "")
        cover_prompt = "Cover/thumbnail path (optional, jpg/png)"
        if default_cover:
            cover_prompt += f" [{default_cover}]"
        cover_prompt += ": "
        cover_raw = input(color.bold(cover_prompt)).strip() or default_cover
        cover = None
        if cover_raw:
            cover_candidate = Path(cover_raw).expanduser()
            if not cover_candidate.is_absolute():
                sidecar_candidate = local.parent / cover_candidate
                cover_candidate = (
                    sidecar_candidate if sidecar_candidate.is_file()
                    else paths.resolve(cover_raw)
                )
            cover = cover_candidate

        if input(
            f"Upload '{title}' from {local.name} to Bilibili? [y/N] "
        ).strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return
        try:
            result = bili.upload_video(
                local,
                title=title,
                description=description,
                tags=tags,
                tid=tid,
                cover=cover,
                copyright=copyright,
                source=source,
                no_reprint=no_reprint,
                submit=str(meta.get("submit") or "") or None,
            )
        except BiliupError as e:
            print(color.red(f"Upload failed: {e}"))
            return
        print(color.green(f"biliup upload finished: '{result.get('title')}'"))
        print(color.yellow("  Check Bilibili Channel → List channel videos for the new BV id."))
        self._notify_telegram(
            f"📺 Bilibili: uploaded '{result.get('title')}'"
        )

    def bilibili_channel_update_video(self) -> None:
        bili = self._need_bilibili_channel()
        if bili is None or not self.bilibili_channel_ensure_login():
            return
        video_id = input(color.bold("Video BV id / URL to update: ")).strip()
        if not video_id:
            print(color.yellow("No video id given."))
            return
        title = input(color.bold("New title (blank = keep): ")).strip()
        description = input(color.bold("New description (blank = keep): ")).strip()
        tags_raw = input(
            color.bold("New tags (comma-separated, blank = keep): ")
        ).strip()
        tid_raw = input(
            color.bold("New partition ID / tid (blank = keep): ")
        ).strip()
        tid = None
        if tid_raw:
            try:
                tid = int(tid_raw)
            except ValueError:
                print(color.red("Partition ID must be an integer."))
                return
        cover_raw = input(
            color.bold("New cover image path (blank = keep): ")
        ).strip()
        copyright_raw = input(
            color.bold("New copyright (1/2, blank = keep): ")
        ).strip()
        copyright = None
        if copyright_raw:
            try:
                copyright = int(copyright_raw)
            except ValueError:
                print(color.red("Copyright must be 1 or 2."))
                return
        source = input(color.bold("New source (blank = keep): ")).strip()
        no_reprint_raw = input(
            color.bold("New no_reprint (0/1, blank = keep): ")
        ).strip()
        no_reprint = None
        if no_reprint_raw:
            if no_reprint_raw not in ("0", "1"):
                print(color.red("no_reprint must be 0 or 1."))
                return
            no_reprint = int(no_reprint_raw)
        if not (title or description or tags_raw or tid is not None or cover_raw
                or copyright is not None or source or no_reprint is not None):
            print(color.yellow("Nothing to update."))
            return
        if input(
            f"Apply changes to {video_id}? [y/N] "
        ).strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return
        cover = None
        if cover_raw:
            cover = (
                cover_raw
                if cover_raw.startswith(("http://", "https://"))
                else paths.resolve(cover_raw)
            )
        try:
            result = bili.update_video(
                video_id,
                title=title or None,
                description=description or None,
                tags=self._parse_tags(tags_raw) if tags_raw else None,
                tid=tid,
                cover=cover,
                copyright=copyright,
                source=source or None,
                no_reprint=no_reprint,
            )
        except BiliupError as e:
            print(color.red(f"Update failed: {e}"))
            return
        print(color.green(
            f"Updated {result.get('video_id')} ({', '.join(result.get('changed') or [])})"
        ))

    def bilibili_channel_list_videos(self) -> None:
        bili = self._need_bilibili_channel()
        if bili is None or not self.bilibili_channel_ensure_login():
            return
        try:
            videos = bili.list_videos()
        except BiliupError as e:
            print(color.red(f"Listing failed: {e}"))
            return
        if not videos:
            print(color.yellow("No videos on the channel."))
            return
        print(color.cyan(f"  {len(videos)} video(s):"))
        for video in videos:
            print(
                f"  {color.bold(video.get('video_id') or '?')}  "
                f"{video.get('state_desc') or ''}  {video.get('title') or ''}"
            )

    def bilibili_channel_recent_stats(self) -> None:
        bili = self._need_bilibili_channel()
        if bili is None or not self.bilibili_channel_ensure_login():
            return
        raw = input(color.bold("How many recent videos? [5]: ")).strip()
        try:
            limit = int(raw) if raw else 5
        except ValueError:
            print(color.red("Count must be an integer."))
            return
        try:
            rows = bili.recent_video_stats(limit)
        except BiliupError as e:
            print(color.red(f"Stats failed: {e}"))
            return
        if not rows:
            print(color.yellow("No videos found."))
            return
        for row in rows:
            print(color.cyan_bold(
                f"{row.get('video_id')}  {row.get('title') or '?'}"
            ))
            if row.get("error"):
                print(color.yellow(f"  stats unavailable: {row['error']}"))
                continue
            stat = row.get("stat") or {}
            print(
                f"  views={stat.get('view', '?')}  likes={stat.get('like', '?')}  "
                f"coins={stat.get('coin', '?')}  favorites={stat.get('favorite', '?')}  "
                f"replies={stat.get('reply', '?')}  danmaku={stat.get('danmaku', '?')}"
            )
            if row.get("published_at"):
                print(f"  published: {row['published_at']}")

    def bilibili_channel_video_details(self) -> None:
        bili = self._need_bilibili_channel()
        if bili is None or not self.bilibili_channel_ensure_login():
            return
        video_id = input(color.bold("Video BV id / URL: ")).strip()
        if not video_id:
            print(color.yellow("No video id given."))
            return
        try:
            info = bili.video_info(video_id)
        except BiliupError as e:
            print(color.red(f"Details failed: {e}"))
            return
        stat = info.get("stat") if isinstance(info.get("stat"), dict) else {}
        owner = info.get("owner") if isinstance(info.get("owner"), dict) else {}
        print(color.cyan_bold(f"Video {info.get('bvid') or video_id}"))
        print(f"  Title: {info.get('title') or '?'}")
        print(f"  Owner: {owner.get('name') or '?'}  (mid {owner.get('mid', '?')})")
        print(f"  Duration: {info.get('duration', '?')}s")
        if info.get("desc"):
            print(f"  Description: {info['desc']}")
        print(f"  URL: https://www.bilibili.com/video/{info.get('bvid') or video_id}")
        print(
            f"  Views: {stat.get('view', '?')}  Likes: {stat.get('like', '?')}  "
            f"Coins: {stat.get('coin', '?')}  Favorites: {stat.get('favorite', '?')}  "
            f"Replies: {stat.get('reply', '?')}  Danmaku: {stat.get('danmaku', '?')}  "
            f"Shares: {stat.get('share', '?')}"
        )

    def bilibili_channel_comments_reply(self) -> None:
        bili = self._need_bilibili_channel()
        if bili is None or not self.bilibili_channel_ensure_login():
            return
        video_id = input(color.bold("Video BV id / URL: ")).strip()
        if not video_id:
            print(color.yellow("No video id given."))
            return
        sort_raw = input(color.bold("Sort (0=time, 2=hot) [0]: ")).strip()
        page_raw = input(color.bold("Page [1]: ")).strip()
        size_raw = input(color.bold("Page size [20]: ")).strip()
        try:
            sort = int(sort_raw) if sort_raw else 0
            page = int(page_raw) if page_raw else 1
            page_size = int(size_raw) if size_raw else 20
        except ValueError:
            print(color.red("Sort/page/size must be integers."))
            return
        try:
            comments = bili.comments(
                video_id, sort=sort, page=page, page_size=page_size
            )
        except BiliupError as e:
            print(color.red(f"Fetching comments failed: {e}"))
            return
        if not comments:
            print(color.yellow("No comments on this page."))
            return
        print(color.cyan(f"  {len(comments)} comment(s):"))
        for index, comment in enumerate(comments, start=1):
            preview = " ".join((comment.get("message") or "").split())
            if len(preview) > 120:
                preview = preview[:117] + "..."
            print(
                f"  {index:>2}. rpid={comment.get('rpid')}  "
                f"{color.bold(comment.get('uname') or '?')}: {preview}"
            )

        replied = 0
        while True:
            choice = input(
                color.bold("Reply to comment # (blank to finish): ")
            ).strip()
            if not choice:
                break
            try:
                idx = int(choice)
                comment = comments[idx - 1]
            except (ValueError, IndexError):
                print(color.red("Invalid comment number."))
                continue
            print(color.cyan(
                f"  {comment.get('uname')} (rpid {comment.get('rpid')}): "
                f"{comment.get('message')}"
            ))
            text = input(color.bold("Reply text (blank to cancel): ")).strip()
            if not text:
                print("Cancelled.")
                continue
            if input(
                f"Send this reply to {comment.get('uname')}? [y/N] "
            ).strip().lower() not in ("y", "yes"):
                print("Cancelled.")
                continue
            if replied > 0 and bili.reply_delay > 0:
                print(color.yellow(
                    f"Waiting {bili.reply_delay:g}s between replies…"
                ))
                time.sleep(bili.reply_delay)
            try:
                output = bili.reply(
                    video_id, int(comment["rpid"]), text, execute=True
                )
            except BiliupError as e:
                print(color.red(f"Reply failed: {e}"))
                continue
            replied += 1
            print(color.green(f"Reply sent to rpid {comment['rpid']}."))
            if output:
                print(output[:500])
            self._notify_telegram(
                f"💬 Bilibili: replied to {comment.get('uname')} on {video_id}"
            )

    def bilibili_channel_renew(self) -> None:
        bili = self._need_bilibili_channel()
        if bili is None or not self.bilibili_channel_ensure_login():
            return
        try:
            bili.renew()
        except BiliupError as e:
            print(color.red(f"Renew failed: {e}"))
            return
        print(color.green("Bilibili login cookies refreshed."))

    def bilibili_channel_logout(self) -> None:
        bili = self._need_bilibili_channel()
        if bili is None:
            return
        if input("Delete the local biliup cookie file? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return
        try:
            bili.logout()
        except BiliupError as e:
            print(color.red(f"Logout failed: {e}"))
            return
        print(color.green("Bilibili cookies deleted locally."))

    def run(self) -> None:
        """Main CLI loop"""
        print(color.cyan_bold("  Music Library CLI"))

        while self.running:
            try:
                # Mode selection
                if self.mode is None:
                    idx = self._select("Select API Mode",
                                       ["YouTube Music", "Yandex Music", "Buildin AI",
                                        "Telegram", "Google Drive", "YouTube Channel",
                                        "Bilibili Channel"],
                                       back_label="Exit")
                    if idx == -1:
                        print("\n" + color.cyan("Goodbye!"))
                        self.running = False
                        break
                    self.mode = ['ytmusic', 'yamusic', 'buildin', 'telegram',
                                 'gdrive', 'youtube_channel', 'bilibili_channel'][idx]

                # YouTube Music mode
                elif self.mode == 'ytmusic':
                    idx = self._select("YouTube Music", self.YT_MENU, back_label="Back")
                    if idx == -1:
                        self.mode = None
                        continue
                    self._dispatch_yt(idx)

                # Yandex Music mode
                elif self.mode == 'yamusic':
                    idx = self._select("Yandex Music", self.YA_MENU, back_label="Back")
                    if idx == -1:
                        self.mode = None
                        continue
                    self._dispatch_ya(idx)

                # Buildin AI mode
                elif self.mode == 'buildin':
                    idx = self._select("Buildin AI", self.BUILDIN_MENU, back_label="Back")
                    if idx == -1:
                        self.mode = None
                        continue
                    self._dispatch_buildin(idx)

                # Telegram mode
                elif self.mode == 'telegram':
                    idx = self._select("Telegram", self.TELEGRAM_MENU, back_label="Back")
                    if idx == -1:
                        self.mode = None
                        continue
                    self._dispatch_telegram(idx)

                # Google Drive mode
                elif self.mode == 'gdrive':
                    idx = self._select("Google Drive", self.GOOGLE_DRIVE_MENU,
                                       back_label="Back")
                    if idx == -1:
                        self.mode = None
                        continue
                    self._dispatch_google_drive(idx)

                # YouTube Channel mode
                elif self.mode == 'youtube_channel':
                    idx = self._select("YouTube Channel",
                                       self.YOUTUBE_CHANNEL_MENU,
                                       back_label="Back")
                    if idx == -1:
                        self.mode = None
                        continue
                    self._dispatch_youtube_channel(idx)

                # Bilibili Channel mode
                elif self.mode == 'bilibili_channel':
                    idx = self._select("Bilibili Channel",
                                       self.BILIBILI_MENU,
                                       back_label="Back")
                    if idx == -1:
                        self.mode = None
                        continue
                    self._dispatch_bilibili(idx)

            except KeyboardInterrupt:
                print("\n\n" + color.cyan("Goodbye!"))
                self.running = False
            except Exception as e:
                print(color.red(f"\nError: {e}"))

    @staticmethod
    def _pause() -> None:
        """Wait for Enter / space / any key before returning to the menu."""
        print()
        input(color.yellow("Press Enter to continue..."))

    def _dispatch_yt(self, idx: int) -> None:
        assert 0 <= idx < len(self.YT_MENU), f"Invalid YT menu index: {idx}"
        cmds = [
            self.list_playlists,
            self.get_playlist_artists,
            lambda: print(f"Found {len(self.ytmusic.get_track_out_playlist())} tracks"),
            lambda: self.ytmusic.print_tracks(self.ytmusic.get_track_out_playlist()),
            self.ytmusic.update_playlists_map,
            self.ytmusic.distribute_tracks,
            lambda: self._download(self.ytmusic.download_all_playlists,
                                   "⬇️ YouTube Music: downloaded all playlists"),
            lambda: self._download(self.ytmusic.download_track,
                                   "⬇️ YouTube Music: downloaded track", "9zhK-QaEYZY"),
            lambda: self._download(self.ytmusic.download_missing_lyrics,
                                   "🎤 YouTube Music: lyrics fetched"),
        ]
        cmds[idx]()
        self._pause()

    def _dispatch_ya(self, idx: int) -> None:
        assert 0 <= idx < len(self.YA_MENU), f"Invalid YA menu index: {idx}"
        cmds = [
            self.transfer_tracks,
            lambda: self._download(self.yamusic.download_playlists,
                                   "⬇️ Yandex Music: downloaded all playlists"),
            lambda: self._download(self.yamusic.download_like_tracks,
                                   "⬇️ Yandex Music: downloaded liked tracks"),
            self.yamusic.playlist_map,
            self.yamusic.check_tracks,
            self.yamusic.sync_playlists_from_yaml,
        ]
        cmds[idx]()
        self._pause()

    def _dispatch_buildin(self, idx: int) -> None:
        assert 0 <= idx < len(self.BUILDIN_MENU), f"Invalid Buildin menu index: {idx}"
        cmds = [
            self.buildin_login,
            self.buildin_status,
            self.buildin_tools,
            self.buildin_call_tool,
            self.buildin_logout,
            self.buildin_export_maps,
            self.buildin_import_maps,
        ]
        cmds[idx]()
        self._pause()

    def _dispatch_telegram(self, idx: int) -> None:
        assert 0 <= idx < len(self.TELEGRAM_MENU), f"Invalid Telegram menu index: {idx}"
        cmds = [
            self.telegram_status,
            self.telegram_test,
            self.telegram_broadcast,
            self.telegram_allow,
            self.telegram_listen,
            self.telegram_user_status,
            self.telegram_user_login,
            self.telegram_saved,
            self.telegram_user_logout,
        ]
        cmds[idx]()
        self._pause()

    def _dispatch_google_drive(self, idx: int) -> None:
        assert 0 <= idx < len(self.GOOGLE_DRIVE_MENU), f"Invalid Google Drive menu index: {idx}"
        cmds = [
            self.google_drive_login,
            self.google_drive_status,
            self.google_drive_list,
            self.google_drive_upload_file,
            self.google_drive_upload_directory,
            self.google_drive_logout,
        ]
        cmds[idx]()
        self._pause()

    def _dispatch_youtube_channel(self, idx: int) -> None:
        assert 0 <= idx < len(self.YOUTUBE_CHANNEL_MENU), f"Invalid YouTube Channel menu index: {idx}"
        cmds = [
            self.youtube_channel_login,
            self.youtube_channel_status,
            self.youtube_channel_upload_video,
            self.youtube_channel_update_video,
            self.youtube_channel_set_thumbnail,
            self.youtube_channel_create_playlist,
            self.youtube_channel_list_playlists,
            self.youtube_channel_add_to_playlist,
            self.youtube_channel_list_videos,
            self.youtube_channel_logout,
        ]
        cmds[idx]()
        self._pause()

    def _dispatch_bilibili(self, idx: int) -> None:
        assert 0 <= idx < len(self.BILIBILI_MENU), f"Invalid Bilibili menu index: {idx}"
        cmds = [
            self.bilibili_channel_login,
            self.bilibili_channel_status,
            self.bilibili_channel_upload_video,
            self.bilibili_channel_update_video,
            self.bilibili_channel_list_videos,
            self.bilibili_channel_recent_stats,
            self.bilibili_channel_video_details,
            self.bilibili_channel_comments_reply,
            self.bilibili_channel_renew,
            self.bilibili_channel_logout,
        ]
        cmds[idx]()
        self._pause()
