"""LinkedIn integration: OIDC member profile and Share on LinkedIn posts.

Token-only flow (no OAuth redirect): the member access token is generated in
the LinkedIn Developer Portal (OAuth 2.0 tools → Create token) with the scopes
``openid profile email w_member_social``, pasted into the CLI and stored in the
app-managed ``linkedin_token`` block of ``config/config.yaml``. Standard
self-serve apps receive no refresh token; tokens live ~60 days and are
regenerated in the portal.

The module is lazy: importing it and constructing :class:`LinkedInClient` make
no network calls and do not import ``requests`` until a LinkedIn operation runs.
``LINKEDIN_ACCESS_TOKEN`` overrides the stored token for one-off runs.
"""

import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Union

import yaml

from . import paths
from .config import update_section

logger = logging.getLogger(__name__)

TOKEN_SECTION = "linkedin_token"
API_BASE = "https://api.linkedin.com"
USERINFO_URL = f"{API_BASE}/v2/userinfo"
POSTS_URL = f"{API_BASE}/rest/posts"
DEFAULT_SCOPES = ["openid", "profile", "email", "w_member_social"]
# Versioned REST APIs require a LinkedIn-Version header (YYYYMM). Override via
# `linkedin.version` once LinkedIn retires this one.
DEFAULT_VERSION = "202601"
MAX_POST_LENGTH = 3000
_VALID_VISIBILITY = ("PUBLIC", "CONNECTIONS")


class LinkedInError(RuntimeError):
    """Raised for LinkedIn API/authorization failures with a readable message."""


class LinkedInTokenStore:
    """Member access token stored in the managed ``linkedin_token`` block."""

    KEEP = ("access_token", "account", "sub", "email", "scopes", "obtained_at")

    def __init__(
        self,
        config_path: Union[str, Path],
        section: str = TOKEN_SECTION,
        error_cls: type[Exception] = LinkedInError,
    ):
        self.path = paths.resolve(config_path)
        self.section = section
        self.error_cls = error_cls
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


class LinkedInClient:
    """LinkedIn member profile + posting API wrapper with token persistence."""

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        config_path: Optional[Path] = None,
        proxy: Optional[str] = None,
    ):
        config = dict(config or {})
        self.config = config
        self.token_store = LinkedInTokenStore(
            config_path or paths.DEFAULT_CONFIG_FILE
        )
        self.proxy = proxy or None
        scopes = config.get("scopes") or DEFAULT_SCOPES
        if isinstance(scopes, str):
            scopes = [scopes]
        if not isinstance(scopes, (list, tuple)) or not all(
            isinstance(scope, str) and scope for scope in scopes
        ):
            raise ValueError("config 'linkedin.scopes' must be a list of strings")
        self.scopes = list(scopes)
        self.version = str(config.get("version") or DEFAULT_VERSION)

    # ===== Status =====

    def _token(self) -> str:
        env_token = os.environ.get("LINKEDIN_ACCESS_TOKEN", "").strip()
        if env_token:
            return env_token
        return str(self.token_store.load().get("access_token") or "")

    def is_authorized(self) -> bool:
        return bool(self._token())

    def status(self) -> Dict[str, Any]:
        """Return the local auth state (no network calls)."""
        data = self.token_store.load()
        return {
            "authorized": self.is_authorized(),
            "account": data.get("account"),
            "sub": data.get("sub"),
            "email": data.get("email"),
            "scopes": data.get("scopes") or self.scopes,
            "obtained_at": data.get("obtained_at"),
            "version": self.version,
            "config_file": str(self.token_store.path),
        }

    # ===== HTTP =====

    def _session(self) -> Any:
        import requests

        session = requests.Session()
        session.trust_env = False
        if self.proxy:
            session.proxies = {"http": self.proxy, "https": self.proxy}
        return session

    def _request(
        self,
        method: str,
        url: str,
        token: str,
        scopes: Optional[list[str]] = None,
        **kwargs: Any,
    ) -> Any:
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Restli-Protocol-Version": "2.0.0",
            "LinkedIn-Version": self.version,
        }
        headers.update(kwargs.pop("headers", {}) or {})
        try:
            with self._session() as session:
                response = session.request(
                    method, url, headers=headers, timeout=30, **kwargs
                )
        except Exception as e:
            raise LinkedInError(f"LinkedIn request failed: {e}") from e

        if response.status_code == 401:
            raise LinkedInError(
                "LinkedIn access token is missing or expired — regenerate it in "
                "Developer Portal → OAuth 2.0 tools and run LinkedIn → Set access token"
            )
        if response.status_code == 403:
            needed = ", ".join(scopes or self.scopes)
            raise LinkedInError(
                "LinkedIn token lacks the required scope/product permission "
                f"({needed}); regenerate the token with the needed scopes and "
                "make sure the matching product is added to the app"
            )
        if response.status_code >= 400:
            detail = response.text[:300].strip()
            raise LinkedInError(
                f"LinkedIn API error (HTTP {response.status_code}): {detail}"
            )
        return response

    def _userinfo(self, token: str) -> Dict[str, Any]:
        response = self._request("GET", USERINFO_URL, token=token)
        data = response.json()
        if not isinstance(data, dict):
            raise LinkedInError("Unexpected LinkedIn userinfo response")
        return data

    # ===== Token / profile =====

    def set_token(self, token: str) -> Dict[str, Any]:
        """Validate a pasted access token with userinfo and save it."""
        token = (token or "").strip()
        if not token:
            raise LinkedInError("Empty LinkedIn access token")
        data = self._userinfo(token)
        record = {
            "access_token": token,
            "account": data.get("name") or "",
            "sub": data.get("sub") or "",
            "email": data.get("email") or "",
            "scopes": list(self.scopes),
            "obtained_at": datetime.now().isoformat(timespec="seconds"),
        }
        self.token_store.save(record)
        logger.info(
            "LinkedIn access token stored (sub=%s account=%s)",
            record["sub"] or "?",
            record["account"] or "?",
        )
        return data

    def profile(self) -> Dict[str, Any]:
        """Return the authorized member's OIDC profile (network call)."""
        token = self._token()
        if not token:
            raise LinkedInError(
                "LinkedIn is not authorized — run LinkedIn → Set access token"
            )
        return self._userinfo(token)

    def logout(self) -> None:
        """Clear the stored LinkedIn access token."""
        self.token_store.clear()

    # ===== Posts =====

    def post_text(self, text: str, visibility: str = "PUBLIC") -> Dict[str, Any]:
        """Publish a text post on behalf of the authorized member."""
        body_text = (text or "").strip()
        if not body_text:
            raise LinkedInError("Post text is empty")
        if len(body_text) > MAX_POST_LENGTH:
            raise LinkedInError(
                f"Post text is {len(body_text)} characters; LinkedIn allows at "
                f"most {MAX_POST_LENGTH}"
            )
        visibility = str(visibility or "PUBLIC").upper()
        if visibility not in _VALID_VISIBILITY:
            raise LinkedInError(
                "visibility must be PUBLIC or CONNECTIONS"
            )

        token = self._token()
        if not token:
            raise LinkedInError(
                "LinkedIn is not authorized — run LinkedIn → Set access token"
            )
        data = self.token_store.load()
        sub = data.get("sub") or ""
        if not sub:
            sub = str(self._userinfo(token).get("sub") or "")
            if not sub:
                raise LinkedInError("LinkedIn profile has no sub identifier")
            data["sub"] = sub
            if data.get("access_token"):
                self.token_store.save(data)

        payload = {
            "author": f"urn:li:person:{sub}",
            "commentary": body_text,
            "visibility": visibility,
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": [],
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
        }
        response = self._request(
            "POST",
            POSTS_URL,
            token=token,
            scopes=["w_member_social"],
            json=payload,
            headers={"Content-Type": "application/json"},
        )
        post_id = (
            response.headers.get("x-restli-id")
            or response.headers.get("X-RestLi-Id")
            or ""
        )
        url = (
            f"https://www.linkedin.com/feed/update/{post_id}/"
            if post_id else None
        )
        logger.info("Published LinkedIn post %s", post_id or "?")
        return {"id": post_id, "url": url, "visibility": visibility}
