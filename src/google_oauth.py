"""Shared Google OAuth 2.0 helpers for Drive and YouTube integrations.

Both :class:`src.googledrive.GoogleDriveClient` and
:class:`src.youtube.YouTubeChannelClient` use the installed-app OAuth flow with
a token stored in a managed ``config/config.yaml`` block. This module keeps the
loopback flow, token store, refreshed credentials and proxy wiring in one place
so both clients apply the same route and error handling.

The module is lazy: no Google/httplib2/requests-oauthlib imports happen until a
helper is called.
"""

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Optional, Union
from urllib.parse import urlparse

import yaml

from . import paths
from .config import update_section

if TYPE_CHECKING:  # heavy Google imports stay out of the module import path
    from google.oauth2.credentials import Credentials

logger = logging.getLogger(__name__)


class GoogleTokenStore:
    """OAuth credentials stored in a managed YAML section.

    Only the values the Google credentials object needs are written back, plus
    display fields (``account``/``channel_id`` when present).
    """

    KEEP = (
        "token",
        "refresh_token",
        "token_uri",
        "client_id",
        "client_secret",
        "scopes",
        "universe_domain",
        "expiry",
        "account",
        "channel_id",
    )

    def __init__(
        self,
        config_path: Union[str, Path],
        section: str,
        error_cls: type[Exception] = RuntimeError,
    ):
        # Anchor relative paths to the repository root (same rule as every
        # other runtime path), so the store works from any CWD.
        self.path = paths.resolve(config_path)
        self.section = section
        self.error_cls = error_cls
        # config.yaml holds the large YouTube auth block too; cache the parsed
        # token so a status screen does not re-read/parse the file repeatedly.
        self._cache: Optional[Dict[str, Any]] = None

    def load(self) -> Dict[str, Any]:
        if self._cache is not None:
            return dict(self._cache)
        auth: Dict[str, Any] = {}
        try:
            config = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        except FileNotFoundError:
            config = {}
        except yaml.YAMLError as e:
            raise self.error_cls(f"Corrupt config file {self.path}: {e}") from e
        if isinstance(config, dict):
            section = config.get(self.section) or {}
            if isinstance(section, dict) and isinstance(section.get("auth"), dict):
                auth = dict(section["auth"])
        self._cache = auth
        return dict(auth)

    def save(self, data: Dict[str, Any]) -> None:
        auth = {k: data[k] for k in self.KEEP if data.get(k) not in (None, "")}
        section = {"auth": auth} if auth else {}
        try:
            update_section(self.path, self.section, section)
        except ValueError as e:
            raise self.error_cls(str(e)) from e
        self._cache = auth

    def clear(self) -> None:
        self.save({})


def proxy_info(url: Optional[str], error_cls: type[Exception] = RuntimeError) -> Any:
    """Build an ``httplib2.ProxyInfo`` for a proxy URL (``None`` = direct).

    ``httplib2`` only reads proxy environment variables by default, while this
    project resolves proxies through ``src/proxy.py`` (env vars, then GNOME
    settings). Passing the resolved value explicitly keeps Google requests on
    the same route as YouTube/Telegram and makes ``proxy: false`` really mean
    direct.
    """
    if not url:
        return None

    import httplib2
    import socks

    parsed = urlparse(url if "://" in url else f"http://{url}")
    scheme = (parsed.scheme or "http").lower()
    proxy_types = {
        "http": socks.PROXY_TYPE_HTTP,
        "https": socks.PROXY_TYPE_HTTP,
        "socks4": socks.PROXY_TYPE_SOCKS4,
        "socks5": socks.PROXY_TYPE_SOCKS5,
    }
    proxy_type = proxy_types.get(scheme)
    if proxy_type is None or not parsed.hostname:
        raise error_cls(
            f"Unsupported proxy URL {url!r} "
            "(use http://, socks4:// or socks5://host:port)"
        )
    return httplib2.ProxyInfo(
        proxy_type,
        parsed.hostname,
        parsed.port or (1080 if scheme.startswith("socks") else 8080),
        proxy_user=parsed.username,
        proxy_pass=parsed.password,
    )


def client_config(
    client_id: str, client_secret: str
) -> Dict[str, Dict[str, Any]]:
    """Build an installed-app OAuth client config for the loopback flow."""
    return {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }


def read_credentials_file(
    path: Path, error_cls: type[Exception] = RuntimeError
) -> tuple[str, str]:
    """Read ``client_id``/``client_secret`` from a Google credentials JSON."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise error_cls(f"Credentials file not found: {path}") from e
    except (OSError, json.JSONDecodeError) as e:
        raise error_cls(f"Cannot read credentials file {path}: {e}") from e
    if not isinstance(data, dict):
        raise error_cls(
            f"{path} has no client_id/client_secret "
            "(expected a Google OAuth client JSON)"
        )
    block = data.get("installed") or data.get("web") or data
    if not isinstance(block, dict):
        raise error_cls(
            f"{path} has no client_id/client_secret "
            "(expected a Google OAuth client JSON)"
        )
    client_id = block.get("client_id")
    client_secret = block.get("client_secret")
    if not client_id or not client_secret:
        raise error_cls(
            f"{path} has no client_id/client_secret "
            "(expected a Google OAuth client JSON)"
        )
    return str(client_id), str(client_secret)


def proxy_session(proxy: Optional[str] = None) -> Any:
    """Create a ``requests.Session`` bound to the resolved proxy route."""
    import requests

    session = requests.Session()
    session.trust_env = False
    if proxy:
        session.proxies = {"http": proxy, "https": proxy}
    return session


def auth_request(proxy: Optional[str] = None) -> Any:
    """Create a ``google.auth.transport.requests.Request`` via the proxy."""
    from google.auth.transport.requests import Request

    return Request(session=proxy_session(proxy))


def run_installed_flow(
    client_id: str,
    client_secret: str,
    scopes: list[str],
    proxy: Optional[str] = None,
    error_cls: type[Exception] = RuntimeError,
) -> "Credentials":
    """Run the installed-app OAuth flow in a local browser via the proxy."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_config(
        client_config(client_id, client_secret),
        scopes=scopes,
    )
    # Keep token exchange and refresh on the app's resolved route instead of
    # letting requests/oauthlib auto-detect environment proxies.
    flow.oauth2session.trust_env = False
    if proxy:
        flow.oauth2session.proxies = {"http": proxy, "https": proxy}
    try:
        return flow.run_local_server(
            port=0, access_type="offline", prompt="consent"
        )
    except Exception as e:  # oauthlib raises a variety of errors
        raise error_cls(f"Google login failed: {e}") from e


def revoke_token(token: str, proxy: Optional[str] = None) -> None:
    """Revoke a Google OAuth token, logging (not raising) transport errors."""
    try:
        with proxy_session(proxy) as session:
            # Token goes in the POST body, not the query string, so it cannot
            # leak into proxy/access logs.
            session.post(
                "https://oauth2.googleapis.com/revoke",
                data={"token": token},
                timeout=10,
            )
    except Exception as e:
        logger.warning("Google token revoke failed: %s", e)
