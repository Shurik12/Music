#!/usr/bin/env python3
"""
Yandex.Music to YouTube Music Transfer Tool
Main entry point
"""

from src import (
    load_config,
    parse_args,
    setup_logging,
    get_logger,
    YaMusicHandle,
    YTMusicClient,
    BuildinClient,
    TelegramClient,
    TelegramUserClient,
    GoogleDriveClient,
    YouTubeChannelClient,
    BiliupClient,
    XiaoheiheClient,
    LinkedInClient,
    JobMonitor,
    CLI
)
from src.buildin import DEFAULT_MCP_URL
from src import paths
from src.proxy import system_proxy
from pathlib import Path
from typing import Dict, Optional
import sys


def _resolve_proxy(section: Dict, args, key: str = "ytmusic") -> Optional[str]:
    """Pick the proxy URL for an API section; CLI flags win over config.

    Precedence: `--no-proxy` (direct) → `--proxy-port N` → `<key>.proxy` →
    the system proxy (environment variables, then GNOME settings).

    `<key>.proxy` may be a URL, `system`/`auto` to use the system proxy
    explicitly, or `false`/empty to force a direct connection (useful when a
    transparent DPI-bypass such as zapret is in use and the system proxy should
    be ignored). `None` means a direct connection. Used for `ytmusic`,
    `google_drive`, `youtube`, `biliup` and `xiaoheihe`; Yandex Music always
    connects directly.
    """
    if args.no_proxy:
        return None
    if args.proxy_port:
        return f"socks5://127.0.0.1:{args.proxy_port}"
    if "proxy" in section:
        proxy = section.get("proxy")
        if proxy is True:
            return system_proxy()
        if proxy in (None, "", False):
            return None
        if isinstance(proxy, str) and proxy.strip().lower() in ("system", "auto", "true"):
            return system_proxy()
        if not isinstance(proxy, str):
            raise ValueError(
                f"config '{key}.proxy' must be a proxy URL string, "
                "'system', or false (e.g. socks5://127.0.0.1:1080)"
            )
        return proxy
    return system_proxy()


def main() -> None:
    # Create the directories the app writes to (all anchored to the repo root)
    paths.ensure_directories()
    logs_dir = paths.LOGS_DIR
    
    # Parse command line arguments
    args = parse_args()
    
    # Setup logging first - use logs directory
    # All output paths are anchored to the repo root via paths.resolve()
    args.output = str(paths.resolve(args.output))
    
    log_file = setup_logging(args.log_level, args.output)
    logger = get_logger(__name__)
    
    try:
        # Load configuration
        config = load_config(args.config)
        
        # Log configuration info
        logger.info("Starting Yandex.Music to YouTube Music transfer")
        logger.info(f"Config file: {paths.resolve_config(args.config)}")
        logger.info(f"Output file: {args.output}")
        
        ytmusic_download_dir = paths.resolve(
            config.get("ytmusic_download_dir", paths.DOWNLOAD_DIR)
        )
        logger.info(f"YouTube Music download directory: {ytmusic_download_dir}")
        
        # Initialize clients
        yamusic_token = config.get("yamusic_token")
        if isinstance(yamusic_token, str):
            yamusic_token = yamusic_token.strip()
        if yamusic_token:
            logger.info("Initializing Yandex.Music client...")
            yamusic = YaMusicHandle(yamusic_token)
            logger.info("Yandex Music: configured")
        else:
            yamusic = None
            logger.info(
                "Yandex Music: not configured (no yamusic_token); "
                "Yandex actions are disabled"
            )

        ytmusic_config = config.get("ytmusic") or {}
        if not isinstance(ytmusic_config, dict):
            raise ValueError("config 'ytmusic' section must be a mapping")
        yt_auth = ytmusic_config.get("auth")
        if yt_auth is not None and not isinstance(yt_auth, dict):
            raise ValueError("config 'ytmusic.auth' must be a mapping of HTTP headers")
        yt_proxy = _resolve_proxy(ytmusic_config, args)
        logger.info(
            "YouTube Music proxy: %s",
            yt_proxy or "none (direct connection)",
        )
        download_lyrics = config.get("ytmusic_download_lyrics", True)
        if not isinstance(download_lyrics, bool):
            raise ValueError("config 'ytmusic_download_lyrics' must be true or false")
        if getattr(args, "no_lyrics", False):
            download_lyrics = False
        logger.info(
            "YouTube Music lyrics: %s",
            "enabled (.lrc sidecar)" if download_lyrics else "disabled",
        )
        ytmusic_configured = bool(yt_auth) or paths.browser_auth_file().is_file()
        if ytmusic_configured:
            logger.info("Initializing YouTube Music client...")
            ytmusic = YTMusicClient(
                str(ytmusic_download_dir),
                auth=yt_auth,
                proxy=yt_proxy,
                download_lyrics=download_lyrics,
            )
            logger.info("YouTube Music: configured")
        else:
            ytmusic = None
            logger.info(
                "YouTube Music: not configured (no ytmusic.auth or "
                "config/browser.json); YouTube Music actions are disabled"
            )
        
        logger.info("Successfully initialized music clients")
        
        # Buildin AI (MCP) client; no network access until a command needs it
        buildin_config = config.get("buildin") or {}
        if not isinstance(buildin_config, dict):
            raise ValueError("config 'buildin' section must be a mapping")
        buildin_url = buildin_config.get("mcp_url", DEFAULT_MCP_URL)
        buildin = BuildinClient(
            mcp_url=buildin_url,
            config_path=paths.resolve_config(args.config),
        )
        logger.info(f"Buildin MCP endpoint: {buildin_url}")

        # Telegram bot (Bot API); optional — no network access until a command
        # uses it. Configured via the `telegram:` section of config.yaml.
        telegram_config = config.get("telegram") or {}
        if not isinstance(telegram_config, dict):
            raise ValueError("config 'telegram' section must be a mapping")
        telegram = TelegramClient(telegram_config)
        logger.info("Telegram bot: configured" if telegram.token else "Telegram bot: not configured (no telegram.token)")
        # Telegram user account (MTProto session), for Saved Messages / dialogs.
        # Lazy: no connection until a Telegram menu action needs it.
        telegram_user = TelegramUserClient(telegram_config)
        logger.info(
            "Telegram user session: %s",
            "configured" if telegram_user.configured else "not configured (no telegram.api_id/api_hash)",
        )

        # Google Drive backup target (OAuth). Lazy: no network access until a
        # Google Drive menu action needs it; the token block is written to
        # config.yaml (`google_drive_token`) by the client itself.
        google_drive_config = config.get("google_drive") or {}
        if not isinstance(google_drive_config, dict):
            raise ValueError("config 'google_drive' section must be a mapping")
        gd_proxy = _resolve_proxy(google_drive_config, args, "google_drive")
        logger.info(
            "Google Drive proxy: %s", gd_proxy or "none (direct connection)"
        )
        google_drive = GoogleDriveClient(
            google_drive_config,
            config_path=paths.resolve_config(args.config),
            proxy=gd_proxy,
        )
        logger.info(
            "Google Drive: %s",
            "authorized" if google_drive.is_authorized() else
            ("configured, login required" if google_drive.configured
             else "not configured"),
        )

        # YouTube Data API v3 channel client (OAuth). Lazy like Google Drive:
        # no network access and no Google-library import until a channel menu
        # action runs. Reuses the google_drive OAuth client when youtube has no
        # client_id/client_secret of its own.
        youtube_config = config.get("youtube") or {}
        if not isinstance(youtube_config, dict):
            raise ValueError("config 'youtube' section must be a mapping")
        youtube_proxy = _resolve_proxy(youtube_config, args, "youtube")
        logger.info(
            "YouTube Channel proxy: %s",
            youtube_proxy or "none (direct connection)",
        )
        youtube_channel = YouTubeChannelClient(
            youtube_config,
            config_path=paths.resolve_config(args.config),
            proxy=youtube_proxy,
            fallback_config=google_drive_config,
        )
        logger.info(
            "YouTube Channel: %s",
            "authorized" if youtube_channel.is_authorized() else
            ("configured, login required" if youtube_channel.configured
             else "not configured"),
        )

        # Bilibili channel via the external biliup CLI + cookie file. Lazy:
        # no subprocess/network calls until a Bilibili Channel action runs.
        biliup_config = config.get("biliup") or {}
        if not isinstance(biliup_config, dict):
            raise ValueError("config 'biliup' section must be a mapping")
        biliup_proxy = _resolve_proxy(biliup_config, args, "biliup")
        logger.info(
            "Bilibili (biliup) proxy: %s",
            biliup_proxy or "none (direct connection)",
        )
        biliup_client = BiliupClient(
            biliup_config,
            config_path=paths.resolve_config(args.config),
            proxy=biliup_proxy,
        )
        logger.info(
            "Bilibili (biliup): %s",
            "authorized" if biliup_client.is_authorized() else
            ("biliup found, login required" if biliup_client.configured
             else "biliup not found / not configured"),
        )

        # Xiaoheihe via the external xiaoheihe-cli (JSON CLI mode, no MCP).
        # Lazy: no subprocess/network calls until a Xiaoheihe menu action runs.
        xiaoheihe_config = config.get("xiaoheihe") or {}
        if not isinstance(xiaoheihe_config, dict):
            raise ValueError("config 'xiaoheihe' section must be a mapping")
        xiaoheihe_proxy = _resolve_proxy(xiaoheihe_config, args, "xiaoheihe")
        logger.info(
            "Xiaoheihe proxy: %s",
            xiaoheihe_proxy or "none (direct connection)",
        )
        xiaoheihe_client = XiaoheiheClient(
            xiaoheihe_config,
            config_path=paths.resolve_config(args.config),
            proxy=xiaoheihe_proxy,
        )
        logger.info(
            "Xiaoheihe: %s",
            "authorized" if xiaoheihe_client.is_authorized() else
            ("xiaoheihe-cli found, login required" if xiaoheihe_client.configured
             else "xiaoheihe-cli not found / not configured"),
        )

        # LinkedIn (token-only member API: OIDC profile + Share on LinkedIn).
        # Lazy: no network calls until a LinkedIn menu action runs; the token
        # lives in the managed `linkedin_token` block of config.yaml.
        linkedin_config = config.get("linkedin") or {}
        if not isinstance(linkedin_config, dict):
            raise ValueError("config 'linkedin' section must be a mapping")
        linkedin_proxy = _resolve_proxy(linkedin_config, args, "linkedin")
        logger.info(
            "LinkedIn proxy: %s", linkedin_proxy or "none (direct connection)"
        )
        linkedin_client = LinkedInClient(
            linkedin_config,
            config_path=paths.resolve_config(args.config),
            proxy=linkedin_proxy,
        )
        logger.info(
            "LinkedIn: %s",
            "authorized" if linkedin_client.is_authorized()
            else "not authorized (set an access token from Developer Portal)",
        )

        # Job monitor (Telegram public channels, RemoteOK, Greenhouse).
        # Lazy: no network calls until a Job Monitor menu action runs.
        jobs_config = config.get("jobs") or {}
        if not isinstance(jobs_config, dict):
            raise ValueError("config 'jobs' section must be a mapping")
        jobs_proxy = _resolve_proxy(jobs_config, args, "jobs")
        logger.info(
            "Job monitor proxy: %s", jobs_proxy or "none (direct connection)"
        )
        job_monitor = JobMonitor(
            jobs_config,
            config_path=paths.resolve_config(args.config),
            proxy=jobs_proxy,
        )
        logger.info(
            "Job monitor: %d keywords, %d Telegram channels, %d Greenhouse boards",
            len(job_monitor.keywords),
            len(job_monitor.telegram_channels),
            len(job_monitor.greenhouse_boards),
        )

        # Start CLI interface
        cli = CLI(yamusic, ytmusic, buildin, args, telegram, telegram_user,
                  google_drive=google_drive,
                  youtube_channel=youtube_channel,
                  bilibili_channel=biliup_client,
                  xiaoheihe=xiaoheihe_client,
                  linkedin=linkedin_client,
                  jobs=job_monitor,
                  download_dir=str(ytmusic_download_dir))
        cli.run()
        
        logger.info("Transfer completed successfully")
        
    except KeyboardInterrupt:
        logger.info("Transfer interrupted by user")
        exit(0)
    except Exception as e:
        logger.error(f"Application error: {e}", exc_info=True)
        # Logging is file-only, so a startup failure would otherwise be silent
        # and `make run` would just exit with status 1.
        print(f"ERROR: {type(e).__name__}: {e}", file=sys.stderr)
        print(f"       Full traceback: {log_file}", file=sys.stderr)
        exit(1)


if __name__ == "__main__":
    main()