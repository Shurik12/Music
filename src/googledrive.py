"""Google Drive integration: OAuth 2.0 login plus Drive v3 file operations.

Configuration lives in ``config/config.yaml``:

* ``google_drive`` — user-managed settings (client id/secret, optional default
  folder, optional scope override, optional path to a Google ``credentials.json``).
* ``google_drive_token`` — an app-managed block with the OAuth token. It is
  written between marker comments by :class:`GoogleDriveTokenStore`; only the
  fields Google's credentials object needs are stored.

The module is lazy: importing it and constructing :class:`GoogleDriveClient`
make no network calls and do not import the (heavy) Google client libraries
until a Drive operation actually runs. ``GOOGLE_DRIVE_CLIENT_ID`` /
``GOOGLE_DRIVE_CLIENT_SECRET`` override the values from the config file, which
is handy for one-off runs without touching ``config.yaml``.
"""

import json
import logging
import mimetypes
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Union
from urllib.parse import urlparse

import yaml

from . import paths
from .config import update_section

if TYPE_CHECKING:  # heavy Google imports stay out of the module import path
    from google.oauth2.credentials import Credentials

logger = logging.getLogger(__name__)

# Full Drive scope: the tool both reads folders the user created manually and
# uploads into them, which `drive.file` cannot do for pre-existing folders.
DEFAULT_SCOPES = ["https://www.googleapis.com/auth/drive"]
DEFAULT_FOLDER = "Music"
FOLDER_MIME = "application/vnd.google-apps.folder"
TOKEN_SECTION = "google_drive_token"

_FILE_FIELDS = "id, name, mimeType, size, modifiedTime, webViewLink"


class GoogleDriveError(RuntimeError):
    """Raised for Google Drive OAuth/API failures with a user-readable message."""


def _proxy_info(url: Optional[str]) -> Any:
    """Build an ``httplib2.ProxyInfo`` for a proxy URL (``None`` = direct).

    ``httplib2`` only reads proxy environment variables by default, while this
    project resolves proxies through ``src/proxy.py`` (env vars, then GNOME
    settings). Passing the resolved value explicitly keeps Drive on the same
    route as YouTube/Telegram and makes ``proxy: false`` really mean direct.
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
        raise GoogleDriveError(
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


class GoogleDriveTokenStore:
    """OAuth credentials stored in the ``google_drive_token`` block of YAML.

    Only the values the Google credentials object needs are written back, which
    keeps ``config/config.yaml`` readable and free of token-response noise.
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
    )

    def __init__(self, config_path: Union[str, Path], section: str = TOKEN_SECTION):
        # Anchor relative paths to the repository root (same rule as every
        # other runtime path), so the store works from any CWD.
        self.path = paths.resolve(config_path)
        self.section = section
        # config.yaml holds the large YouTube auth block too; cache the parsed
        # token so a status screen does not re-read/parse the file several times.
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
            raise GoogleDriveError(f"Corrupt config file {self.path}: {e}") from e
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
            raise GoogleDriveError(str(e)) from e
        self._cache = auth

    def clear(self) -> None:
        self.save({})


def _client_config(
    client_id: str, client_secret: str
) -> Dict[str, Dict[str, Any]]:
    return {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }


class GoogleDriveClient:
    """Thin Google Drive v3 wrapper with token persistence in ``config.yaml``."""

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        config_path: Optional[Path] = None,
        proxy: Optional[str] = None,
    ):
        config = dict(config or {})
        self.config = config
        self.token_store = GoogleDriveTokenStore(
            config_path or paths.DEFAULT_CONFIG_FILE
        )
        # Resolved by main._resolve_proxy (system proxy by default, None = direct)
        # and applied to both the API client and the token-revoke request.
        self.proxy = proxy or None

        self.client_id = str(
            os.environ.get("GOOGLE_DRIVE_CLIENT_ID")
            or config.get("client_id")
            or ""
        )
        self.client_secret = str(
            os.environ.get("GOOGLE_DRIVE_CLIENT_SECRET")
            or config.get("client_secret")
            or ""
        )
        credentials_file = config.get("credentials_file")
        if (not self.client_id or not self.client_secret) and credentials_file:
            self.client_id, self.client_secret = self._read_credentials_file(
                paths.resolve(credentials_file)
            )

        scopes = config.get("scopes") or DEFAULT_SCOPES
        if isinstance(scopes, str):
            scopes = [scopes]
        if not isinstance(scopes, (list, tuple)) or not all(
            isinstance(scope, str) and scope for scope in scopes
        ):
            raise ValueError("config 'google_drive.scopes' must be a list of strings")
        self.scopes = list(scopes)
        self.folder = str(config.get("folder") or DEFAULT_FOLDER)
        self._service = None

    @staticmethod
    def _read_credentials_file(path: Path) -> tuple[str, str]:
        """Read ``client_id``/``client_secret`` from a Google credentials.json."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as e:
            raise GoogleDriveError(f"Credentials file not found: {path}") from e
        except (OSError, json.JSONDecodeError) as e:
            raise GoogleDriveError(f"Cannot read credentials file {path}: {e}") from e
        block = data.get("installed") or data.get("web") or data
        client_id = block.get("client_id")
        client_secret = block.get("client_secret")
        if not client_id or not client_secret:
            raise GoogleDriveError(
                f"{path} has no client_id/client_secret "
                "(expected a Google OAuth client JSON)"
            )
        return str(client_id), str(client_secret)

    # ===== Status =====

    @property
    def configured(self) -> bool:
        """True when the OAuth client id/secret are known (login may still be needed).

        The stored token also carries ``client_id``/``client_secret`` (Google
        includes them in the authorized-user JSON), so a token minted earlier
        keeps working even if the ``google_drive`` config section is removed.
        """
        if self.client_id and self.client_secret:
            return True
        data = self.token_store.load()
        return bool(data.get("client_id") and data.get("client_secret"))

    def is_authorized(self) -> bool:
        data = self.token_store.load()
        return bool(data.get("refresh_token") or data.get("token"))

    def status(self) -> Dict[str, Any]:
        """Return the local auth state (no network calls)."""
        data = self.token_store.load()
        return {
            "configured": self.configured,
            "authorized": self.is_authorized(),
            "account": data.get("account"),
            "expiry": data.get("expiry"),
            "scopes": data.get("scopes") or self.scopes,
            "folder": self.folder,
            "config_file": str(self.token_store.path),
        }

    # ===== OAuth =====

    def _require_client(self) -> None:
        if self.client_id and self.client_secret:
            return
        data = self.token_store.load()
        if data.get("client_id") and data.get("client_secret"):
            self.client_id = str(data["client_id"])
            self.client_secret = str(data["client_secret"])
            return
        raise GoogleDriveError(
            "Google Drive needs `google_drive.client_id` and "
            "`google_drive.client_secret` in config/config.yaml "
            "(or GOOGLE_DRIVE_CLIENT_ID / GOOGLE_DRIVE_CLIENT_SECRET), "
            "or a `google_drive.credentials_file` pointing at a Google "
            "OAuth client JSON"
        )

    def login(self) -> Dict[str, Any]:
        """Run the installed-app OAuth flow in a local browser and persist tokens."""
        self._require_client()
        from google_auth_oauthlib.flow import InstalledAppFlow

        flow = InstalledAppFlow.from_client_config(
            _client_config(self.client_id, self.client_secret),
            scopes=self.scopes,
        )
        try:
            credentials = flow.run_local_server(
                port=0, access_type="offline", prompt="consent"
            )
        except Exception as e:  # oauthlib raises a variety of errors
            raise GoogleDriveError(f"Google login failed: {e}") from e

        data = json.loads(credentials.to_json())
        account = ""
        try:
            info = self._about(credentials)
            user = info.get("user") or {}
            account = user.get("emailAddress") or user.get("displayName") or ""
        except Exception as e:
            logger.warning("Could not read the Google account profile: %s", e)
        data["account"] = account
        self.token_store.save(data)
        self._service = None
        logger.info("Google Drive authorization stored (account=%s)", account or "?")
        if not data.get("refresh_token"):
            logger.warning(
                "Google did not issue a refresh token; the session will expire "
                "and require logging in again"
            )
        return {
            "account": account,
            "expiry": data.get("expiry"),
            "refresh_token": bool(data.get("refresh_token")),
        }

    def logout(self) -> None:
        """Revoke the stored token at Google and clear the managed block."""
        data = self.token_store.load()
        token = data.get("refresh_token") or data.get("token")
        if token:
            try:
                import requests

                # Token goes in the POST body, not the query string, so it
                # cannot leak into proxy/access logs.
                with requests.Session() as session:
                    session.trust_env = False
                    if self.proxy:
                        session.proxies = {"http": self.proxy, "https": self.proxy}
                    session.post(
                        "https://oauth2.googleapis.com/revoke",
                        data={"token": token},
                        timeout=10,
                    )
            except Exception as e:
                logger.warning("Google token revoke failed: %s", e)
        self.token_store.clear()
        self._service = None

    # ===== Credentials / service =====

    def _credentials(self) -> "Credentials":
        """Load stored credentials, refreshing them when expired."""
        self._require_client()
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        data = self.token_store.load()
        if not data:
            raise GoogleDriveError(
                "Google Drive is not logged in — run Google Drive → Log in"
            )
        info = dict(data)
        info.pop("account", None)
        # Stored scopes may lag behind the config if the user widened them; the
        # token itself was granted whatever Google issued, so keep the stored
        # list when present.
        scopes = info.get("scopes") or self.scopes
        try:
            credentials = Credentials.from_authorized_user_info(info, scopes)
        except ValueError as e:
            raise GoogleDriveError(
                f"Stored Google credentials are unusable ({e}); log in again"
            ) from e

        if not credentials.valid:
            if credentials.expired and credentials.refresh_token:
                try:
                    credentials.refresh(Request())
                except Exception as e:
                    raise GoogleDriveError(
                        "Google authorization expired and cannot be refreshed "
                        f"({e}); run Google Drive → Log in"
                    ) from e
                refreshed = json.loads(credentials.to_json())
                refreshed["account"] = data.get("account")
                self.token_store.save(refreshed)
            else:
                raise GoogleDriveError(
                    "Google Drive authorization is no longer valid — "
                    "run Google Drive → Log in"
                )
        return credentials

    def _build_service(self, credentials: "Credentials") -> Any:
        """Build a Drive v3 service bound to the resolved proxy route."""
        import httplib2
        from google_auth_httplib2 import AuthorizedHttp
        from googleapiclient.discovery import build

        http = httplib2.Http(proxy_info=_proxy_info(self.proxy))
        return build(
            "drive",
            "v3",
            http=AuthorizedHttp(credentials, http=http),
            cache_discovery=False,
        )

    def service(self) -> Any:
        """Return a cached Drive v3 ``service`` resource, authenticating lazily."""
        if self._service is None:
            self._service = self._build_service(self._credentials())
        return self._service

    def _about(self, credentials: "Credentials") -> Dict[str, Any]:
        service = self._build_service(credentials)
        return (
            service.about()
            .get(fields="user(displayName, emailAddress), "
                       "storageQuota(usage, limit)")
            .execute()
        )

    def about(self) -> Dict[str, Any]:
        """Return account profile and storage quota (network call)."""
        return (
            self.service()
            .about()
            .get(fields="user(displayName, emailAddress), "
                       "storageQuota(usage, limit)")
            .execute()
        )

    # ===== Drive operations =====

    @staticmethod
    def _quote(name: str) -> str:
        """Escape a Drive query string literal."""
        return name.replace("\\", "\\\\").replace("'", "\\'")

    def find_folder(
        self, name: str, parent_id: Optional[str] = None
    ) -> Optional[str]:
        """Return the id of the first non-trashed folder called ``name``."""
        parts = [
            f"mimeType = '{FOLDER_MIME}'",
            f"name = '{self._quote(name)}'",
            "trashed = false",
        ]
        if parent_id:
            parts.append(f"'{parent_id}' in parents")
        response = (
            self.service()
            .files()
            .list(
                q=" and ".join(parts),
                pageSize=1,
                fields="files(id, name)",
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            .execute()
        )
        files = response.get("files") or []
        return files[0]["id"] if files else None

    def ensure_folder(
        self, name: str, parent_id: Optional[str] = None
    ) -> str:
        """Return the id of folder ``name``, creating it when missing."""
        folder_id = self.find_folder(name, parent_id)
        if folder_id:
            return folder_id
        body: Dict[str, Any] = {"name": name, "mimeType": FOLDER_MIME}
        if parent_id:
            body["parents"] = [parent_id]
        created = (
            self.service()
            .files()
            .create(body=body, fields="id, name", supportsAllDrives=True)
            .execute()
        )
        logger.info("Created Google Drive folder %s (%s)", name, created["id"])
        return created["id"]

    def find_folder_path(self, name: str) -> Optional[str]:
        """Resolve an ``A/B`` folder path by lookup only (no creation)."""
        parent_id: Optional[str] = None
        for part in [p for p in name.strip().strip("/").split("/") if p]:
            parent_id = self.find_folder(part, parent_id)
            if parent_id is None:
                return None
        return parent_id

    def find_file(
        self, name: str, parent_id: Optional[str] = None
    ) -> Optional[str]:
        """Return the id of the first non-folder file called ``name``."""
        parts = [
            f"name = '{self._quote(name)}'",
            f"mimeType != '{FOLDER_MIME}'",
            "trashed = false",
        ]
        if parent_id:
            parts.append(f"'{parent_id}' in parents")
        response = (
            self.service()
            .files()
            .list(
                q=" and ".join(parts),
                pageSize=1,
                fields="files(id, name)",
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            .execute()
        )
        files = response.get("files") or []
        return files[0]["id"] if files else None

    def resolve_folder(self, name: Optional[str] = None) -> Optional[str]:
        """Resolve (and create if needed) a folder path by name.

        ``None`` or an empty string means the Drive root, returned as ``None``.
        ``A/B`` creates each missing segment, so uploads can target a nested
        folder without pre-creating it in the Drive UI.
        """
        name = (name if name is not None else self.folder) or ""
        name = name.strip().strip("/")
        if not name:
            return None
        folder_id: Optional[str] = None
        for part in [p for p in name.split("/") if p]:
            folder_id = self.ensure_folder(part, folder_id)
        return folder_id

    def list_files(
        self,
        folder_name: Optional[str] = None,
        folder_id: Optional[str] = None,
        page_size: int = 25,
        page_token: Optional[str] = None,
        query: Optional[str] = None,
        folders_only: bool = False,
    ) -> Dict[str, Any]:
        """List files in a folder (default: the configured folder).

        ``folder_name`` accepts nested paths (``A/B``) and is resolved by lookup
        only. When it does not exist the result has ``folder_found: False`` so
        the caller can tell "empty folder" apart from "wrong path". ``query`` is
        a raw Drive query term joined with ``and``; with a query and no folder,
        the search runs across the whole Drive.
        """
        parts: List[str] = []
        target = folder_id
        if target is None:
            # With a raw query and no explicit folder, search all of Drive.
            name = folder_name if folder_name is not None else (
                None if query else self.folder
            )
            if name:
                target = self.find_folder_path(str(name))
                if target is None:
                    return {
                        "files": [],
                        "nextPageToken": None,
                        "folder_found": False,
                    }
        if target:
            parts.append(f"'{target}' in parents")
        if folders_only:
            parts.append(f"mimeType = '{FOLDER_MIME}'")
        parts.append("trashed = false")
        if query:
            parts.append(query)

        params: Dict[str, Any] = {
            "q": " and ".join(parts),
            "pageSize": max(1, min(int(page_size), 1000)),
            "fields": f"nextPageToken, files({_FILE_FIELDS})",
            "orderBy": "folder, name",
            "supportsAllDrives": True,
            "includeItemsFromAllDrives": True,
        }
        if page_token:
            params["pageToken"] = page_token
        result = self.service().files().list(**params).execute()
        result.setdefault("folder_found", True)
        return result

    def upload_file(
        self,
        path: Union[str, Path],
        folder_id: Optional[str] = None,
        name: Optional[str] = None,
        mime_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Upload one local file, updating a same-named file in place.

        Re-running an upload does not create duplicates: a file with the same
        name in the same Drive folder has its content replaced. Returns the
        file metadata (``id, name, size, webViewLink``).
        """
        from googleapiclient.http import MediaFileUpload

        local = Path(path).expanduser()
        if not local.is_file():
            raise GoogleDriveError(f"Not a file: {local}")
        filename = name or local.name
        mime_type = mime_type or mimetypes.guess_type(local.name)[0]
        media = MediaFileUpload(
            str(local),
            mimetype=mime_type or "application/octet-stream",
            resumable=local.stat().st_size > 5 * 1024 * 1024,
        )
        existing_id = self.find_file(filename, folder_id)
        files = self.service().files()
        if existing_id:
            result = (
                files.update(
                    fileId=existing_id,
                    body={"name": filename},
                    media_body=media,
                    fields=_FILE_FIELDS,
                    supportsAllDrives=True,
                )
                .execute()
            )
            action = "Updated"
        else:
            body: Dict[str, Any] = {"name": filename}
            if folder_id:
                body["parents"] = [folder_id]
            result = (
                files.create(
                    body=body,
                    media_body=media,
                    fields=_FILE_FIELDS,
                    supportsAllDrives=True,
                )
                .execute()
            )
            action = "Uploaded"
        logger.info(
            "%s %s to Google Drive as %s (%s)", action, local,
            result.get("name"), result.get("id"),
        )
        return result

    def upload_directory(
        self,
        local_dir: Union[str, Path],
        folder_name: Optional[str] = None,
        skip_suffixes: tuple[str, ...] = (".tmp", ".part"),
    ) -> Dict[str, List[Any]]:
        """Mirror a local directory tree into a Drive folder.

        Creates sub-folders as needed, skips transient files, updates files that
        already exist under the same name (so repeated runs do not duplicate the
        library), and keeps going on per-file errors so one bad file does not
        abort a whole backup. Returns ``{"uploaded": [...], "errors": [...]}``.
        """
        root = Path(local_dir).expanduser()
        if not root.is_dir():
            raise GoogleDriveError(f"Not a directory: {root}")

        folder_name = (folder_name if folder_name is not None else self.folder) or ""
        base_id = self.resolve_folder(folder_name)
        uploaded: List[Dict[str, Any]] = []
        errors: List[tuple[str, str]] = []
        folder_ids: Dict[Path, Optional[str]] = {root: base_id}

        for current, dirnames, filenames in os.walk(root):
            current_path = Path(current)
            dirnames.sort()
            filenames.sort()
            parent_id = folder_ids.get(current_path)
            if parent_id is None and current_path != root:
                # Ensure the chain even if os.walk skipped a level (defensive).
                parent_id = self._ensure_tree(
                    current_path.relative_to(root).parts, base_id, folder_ids, root
                )
            for dirname in dirnames:
                child = current_path / dirname
                folder_ids[child] = self.ensure_folder(dirname, parent_id)
            for filename in filenames:
                file_path = current_path / filename
                if file_path.suffix.lower() in skip_suffixes:
                    continue
                try:
                    uploaded.append(self.upload_file(file_path, parent_id))
                except Exception as e:
                    logger.error("Upload failed for %s: %s", file_path, e)
                    errors.append((str(file_path), str(e)))
        return {"uploaded": uploaded, "errors": errors}

    def _ensure_tree(
        self,
        parts: tuple[str, ...],
        base_id: Optional[str],
        folder_ids: Dict[Path, Optional[str]],
        root: Path,
    ) -> Optional[str]:
        """Create a nested folder chain, caching ids for ``os.walk`` paths."""
        parent_id = base_id
        seen = root
        for part in parts:
            seen = seen / part
            folder_id = folder_ids.get(seen)
            if folder_id is None and seen not in folder_ids:
                folder_id = self.ensure_folder(part, parent_id)
                folder_ids[seen] = folder_id
            parent_id = folder_id if folder_id is not None else parent_id
        return parent_id
