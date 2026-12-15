"""YouTube Data API v3 integration: channel uploads and playlist management.

Configuration lives in ``config/config.yaml``:

* ``youtube`` — user-managed settings (optional ``client_id``/``client_secret``,
  optional default privacy/category, optional scope override, optional
  ``credentials_file``). When the client id/secret are absent the values from
  the ``google_drive`` section are reused, because one OAuth 2.0 client can
  request both Drive and YouTube scopes (the consent screen must list them).
* ``youtube_token`` — an app-managed block with the OAuth token, written
  between marker comments by :class:`YouTubeTokenStore`.

The module is lazy: importing it and constructing :class:`YouTubeChannelClient`
make no network calls and do not import the heavy Google client libraries
until a YouTube operation runs. ``YOUTUBE_CLIENT_ID`` /
``YOUTUBE_CLIENT_SECRET`` override the values from the config file.
"""

import json
import logging
import mimetypes
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Union

from . import paths
from .google_oauth import (
    GoogleTokenStore,
    auth_request,
    proxy_info,
    read_credentials_file,
    revoke_token,
    run_installed_flow,
)

if TYPE_CHECKING:  # heavy Google imports stay out of the module import path
    from google.oauth2.credentials import Credentials

logger = logging.getLogger(__name__)

# `youtube` covers channel management (playlists/metadata); `youtube.upload`
# is the narrower upload scope YouTube expects for videos.insert.
DEFAULT_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
]
DEFAULT_PRIVACY = "private"
DEFAULT_CATEGORY_ID = "22"  # People & Blogs; 10 = Music
TOKEN_SECTION = "youtube_token"
_VALID_PRIVACY = ("private", "unlisted", "public")
_MAX_RETRIES = 4
_THUMBNAIL_MAX_BYTES = 2 * 1024 * 1024
_THUMBNAIL_SUFFIXES = (".jpg", ".jpeg", ".png")
_RETRYABLE_STATUSES = {429, 500, 502, 503, 504}
_RETRYABLE_REASONS = {
    "rateLimitExceeded",
    "backendError",
    "internalError",
    "serviceUnavailable",
    "transientError",
}


class YouTubeChannelError(RuntimeError):
    """Raised for YouTube OAuth/API failures with a user-readable message."""


class YouTubeTokenStore(GoogleTokenStore):
    """OAuth credentials stored in the ``youtube_token`` block of YAML."""

    def __init__(self, config_path: Union[str, Path], section: str = TOKEN_SECTION):
        super().__init__(config_path, section, YouTubeChannelError)


def _parse_api_error(error: Exception) -> tuple[Optional[int], str]:
    """Extract ``(http_status, reason)`` from a googleapiclient error."""
    resp = getattr(error, "resp", None)
    status = getattr(resp, "status", None)
    reason = ""
    content = getattr(error, "content", None)
    if isinstance(content, bytes):
        try:
            payload = json.loads(content.decode("utf-8", errors="replace"))
            errors = (payload.get("error") or {}).get("errors") or []
            if errors and isinstance(errors[0], dict):
                reason = errors[0].get("reason") or errors[0].get("message") or ""
            if not reason:
                reason = (payload.get("error") or {}).get("message") or ""
        except (ValueError, AttributeError):
            reason = ""
    return status, reason


def _is_retryable(error: Exception) -> bool:
    """True for transient YouTube API / transport failures worth retrying."""
    status, reason = _parse_api_error(error)
    if status in _RETRYABLE_STATUSES:
        return True
    if reason in _RETRYABLE_REASONS:
        return True
    # Network errors surface as requests/httplib2 exceptions without a status.
    return status is None and not isinstance(error, YouTubeChannelError)


def _api_error_message(error: Exception) -> str:
    """Translate a googleapiclient ``HttpError`` into an actionable message."""
    status, reason = _parse_api_error(error)
    if reason == "quotaExceeded":
        return (
            "YouTube API daily quota exceeded (the default is 10,000 units/day; "
            "a video upload costs 1600) — retry tomorrow or request more quota "
            "for the project in Google Cloud"
        )
    if reason == "dailyLimitExceeded":
        return (
            "Google API daily limit exceeded for this project — wait until the "
            "limit resets or request a higher quota in Google Cloud"
        )
    if reason == "uploadLimitExceeded":
        return (
            "YouTube channel upload limit reached — this channel cannot upload "
            "more videos today; retry later"
        )
    if reason == "rateLimitExceeded":
        return (
            "YouTube API rate limit exceeded — wait a moment and retry the "
            "operation"
        )
    if status == 401:
        return "YouTube authorization expired — run YouTube Channel → Log in"
    if status == 403 and reason == "insufficientPermissions":
        return (
            "YouTube token lacks the required scope — add the scope on the "
            "OAuth consent screen's Data access page, then log out and log in"
        )
    detail = reason or error
    return f"YouTube API error (HTTP {status}): {detail}" if status else str(detail)


class YouTubeChannelClient:
    """YouTube Data API v3 wrapper with token persistence in ``config.yaml``."""

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        config_path: Optional[Path] = None,
        proxy: Optional[str] = None,
        fallback_config: Optional[Dict[str, Any]] = None,
    ):
        config = dict(config or {})
        fallback = dict(fallback_config or {})
        self.config = config
        self.token_store = YouTubeTokenStore(
            config_path or paths.DEFAULT_CONFIG_FILE
        )
        self.proxy = proxy or None

        client_id = str(
            os.environ.get("YOUTUBE_CLIENT_ID") or config.get("client_id") or ""
        )
        client_secret = str(
            os.environ.get("YOUTUBE_CLIENT_SECRET")
            or config.get("client_secret")
            or ""
        )
        credentials_file = config.get("credentials_file")
        if (not client_id or not client_secret) and credentials_file:
            client_id, client_secret = read_credentials_file(
                paths.resolve(credentials_file), YouTubeChannelError
            )
        # Fall back as a pair to the google_drive OAuth client so we never mix
        # a client_id from one OAuth client with another client's secret.
        if not client_id or not client_secret:
            client_id = str(
                os.environ.get("GOOGLE_DRIVE_CLIENT_ID")
                or fallback.get("client_id")
                or ""
            )
            client_secret = str(
                os.environ.get("GOOGLE_DRIVE_CLIENT_SECRET")
                or fallback.get("client_secret")
                or ""
            )
            fallback_file = fallback.get("credentials_file")
            if (not client_id or not client_secret) and fallback_file:
                client_id, client_secret = read_credentials_file(
                    paths.resolve(fallback_file), YouTubeChannelError
                )
        self.client_id = client_id
        self.client_secret = client_secret

        scopes = config.get("scopes") or DEFAULT_SCOPES
        if isinstance(scopes, str):
            scopes = [scopes]
        if not isinstance(scopes, (list, tuple)) or not all(
            isinstance(scope, str) and scope for scope in scopes
        ):
            raise ValueError("config 'youtube.scopes' must be a list of strings")
        self.scopes = list(scopes)

        privacy = str(config.get("default_privacy") or DEFAULT_PRIVACY).lower()
        if privacy not in _VALID_PRIVACY:
            raise ValueError(
                "config 'youtube.default_privacy' must be private, unlisted or public"
            )
        self.default_privacy = privacy
        self.default_category_id = str(
            config.get("category_id") or DEFAULT_CATEGORY_ID
        )
        self._service = None

    # ===== Status =====

    @property
    def configured(self) -> bool:
        """True when the OAuth client id/secret are known."""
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
            "channel_id": data.get("channel_id"),
            "expiry": data.get("expiry"),
            "scopes": data.get("scopes") or self.scopes,
            "default_privacy": self.default_privacy,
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
        raise YouTubeChannelError(
            "YouTube needs an OAuth client id/secret: set `youtube.client_id`/"
            "`youtube.client_secret`, reuse `google_drive.client_id`/"
            "`google_drive.client_secret`, or set YOUTUBE_CLIENT_ID / "
            "YOUTUBE_CLIENT_SECRET (or `youtube.credentials_file`)"
        )

    def login(self) -> Dict[str, Any]:
        """Run the installed-app OAuth flow in a local browser and persist tokens."""
        self._require_client()
        credentials = run_installed_flow(
            self.client_id,
            self.client_secret,
            self.scopes,
            proxy=self.proxy,
            error_cls=YouTubeChannelError,
        )

        data = json.loads(credentials.to_json())
        account = ""
        channel_id = ""
        try:
            service = self._build_service(credentials)
            info = self._channel_info_with(service)
            snippet = info.get("snippet") or {}
            account = snippet.get("title") or ""
            channel_id = info.get("id") or ""
        except Exception as e:
            logger.warning("Could not read the YouTube channel profile: %s", e)
        data["account"] = account
        data["channel_id"] = channel_id
        self.token_store.save(data)
        self._service = None
        logger.info(
            "YouTube channel authorization stored (channel=%s id=%s)",
            account or "?", channel_id or "?",
        )
        if not data.get("refresh_token"):
            logger.warning(
                "Google did not issue a refresh token; the session will expire "
                "and require logging in again"
            )
        return {
            "account": account,
            "channel_id": channel_id,
            "expiry": data.get("expiry"),
            "refresh_token": bool(data.get("refresh_token")),
        }

    def logout(self) -> None:
        """Revoke the stored token at Google and clear the managed block."""
        data = self.token_store.load()
        token = data.get("refresh_token") or data.get("token")
        if token:
            revoke_token(token, self.proxy)
        self.token_store.clear()
        self._service = None

    # ===== Credentials / service =====

    def _credentials(self) -> "Credentials":
        """Load stored credentials, refreshing them when expired."""
        self._require_client()
        from google.oauth2.credentials import Credentials

        data = self.token_store.load()
        if not data:
            raise YouTubeChannelError(
                "YouTube is not logged in — run YouTube Channel → Log in"
            )
        info = dict(data)
        info.pop("account", None)
        info.pop("channel_id", None)
        scopes = info.get("scopes") or self.scopes
        try:
            credentials = Credentials.from_authorized_user_info(info, scopes)
        except ValueError as e:
            raise YouTubeChannelError(
                f"Stored Google credentials are unusable ({e}); log in again"
            ) from e

        if not credentials.valid:
            if credentials.expired and credentials.refresh_token:
                try:
                    credentials.refresh(auth_request(self.proxy))
                except Exception as e:
                    raise YouTubeChannelError(
                        "Google authorization expired and cannot be refreshed "
                        f"({e}); run YouTube Channel → Log in"
                    ) from e
                refreshed = json.loads(credentials.to_json())
                refreshed["account"] = data.get("account")
                refreshed["channel_id"] = data.get("channel_id")
                self.token_store.save(refreshed)
            else:
                raise YouTubeChannelError(
                    "YouTube authorization is no longer valid — "
                    "run YouTube Channel → Log in"
                )
        return credentials

    def _build_service(self, credentials: "Credentials") -> Any:
        """Build a YouTube Data v3 service bound to the resolved proxy route."""
        import httplib2
        from google_auth_httplib2 import AuthorizedHttp
        from googleapiclient.discovery import build

        http = httplib2.Http(
            proxy_info=proxy_info(self.proxy, YouTubeChannelError)
        )
        return build(
            "youtube",
            "v3",
            http=AuthorizedHttp(credentials, http=http),
            cache_discovery=False,
        )

    def service(self) -> Any:
        """Return a cached YouTube v3 service resource, authenticating lazily."""
        if self._service is None:
            self._service = self._build_service(self._credentials())
        return self._service

    def _execute(self, call: Callable[[], Any]) -> Any:
        """Run an API request with bounded retry/backoff on transient errors."""
        delay = 1.0
        for attempt in range(1, _MAX_RETRIES + 1):
            try:
                return call()
            except YouTubeChannelError:
                raise
            except Exception as e:
                if attempt < _MAX_RETRIES and _is_retryable(e):
                    logger.warning(
                        "Transient YouTube API error (attempt %d/%d): %s; "
                        "retrying in %.0fs",
                        attempt, _MAX_RETRIES, e, delay,
                    )
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise YouTubeChannelError(_api_error_message(e)) from e

    def _channel_info_with(self, service: Any) -> Dict[str, Any]:
        response = (
            service.channels()
            .list(part="snippet,statistics,contentDetails", mine=True)
            .execute()
        )
        items = response.get("items") or []
        if not items:
            raise YouTubeChannelError(
                "No YouTube channel found for this Google account"
            )
        return items[0]

    def channel_info(self) -> Dict[str, Any]:
        """Return the authorized channel's snippet/statistics (network call)."""
        return self._execute(
            lambda: self._channel_info_with(self.service())
        )

    # ===== Validation helpers =====

    @staticmethod
    def _validate_privacy(privacy: str) -> str:
        value = str(privacy or "").lower()
        if value not in _VALID_PRIVACY:
            raise YouTubeChannelError(
                f"Invalid privacy '{privacy}' (use private, unlisted or public)"
            )
        return value

    @staticmethod
    def _validate_thumbnail_path(path: Union[str, Path]) -> Path:
        local = Path(path).expanduser()
        if not local.is_file():
            raise YouTubeChannelError(f"Thumbnail file not found: {local}")
        if local.suffix.lower() not in _THUMBNAIL_SUFFIXES:
            raise YouTubeChannelError(
                f"Unsupported thumbnail format '{local.suffix}' "
                "(use .jpg, .jpeg or .png)"
            )
        size = local.stat().st_size
        if size <= 0:
            raise YouTubeChannelError(f"Thumbnail file is empty: {local}")
        if size > _THUMBNAIL_MAX_BYTES:
            raise YouTubeChannelError(
                f"Thumbnail is {size} bytes; YouTube allows at most 2 MB"
            )
        return local

    # ===== Channel operations =====

    def upload_video(
        self,
        path: Union[str, Path],
        title: str,
        description: str = "",
        tags: Optional[List[str]] = None,
        category_id: Optional[str] = None,
        privacy: Optional[str] = None,
        publish_at: Optional[str] = None,
        thumbnail: Optional[Union[str, Path]] = None,
        playlist_id: Optional[str] = None,
        notify_subscribers: bool = False,
        made_for_kids: bool = False,
        progress: Optional[Callable[[int, int], None]] = None,
    ) -> Dict[str, Any]:
        """Upload a video, optionally setting its thumbnail/playlist.

        Uses a resumable upload (each chunk reports progress through
        ``progress(uploaded_bytes, total_bytes)`` when provided). The thumbnail
        is validated before the upload starts; post-upload failures (thumbnail
        or playlist step) are returned as ``thumbnail_error``/``playlist_error``
        so the uploaded video id is never lost.
        """
        local = Path(path).expanduser()
        if not local.is_file():
            raise YouTubeChannelError(f"Not a file: {local}")
        if not str(title or "").strip():
            raise YouTubeChannelError("A video title is required")
        privacy = self._validate_privacy(privacy or self.default_privacy)
        thumbnail_path = (
            self._validate_thumbnail_path(thumbnail) if thumbnail else None
        )
        status: Dict[str, Any] = {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": bool(made_for_kids),
        }
        if publish_at:
            if privacy != "private":
                raise YouTubeChannelError(
                    "publish_at requires privacy='private' (YouTube schedules "
                    "the switch to public itself)"
                )
            status["publishAt"] = publish_at

        from googleapiclient.http import MediaFileUpload

        mime_type = mimetypes.guess_type(local.name)[0] or "video/*"
        media = MediaFileUpload(
            str(local),
            mimetype=mime_type,
            resumable=True,
            chunksize=8 * 1024 * 1024,
        )
        body = {
            "snippet": {
                "title": title,
                "description": description or "",
                "tags": [t for t in (tags or []) if str(t).strip()],
                "categoryId": str(category_id or self.default_category_id),
            },
            "status": status,
        }
        request = self.service().videos().insert(
            part="snippet,status",
            body=body,
            media_body=media,
            notifySubscribers=bool(notify_subscribers),
        )
        response = None
        retries = 0
        delay = 1.0
        while response is None:
            try:
                chunk_status, response = request.next_chunk()
                retries = 0
                delay = 1.0
            except YouTubeChannelError:
                raise
            except Exception as e:
                retries += 1
                if retries < _MAX_RETRIES and _is_retryable(e):
                    logger.warning(
                        "Transient error during upload (retry %d/%d): %s; "
                        "resuming in %.0fs",
                        retries, _MAX_RETRIES - 1, e, delay,
                    )
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise YouTubeChannelError(_api_error_message(e)) from e
            if chunk_status is not None and progress is not None:
                progress(
                    int(chunk_status.resumable_progress),
                    int(chunk_status.total_size or local.stat().st_size),
                )
        if progress is not None:
            progress(local.stat().st_size, local.stat().st_size)

        video_id = response.get("id")
        snippet = response.get("snippet") or {}
        result: Dict[str, Any] = {
            "id": video_id,
            "title": snippet.get("title", title),
            "channel_id": snippet.get("channelId"),
            "privacy": (response.get("status") or {}).get(
                "privacyStatus", privacy
            ),
            "url": f"https://youtu.be/{video_id}",
            "thumbnail_set": False,
            "playlist_added": False,
        }
        logger.info("Uploaded YouTube video %s (%s)", title, video_id)
        if thumbnail_path:
            try:
                self.set_thumbnail(video_id, thumbnail_path)
                result["thumbnail_set"] = True
            except Exception as e:
                result["thumbnail_error"] = str(e)
                logger.warning(
                    "Video %s uploaded but thumbnail failed: %s", video_id, e
                )
        if playlist_id:
            try:
                self.add_to_playlist(playlist_id, video_id)
                result["playlist_added"] = True
            except Exception as e:
                result["playlist_error"] = str(e)
                logger.warning(
                    "Video %s uploaded but playlist add failed: %s", video_id, e
                )
        return result

    def update_video(
        self,
        video_id: str,
        title: Optional[str] = None,
        description: Optional[str] = None,
        tags: Optional[List[str]] = None,
        category_id: Optional[str] = None,
        privacy: Optional[str] = None,
        made_for_kids: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Update metadata/status of an existing video (fetched then patched)."""
        service = self.service()
        response = self._execute(
            lambda: service.videos()
            .list(part="snippet,status", id=video_id)
            .execute()
        )
        items = response.get("items") or []
        if not items:
            raise YouTubeChannelError(f"Video not found: {video_id}")
        video = items[0]
        snippet = video.setdefault("snippet", {})
        status = video.setdefault("status", {})
        if title is not None:
            snippet["title"] = title
        if description is not None:
            snippet["description"] = description
        if tags is not None:
            snippet["tags"] = [t for t in tags if str(t).strip()]
        if category_id is not None:
            snippet["categoryId"] = str(category_id)
        if privacy is not None:
            status["privacyStatus"] = self._validate_privacy(privacy)
        if made_for_kids is not None:
            status["selfDeclaredMadeForKids"] = bool(made_for_kids)
        updated = self._execute(
            lambda: service.videos()
            .update(part="snippet,status", body=video)
            .execute()
        )
        logger.info("Updated YouTube video %s", video_id)
        return updated

    def set_thumbnail(
        self, video_id: str, path: Union[str, Path]
    ) -> Dict[str, Any]:
        """Set a custom thumbnail (jpg/png, up to 2 MB)."""
        local = self._validate_thumbnail_path(path)
        from googleapiclient.http import MediaFileUpload

        mime_type = mimetypes.guess_type(local.name)[0] or "image/jpeg"
        media = MediaFileUpload(str(local), mimetype=mime_type, resumable=False)
        service = self.service()
        result = self._execute(
            lambda: service.thumbnails()
            .set(videoId=video_id, media_body=media)
            .execute()
        )
        logger.info("Set YouTube thumbnail for %s", video_id)
        return result

    def create_playlist(
        self,
        title: str,
        description: str = "",
        privacy: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a playlist owned by the authorized channel."""
        privacy = self._validate_privacy(privacy or self.default_privacy)
        body = {
            "snippet": {"title": title, "description": description or ""},
            "status": {"privacyStatus": privacy},
        }
        service = self.service()
        result = self._execute(
            lambda: service.playlists()
            .insert(part="snippet,status", body=body)
            .execute()
        )
        logger.info("Created YouTube playlist %s (%s)", title, result.get("id"))
        return result

    def list_playlists(
        self, max_results: int = 50, page_token: Optional[str] = None
    ) -> Dict[str, Any]:
        """List playlists owned by the authorized channel."""
        params: Dict[str, Any] = {
            "part": "snippet,status,contentDetails",
            "mine": True,
            "maxResults": max(1, min(int(max_results), 50)),
        }
        if page_token:
            params["pageToken"] = page_token
        service = self.service()
        return self._execute(
            lambda: service.playlists().list(**params).execute()
        )

    def add_to_playlist(
        self, playlist_id: str, video_id: str
    ) -> Dict[str, Any]:
        """Append a video to a channel playlist."""
        body = {
            "snippet": {
                "playlistId": playlist_id,
                "resourceId": {"kind": "youtube#video", "videoId": video_id},
            }
        }
        service = self.service()
        result = self._execute(
            lambda: service.playlistItems()
            .insert(part="snippet", body=body)
            .execute()
        )
        logger.info("Added video %s to playlist %s", video_id, playlist_id)
        return result

    def list_channel_videos(
        self, max_results: int = 25, page_token: Optional[str] = None
    ) -> Dict[str, Any]:
        """List the newest uploads plus ``next_page_token`` when more exist."""
        info = self.channel_info()
        uploads = (
            (info.get("contentDetails") or {})
            .get("relatedPlaylists", {})
            .get("uploads")
        )
        if not uploads:
            return {"videos": [], "next_page_token": None}
        params: Dict[str, Any] = {
            "part": "snippet,contentDetails",
            "playlistId": uploads,
            "maxResults": max(1, min(int(max_results), 50)),
        }
        if page_token:
            params["pageToken"] = page_token
        service = self.service()
        response = self._execute(
            lambda: service.playlistItems().list(**params).execute()
        )
        videos: List[Dict[str, Any]] = []
        for item in response.get("items") or []:
            snippet = item.get("snippet") or {}
            details = item.get("contentDetails") or {}
            video_id = details.get("videoId") or (
                snippet.get("resourceId") or {}
            ).get("videoId")
            videos.append(
                {
                    "video_id": video_id,
                    "title": snippet.get("title") or "",
                    "published_at": snippet.get("publishedAt") or "",
                }
            )
        return {
            "videos": videos,
            "next_page_token": response.get("nextPageToken"),
        }
