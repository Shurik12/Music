"""Bilibili channel management backed by the ``biliup`` CLI + web stats API.

This is the practical personal-channel integration: it does not require a
Bilibili Open Platform developer application.  Authentication is done once
with an English browser-confirmation login implemented here. It uses the same
Bilibili TV-app flow as ``biliup login`` and writes a biliup-compatible cookie
file shared by all commands. The upstream ``biliup login`` command remains
available as a fallback for SMS/password/QR methods (its interactive prompts
are Chinese).

Configuration lives in ``config/config.yaml`` under ``biliup:``:

* ``binary`` (default ``biliup``) — path or command name of the biliup CLI;
* ``cookies`` (default ``config/biliup_cookies.json``) — biliup-compatible
  cookie file written by the browser login (relative paths are anchored to
  the repo root);
* ``default_tid`` / ``default_copyright`` / ``submit`` — upload defaults;
* ``reply_delay_seconds`` (default 6) — pause between consecutive comment
  replies when replying in one session;
* ``timeout`` (default 30) — timeout for the small stats web requests;
* ``proxy`` — resolved by ``main._resolve_proxy`` like the other services.

Uploads, edits, video lists and replies are delegated to the ``biliup`` CLI
(``upload``, ``edit``, ``user videos`` / legacy ``list``, ``reply``).
Comment listing and channel/video statistics use the lightweight public
Bilibili web endpoints (``/x/v2/reply``, ``/x/web-interface/nav``,
``/x/relation/stat``, ``/x/web-interface/view``) with the same cookie file,
which avoids depending on the discontinued ``bilibili-api-python`` package.

The module is lazy: no subprocess or network call happens at import or
construction time.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union
from urllib.parse import urlencode

import requests

from . import paths

logger = logging.getLogger(__name__)

DEFAULT_BINARY = "biliup"
DEFAULT_TID = 21
DEFAULT_COPYRIGHT = 1
DEFAULT_SUBMIT = "app"
DEFAULT_REPLY_DELAY = 6
MAX_TITLE_LEN = 80
MAX_DESC_LEN = 250
MAX_TAG_LEN = 200
WEB_API_BASE = "https://api.bilibili.com"
RETRYABLE_STATUSES = {429, 500, 502, 503, 504}
BVID_RE = re.compile(r"BV[0-9A-Za-z]+")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

# Public BiliTV app constants from upstream biliup (not user credentials).
TV_APPKEY = "4409e2ce8ffd12b8"
TV_APPSEC = "59b43e04ad6965f34319062b478f83dd"
TV_QR_AUTH_URL = "https://passport.bilibili.com/x/passport-tv-login/qrcode/auth_code"
TV_QR_POLL_URL = "https://passport.bilibili.com/x/passport-tv-login/qrcode/poll"
QR_LOGIN_TIMEOUT = 180
QR_POLL_INTERVAL = 2.0


class BiliupError(RuntimeError):
    """Raised for biliup CLI or Bilibili web API failures."""

    def __init__(self, message: str, code: Optional[int] = None):
        super().__init__(message)
        self.code = code


def _normalize_bvid(value: Any) -> str:
    text = str(value or "").strip()
    match = BVID_RE.search(text)
    if not match:
        raise BiliupError(f"Invalid Bilibili video id (expected BV…): {value!r}")
    return match.group(0)


def _parse_tags(tags: Optional[Union[str, List[str]]]) -> List[str]:
    if tags is None:
        return []
    items = tags.split(",") if isinstance(tags, str) else list(tags)
    return [str(t).strip().lstrip("#").strip() for t in items if str(t).strip()]


def _format_ts(value: Any) -> str:
    try:
        ts = int(value)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


class BiliupClient:
    """Thin wrapper around the biliup CLI plus Bilibili web stats endpoints."""

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        config_path: Optional[Path] = None,
        proxy: Optional[str] = None,
    ):
        config = dict(config or {})
        self.config = config
        self.config_path = paths.resolve(config_path or paths.DEFAULT_CONFIG_FILE)
        self.proxy = proxy or None

        self.binary = str(config.get("binary") or DEFAULT_BINARY).strip()
        cookies = config.get("cookies")
        self.cookie_file = (
            paths.resolve(str(cookies).strip())
            if cookies not in (None, "")
            else paths.BILIUP_COOKIE_FILE
        )

        tid_value = config.get("default_tid")
        if tid_value is None:
            tid_value = DEFAULT_TID
        try:
            self.default_tid = int(tid_value)
        except (TypeError, ValueError) as e:
            raise ValueError("config 'biliup.default_tid' must be an integer") from e
        if self.default_tid <= 0:
            raise ValueError("config 'biliup.default_tid' must be positive")

        copyright_value = config.get("default_copyright")
        if copyright_value is None:
            copyright_value = DEFAULT_COPYRIGHT
        try:
            self.default_copyright = int(copyright_value)
        except (TypeError, ValueError) as e:
            raise ValueError(
                "config 'biliup.default_copyright' must be 1 or 2"
            ) from e
        if self.default_copyright not in (1, 2):
            raise ValueError("config 'biliup.default_copyright' must be 1 or 2")

        submit = str(config.get("submit") or DEFAULT_SUBMIT).lower()
        if submit not in ("app", "web"):
            raise ValueError("config 'biliup.submit' must be 'app' or 'web'")
        self.submit = submit

        delay_value = config.get("reply_delay_seconds")
        if delay_value is None:
            delay_value = DEFAULT_REPLY_DELAY
        try:
            self.reply_delay = float(delay_value)
        except (TypeError, ValueError) as e:
            raise ValueError(
                "config 'biliup.reply_delay_seconds' must be a number"
            ) from e
        if self.reply_delay < 0:
            raise ValueError("config 'biliup.reply_delay_seconds' must be >= 0")

        timeout_value = config.get("timeout")
        if timeout_value is None:
            timeout_value = 30
        try:
            self.timeout = int(timeout_value)
        except (TypeError, ValueError) as e:
            raise ValueError("config 'biliup.timeout' must be an integer") from e
        if self.timeout <= 0:
            raise ValueError("config 'biliup.timeout' must be positive")

        self._http = self._build_session()

    def _build_session(self) -> requests.Session:
        session = requests.Session()
        session.trust_env = False
        if self.proxy:
            session.proxies = {"http": self.proxy, "https": self.proxy}
        session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
                ),
                "Referer": "https://www.bilibili.com/",
                "Accept": "application/json, text/plain, */*",
            }
        )
        return session

    # ===== Binary / credential state =====

    def _binary_path(self) -> str:
        binary = self.binary
        if not binary:
            raise BiliupError("config 'biliup.binary' is empty")
        expanded = Path(binary).expanduser()
        if expanded.is_absolute():
            if expanded.is_file():
                return str(expanded)
            raise BiliupError(f"biliup binary not found: {expanded}")
        if "/" in binary or "\\" in binary:
            candidate = paths.resolve(binary)
            if candidate.is_file():
                return str(candidate)
            raise BiliupError(f"biliup binary not found: {candidate}")
        found = shutil.which(binary)
        if found:
            return found
        raise BiliupError(
            "biliup CLI not found in PATH — install it from "
            "https://github.com/biliup/biliup/releases (linux binary "
            "biliupR-v*-x86_64-linux.tar.xz), run `npm i -g @biliup/cli`, "
            "or set `biliup.binary` in config/config.yaml"
        )

    @property
    def binary_found(self) -> bool:
        try:
            self._binary_path()
            return True
        except BiliupError:
            return False

    @property
    def configured(self) -> bool:
        return self.binary_found

    def _read_cookie_data(self) -> Dict[str, Any]:
        if not self.cookie_file.is_file():
            raise BiliupError(
                "Bilibili is not logged in — run Bilibili Channel → Log in "
                "(browser link)"
            )
        try:
            data = json.loads(self.cookie_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise BiliupError(
                f"Cannot read biliup cookie file {self.cookie_file}: {e}"
            ) from e
        if not isinstance(data, dict):
            raise BiliupError(f"Unexpected biliup cookie file: {self.cookie_file}")
        return data

    def _write_cookie_file(self, data: Dict[str, Any]) -> None:
        """Atomically write the biliup login JSON with mode 0600."""
        self.cookie_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cookie_file.with_name(self.cookie_file.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        tmp.replace(self.cookie_file)

    def _normalize_credential_platform(self) -> None:
        """Rewrite unsupported cookie ``platform`` values before invoking biliup.

        Our TV-app login issues BiliTV tokens, but some login flows/tools write
        other platform labels (for example ``"Web"``). biliup rejects those
        with ``未知平台`` during token validation/refresh, so normalize them to
        ``BiliTV`` while preserving the rest of the credential file.
        """
        if not self.cookie_file.is_file():
            return
        data = self._read_cookie_data()
        platform = data.get("platform")
        if platform in (None, "", "BiliTV", "Android"):
            return
        data["platform"] = "BiliTV"
        self._write_cookie_file(data)
        logger.info(
            "Normalized biliup cookie platform %r -> 'BiliTV' in %s",
            platform,
            self.cookie_file,
        )

    def _require_token_info(self) -> None:
        """Require an OAuth token for biliup commands that validate credentials.

        Imported cookie files can contain valid ``SESSDATA`` / ``bili_jct``
        web cookies but an empty ``token_info``; biliup then fails later with
        a cryptic ``credential validation failed with Bilibili code -400``.
        Fail early with an actionable message instead.
        """
        if not self.cookie_file.is_file():
            return
        data = self._read_cookie_data()
        token_info = data.get("token_info")
        if isinstance(token_info, dict) and token_info.get("access_token"):
            return
        raise BiliupError(
            "Bilibili login token is missing (token_info is empty) — run "
            "Bilibili Channel → Log in (browser link) to refresh it"
        )

    def _cookies(self) -> Dict[str, str]:
        data = self._read_cookie_data()
        raw = data.get("cookies")
        if raw is None:
            raw = (data.get("cookie_info") or {}).get("cookies") \
                if isinstance(data.get("cookie_info"), dict) else None
        result: Dict[str, str] = {}
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    name = item.get("name")
                    value = item.get("value")
                    if name and value is not None:
                        result[str(name)] = str(value)
        elif isinstance(raw, dict):
            for name, value in raw.items():
                if value is not None:
                    result[str(name)] = str(value)
        if not result:
            raise BiliupError(
                f"biliup cookie file has no cookies: {self.cookie_file}"
            )
        return result

    def _uid(self) -> Optional[int]:
        try:
            token_info = self._read_cookie_data().get("token_info") or {}
            mid = token_info.get("mid") if isinstance(token_info, dict) else None
            return int(mid) if mid else None
        except (BiliupError, TypeError, ValueError):
            return None

    def is_authorized(self) -> bool:
        try:
            cookies = self._cookies()
        except BiliupError:
            return False
        return bool(cookies.get("SESSDATA"))

    def status(self) -> Dict[str, Any]:
        """Return local binary/cookie state (no subprocess or network calls)."""
        uid = self._uid()
        return {
            "configured": self.configured,
            "authorized": self.is_authorized(),
            "binary": self.binary,
            "binary_found": self.binary_found,
            "cookie_file": str(self.cookie_file),
            "uid": uid,
            "default_tid": self.default_tid,
            "default_copyright": self.default_copyright,
            "submit": self.submit,
            "reply_delay_seconds": self.reply_delay,
            "proxy": self.proxy,
        }

    # ===== biliup subprocess helpers =====

    def _command(self, args: List[str]) -> List[str]:
        cmd = [self._binary_path()]
        if self.proxy:
            cmd += ["-p", self.proxy]
        cmd += ["-u", str(self.cookie_file)]
        cmd += list(args)
        return cmd

    # biliup subcommands that call login_by_cookies() and validate the OAuth token.
    AUTH_COMMANDS = frozenset(
        {"upload", "edit", "append", "show", "comments", "reply", "renew", "list"}
    )

    def _run(
        self,
        args: List[str],
        *,
        capture: bool = False,
        timeout: Optional[float] = None,
    ) -> str:
        self._normalize_credential_platform()
        if args and args[0] in self.AUTH_COMMANDS:
            self._require_token_info()
        cmd = self._command(args)
        logger.info("Running biliup command: %s", " ".join(cmd[:6] + ["…"] if len(cmd) > 6 else cmd))
        try:
            result = subprocess.run(
                cmd,
                cwd=str(paths.PROJECT_ROOT),
                capture_output=capture,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except FileNotFoundError as e:
            raise BiliupError(
                f"biliup binary not found: {self.binary}"
            ) from e
        except subprocess.TimeoutExpired as e:
            raise BiliupError(f"biliup command timed out: {args[:1]}") from e
        except OSError as e:
            raise BiliupError(f"Failed to run biliup: {e}") from e
        if result.returncode != 0:
            detail = ""
            if capture:
                detail = (result.stderr or result.stdout or "").strip()
            if detail:
                detail = detail[-2000:]
                if (
                    "credential validation failed" in detail
                    or "credential refresh failed" in detail
                ):
                    detail += (
                        "\nBilibili login token is invalid or expired — run "
                        "Bilibili Channel → Log in (browser link)."
                    )
            raise BiliupError(
                f"biliup {args[0]} failed (exit {result.returncode})"
                + (f": {detail}" if detail else "")
            )
        if capture:
            return result.stdout or ""
        return ""

    def _ensure_logged_in(self) -> None:
        if not self.is_authorized():
            raise BiliupError(
                "Bilibili is not logged in — run Bilibili Channel → Log in "
                "(browser link)"
            )

    # ===== Login / logout =====

    @staticmethod
    def _app_signed(
        values: Dict[str, Any], appkey: str, appsec: str
    ) -> Dict[str, str]:
        form = {k: str(v) for k, v in values.items()}
        form["ts"] = str(int(time.time()))
        query = urlencode(sorted((k, str(v)) for k, v in form.items()))
        form["sign"] = hashlib.md5((query + appsec).encode("utf-8")).hexdigest()
        return form

    @classmethod
    def _tv_signed(cls, values: Dict[str, Any]) -> Dict[str, str]:
        return cls._app_signed(values, TV_APPKEY, TV_APPSEC)

    def _tv_post(self, url: str, form: Dict[str, str]) -> Dict[str, Any]:
        try:
            response = self._http.post(url, data=form, timeout=self.timeout)
        except requests.RequestException as e:
            raise BiliupError(f"Unable to reach Bilibili login endpoint: {e}") from e
        try:
            payload = response.json()
        except ValueError as e:
            raise BiliupError(
                f"Bilibili login endpoint returned invalid JSON "
                f"(HTTP {response.status_code})"
            ) from e
        if not isinstance(payload, dict):
            raise BiliupError("Bilibili login endpoint returned an invalid response")
        return payload

    def _save_login_info(
        self, data: Dict[str, Any], platform: str = "BiliTV"
    ) -> None:
        cookie_info = data.get("cookie_info")
        if not isinstance(cookie_info, dict) or not cookie_info.get("cookies"):
            raise BiliupError("Bilibili login response contained no cookies")
        token_info = data.get("token_info")
        if not isinstance(token_info, dict) or not token_info.get("access_token"):
            token_info = {
                "access_token": data.get("access_token") or "",
                "refresh_token": data.get("refresh_token") or "",
                "expires_in": int(data.get("expires_in") or 0),
                "mid": int(data.get("mid") or 0),
            }
        if not token_info.get("access_token"):
            raise BiliupError("Bilibili login response contained no access token")
        sso = data.get("sso")
        login_info = {
            "cookie_info": cookie_info,
            "sso": sso if isinstance(sso, list) else [],
            "token_info": {
                "access_token": token_info.get("access_token") or "",
                "expires_in": int(token_info.get("expires_in") or 0),
                "mid": int(token_info.get("mid") or 0),
                "refresh_token": token_info.get("refresh_token") or "",
            },
            "platform": platform,
        }
        self._write_cookie_file(login_info)

    def _start_qr_auth(self) -> tuple[str, str]:
        auth = self._tv_post(
            TV_QR_AUTH_URL,
            self._tv_signed({"appkey": TV_APPKEY, "local_id": "0"}),
        )
        if auth.get("code") != 0:
            raise BiliupError(
                f"Could not start Bilibili login: code {auth.get('code')} "
                f"{auth.get('message') or ''}".strip()
            )
        data = auth.get("data") if isinstance(auth.get("data"), dict) else {}
        qr_url = data.get("url")
        auth_code = data.get("auth_code")
        if not qr_url or not auth_code:
            raise BiliupError("Bilibili login response contained no auth URL")
        return str(qr_url), str(auth_code)

    @staticmethod
    def _notify(
        callback: Optional[Callable[[str], None]], message: str
    ) -> None:
        if callback is not None:
            callback(message)
        else:
            logger.info(message)

    def _poll_qr_login(
        self,
        auth_code: str,
        timeout: float = QR_LOGIN_TIMEOUT,
        waiting_note: str = "Waiting for confirmation in your browser…",
        on_status: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        if waiting_note:
            self._notify(on_status, waiting_note)
        deadline = time.time() + timeout
        scanned_notice = False
        while time.time() < deadline:
            time.sleep(QR_POLL_INTERVAL)
            payload = self._tv_post(
                TV_QR_POLL_URL,
                self._tv_signed(
                    {
                        "appkey": TV_APPKEY,
                        "auth_code": auth_code,
                        "local_id": "0",
                    }
                ),
            )
            code = payload.get("code")
            if code == 0:
                data = payload.get("data")
                if not isinstance(data, dict):
                    raise BiliupError("Bilibili login response contained no data")
                self._save_login_info(data)
                logger.info("Bilibili login succeeded; cookie file written")
                return self.status()
            if code == 86038:
                raise BiliupError("Bilibili login link expired — run Log in again")
            if code == 86090:
                if not scanned_notice:
                    self._notify(
                        on_status,
                        "Confirmation pending — confirm the login in your browser…",
                    )
                    scanned_notice = True
                continue
            if code == 86039:
                continue
            raise BiliupError(
                f"Bilibili login failed: code {code} "
                f"{payload.get('message') or ''}".strip()
            )
        raise BiliupError("Bilibili login timed out — run Log in again")

    def login_with_browser_link(
        self, on_status: Optional[Callable[[str], None]] = None
    ) -> Dict[str, Any]:
        """Open Bilibili's TV-app confirmation page in a desktop browser."""
        import webbrowser

        # The URL is the same h5 auth page biliup opens for "browser login":
        # when opened in a browser with an existing bilibili.com session, the
        # page lets you confirm the login without scanning a QR on a phone.
        qr_url, auth_code = self._start_qr_auth()
        self._notify(on_status, "Bilibili login")
        self._notify(
            on_status,
            "Opening the Bilibili confirmation page in your browser:\n"
            f"  {qr_url}\n"
            "Confirm the login in the browser window, then return here.",
        )
        try:
            webbrowser.open(qr_url)
        except (webbrowser.Error, OSError) as e:
            logger.warning("Could not open browser automatically: %s", e)
        return self._poll_qr_login(
            auth_code,
            waiting_note="Waiting for confirmation in the browser…",
            on_status=on_status,
        )

    def login(
        self, on_status: Optional[Callable[[str], None]] = None
    ) -> Dict[str, Any]:
        """Open the browser confirmation link and wait for the login."""
        return self.login_with_browser_link(on_status=on_status)

    def renew(self) -> None:
        """Refresh the stored login with ``biliup renew``."""
        self._ensure_logged_in()
        self._run(["renew"])

    def logout(self) -> None:
        """Delete the local biliup cookie file (no server-side revoke)."""
        try:
            self.cookie_file.unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            raise BiliupError(f"Cannot remove cookie file {self.cookie_file}: {e}") from e
        logger.info("biliup cookie file removed: %s", self.cookie_file)

    # ===== Upload / edit =====

    def upload_video(
        self,
        path: Union[str, Path],
        title: str,
        description: str = "",
        tags: Optional[Union[str, List[str]]] = None,
        tid: Optional[int] = None,
        cover: Optional[Union[str, Path]] = None,
        copyright: Optional[int] = None,
        source: str = "",
        no_reprint: int = 0,
        submit: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Upload a video through ``biliup upload`` (interactive progress)."""
        self._ensure_logged_in()
        local = paths.resolve(Path(path).expanduser())
        if not local.is_file():
            raise BiliupError(f"Not a file: {local}")
        title = str(title or "").strip()
        if not title:
            raise BiliupError("A video title is required")
        if len(title) > MAX_TITLE_LEN:
            raise BiliupError(
                f"Title is too long ({len(title)} chars; max {MAX_TITLE_LEN})"
            )
        description = str(description or "")
        if len(description) > MAX_DESC_LEN:
            raise BiliupError(
                f"Description is too long ({len(description)} chars; "
                f"max {MAX_DESC_LEN})"
            )
        tag_list = _parse_tags(tags)
        if not tag_list:
            raise BiliupError("At least one tag is required")
        tag_text = ",".join(tag_list)
        if len(tag_text) > MAX_TAG_LEN:
            raise BiliupError(
                f"Tags are too long ({len(tag_text)} chars; max {MAX_TAG_LEN})"
            )
        try:
            tid = int(tid if tid is not None else self.default_tid)
        except (TypeError, ValueError) as e:
            raise BiliupError("Partition ID (tid) must be an integer") from e
        if tid <= 0:
            raise BiliupError("Partition ID (tid) must be positive")
        try:
            copyright = int(
                copyright if copyright is not None else self.default_copyright
            )
        except (TypeError, ValueError) as e:
            raise BiliupError("copyright must be 1 or 2") from e
        if copyright not in (1, 2):
            raise BiliupError("copyright must be 1 (original) or 2 (repost)")
        if copyright == 2 and not str(source or "").strip():
            raise BiliupError("Reposted videos (copyright=2) require a source")
        submit = str(submit or self.submit).lower()
        if submit not in ("app", "web"):
            raise BiliupError("submit must be 'app' or 'web'")

        args = [
            "upload",
            "--title", title,
            "--desc", description,
            "--tag", tag_text,
            "--tid", str(tid),
            "--copyright", str(copyright),
            "--no-reprint", str(int(no_reprint)),
            "--submit", submit,
        ]
        cover_path = paths.resolve(Path(cover).expanduser()) if cover else None
        if cover_path is not None:
            if not cover_path.is_file():
                raise BiliupError(f"Cover file not found: {cover_path}")
            args += ["--cover", str(cover_path)]
        if copyright == 2:
            args += ["--source", str(source).strip()]
        args.append(str(local))
        self._run(args)
        logger.info("biliup upload finished: %s (%s)", title, local.name)
        return {
            "title": title,
            "path": str(local),
            "tid": tid,
            "cover": str(cover_path) if cover_path is not None else "",
            "submit": submit,
        }

    def update_video(
        self,
        video_id: str,
        title: Optional[str] = None,
        description: Optional[str] = None,
        tags: Optional[Union[str, List[str]]] = None,
        tid: Optional[int] = None,
        cover: Optional[Union[str, Path]] = None,
        copyright: Optional[int] = None,
        source: Optional[str] = None,
        no_reprint: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Edit metadata via ``biliup edit`` (only supplied fields change)."""
        self._ensure_logged_in()
        bvid = _normalize_bvid(video_id)
        args = ["edit", bvid]
        changes: List[str] = []
        if title is not None:
            title = str(title).strip()
            if not title:
                raise BiliupError("Title cannot be empty")
            if len(title) > MAX_TITLE_LEN:
                raise BiliupError(
                    f"Title is too long ({len(title)} chars; max {MAX_TITLE_LEN})"
                )
            args += ["--title", title]
            changes.append("title")
        if description is not None:
            description = str(description)
            if len(description) > MAX_DESC_LEN:
                raise BiliupError(
                    f"Description is too long ({len(description)} chars; "
                    f"max {MAX_DESC_LEN})"
                )
            args += ["--desc", description]
            changes.append("desc")
        if tags is not None:
            tag_text = ",".join(_parse_tags(tags))
            if len(tag_text) > MAX_TAG_LEN:
                raise BiliupError(
                    f"Tags are too long ({len(tag_text)} chars; max {MAX_TAG_LEN})"
                )
            args += ["--tag", tag_text]
            changes.append("tag")
        if tid is not None:
            try:
                tid = int(tid)
            except (TypeError, ValueError) as e:
                raise BiliupError("Partition ID (tid) must be an integer") from e
            if tid <= 0:
                raise BiliupError("Partition ID (tid) must be positive")
            args += ["--tid", str(tid)]
            changes.append("tid")
        if cover is not None:
            cover_text = str(cover)
            if cover_text.startswith(("http://", "https://")):
                cover_arg = cover_text
            else:
                cover_path = paths.resolve(Path(cover_text).expanduser())
                if not cover_path.is_file():
                    raise BiliupError(f"Cover file not found: {cover_path}")
                cover_arg = str(cover_path)
            args += ["--cover", cover_arg]
            changes.append("cover")
        if copyright is not None:
            try:
                copyright = int(copyright)
            except (TypeError, ValueError) as e:
                raise BiliupError("copyright must be 1 or 2") from e
            if copyright not in (1, 2):
                raise BiliupError("copyright must be 1 or 2")
            args += ["--copyright", str(copyright)]
            changes.append("copyright")
        if source is not None:
            args += ["--source", str(source).strip()]
            changes.append("source")
        if no_reprint is not None:
            if int(no_reprint) not in (0, 1):
                raise BiliupError("no_reprint must be 0 or 1")
            args += ["--no-reprint", str(int(no_reprint))]
            changes.append("no_reprint")
        if not changes:
            raise BiliupError("Nothing to update")
        out = self._run(args, capture=True, timeout=120)
        logger.info("biliup edit finished: %s (%s)", bvid, ", ".join(changes))
        return {"video_id": bvid, "changed": changes, "output": out.strip()}

    # ===== List / show / comments =====

    def list_videos(
        self,
        from_page: int = 1,
        max_pages: Optional[int] = None,
        status: Optional[str] = None,
    ) -> List[Dict[str, str]]:
        """List uploaded videos via ``biliup user videos --json``.

        Older biliup builds lack the ``user videos`` subcommand; fall back to
        the legacy ``biliup list`` TSV output in that case.
        """
        self._ensure_logged_in()
        status = (status or "").lower()
        if status not in ("", "all"):
            raise BiliupError(
                "status filtering is not supported by 'biliup user videos'"
            )
        uid = self._uid()
        if not uid:
            raise BiliupError("Could not determine Bilibili UID from cookie file")
        try:
            return self._list_videos_json(uid, from_page, max_pages)
        except BiliupError as e:
            if "unrecognized subcommand" not in str(e).lower():
                raise
            logger.info("biliup user videos unsupported; using legacy biliup list")
            return self._list_videos_legacy(from_page, max_pages, status)

    def _list_videos_json(
        self,
        uid: int,
        from_page: int,
        max_pages: Optional[int],
    ) -> List[Dict[str, str]]:
        page = max(1, int(from_page))
        pages_left = max(1, int(max_pages)) if max_pages is not None else None
        videos: List[Dict[str, str]] = []
        while True:
            args = [
                "user", "videos", str(uid),
                "--order", "pubdate",
                "--page", str(page),
                "--json",
            ]
            out = self._run(args, capture=True, timeout=180)
            raw = ANSI_RE.sub("", out).strip()
            if not raw.startswith("{"):
                match = re.search(r"\{.*\}", raw, re.S)
                if match:
                    raw = match.group(0)
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError as e:
                raise BiliupError(
                    f"biliup user videos returned invalid JSON: {e}"
                ) from e
            if not isinstance(payload, dict) or not payload.get("success", True):
                error = payload.get("error") if isinstance(payload, dict) else None
                message = (
                    error.get("message") if isinstance(error, dict) else error
                )
                raise BiliupError(
                    f"biliup user videos failed: {message or 'unknown error'}"
                )
            data = payload.get("data")
            if not isinstance(data, dict):
                raise BiliupError("biliup user videos returned no data")
            items = data.get("items") or []
            for item in items:
                if not isinstance(item, dict):
                    continue
                bvid = str(item.get("bvid") or "").strip()
                if not BVID_RE.search(bvid):
                    continue
                videos.append(
                    {
                        "video_id": bvid,
                        "title": str(item.get("title") or "").strip(),
                        "state_desc": "",
                    }
                )
            if pages_left is not None:
                pages_left -= 1
                if pages_left <= 0:
                    break
            total = data.get("total")
            page_size = data.get("page_size")
            if not items:
                break
            if isinstance(page_size, int) and len(items) < page_size:
                break
            if (
                isinstance(total, int)
                and isinstance(page_size, int)
                and page * page_size >= total
            ):
                break
            page += 1
            time.sleep(1.0)
        return videos

    def _list_videos_legacy(
        self,
        from_page: int,
        max_pages: Optional[int],
        status: str,
    ) -> List[Dict[str, str]]:
        args = ["list", "--from-page", str(max(1, int(from_page)))]
        if max_pages is not None:
            args += ["--max-pages", str(max(1, int(max_pages)))]
        if status == "pubed":
            args.append("--pubed")
        elif status == "is_pubing":
            args.append("--is-pubing")
        elif status == "not_pubed":
            args.append("--not-pubed")
        out = self._run(args, capture=True, timeout=180)
        text = ANSI_RE.sub("", out)
        videos: List[Dict[str, str]] = []
        for line in text.splitlines():
            line = line.rstrip("\r\n")
            if not line.strip():
                continue
            if "\t" in line:
                parts = line.split("\t", 2)
                if len(parts) == 3 and BVID_RE.search(parts[0]):
                    videos.append(
                        {
                            "video_id": parts[0].strip(),
                            "title": parts[1].strip(),
                            "state_desc": parts[2].strip(),
                        }
                    )
                    continue
            match = BVID_RE.search(line)
            if match:
                rest = line[match.end():].strip()
                videos.append(
                    {
                        "video_id": match.group(0),
                        "title": rest,
                        "state_desc": "",
                    }
                )
        return videos

    def show_video(self, video_id: str) -> Dict[str, Any]:
        """Return the JSON payload from ``biliup show <BV…>``."""
        self._ensure_logged_in()
        bvid = _normalize_bvid(video_id)
        out = self._run(["show", bvid], capture=True, timeout=120)
        raw = out.strip()
        if not raw.startswith("{"):
            match = re.search(r"\{.*\}", raw, re.S)
            if match:
                raw = match.group(0)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise BiliupError(f"biliup show returned invalid JSON: {e}") from e
        return data if isinstance(data, dict) else {"data": data}

    def comments(
        self,
        video_id: str,
        sort: int = 0,
        page: int = 1,
        page_size: int = 20,
    ) -> List[Dict[str, Any]]:
        """Fetch public video comments via `/x/v2/reply` (no login required)."""
        bvid = _normalize_bvid(video_id)
        info = self.video_info(bvid)
        try:
            aid = int(info.get("aid"))
        except (TypeError, ValueError) as e:
            raise BiliupError(f"Video not found: {bvid}") from e
        data = self._web_get(
            "/x/v2/reply",
            params={
                "type": 1,
                "oid": aid,
                "sort": 2 if int(sort) == 2 else 0,
                "pn": max(1, int(page)),
                "ps": max(1, int(page_size)),
            },
        )
        replies = data.get("replies") if isinstance(data, dict) else None
        if not isinstance(replies, list):
            return []
        comments: List[Dict[str, Any]] = []
        for reply in replies:
            if not isinstance(reply, dict):
                continue
            rpid = reply.get("rpid")
            try:
                rpid_int = int(rpid)
            except (TypeError, ValueError):
                continue
            member = reply.get("member")
            content = reply.get("content")
            uname = (
                str(member.get("uname") or "").strip()
                if isinstance(member, dict)
                else ""
            )
            message = (
                str(content.get("message") or "").strip()
                if isinstance(content, dict)
                else ""
            )
            comments.append(
                {"rpid": rpid_int, "uname": uname, "message": message}
            )
        return comments

    def reply(
        self,
        video_id: str,
        rpid: int,
        message: str,
        execute: bool = False,
    ) -> str:
        """Reply to a comment via ``biliup reply`` (dry-run unless execute)."""
        self._ensure_logged_in()
        bvid = _normalize_bvid(video_id)
        message = str(message or "").strip()
        if not message:
            raise BiliupError("Reply message cannot be empty")
        args = ["reply", bvid, str(int(rpid)), message]
        if execute:
            args.append("--execute")
        return self._run(args, capture=True, timeout=60).strip()

    # ===== Web API stats / profile =====

    def _web_get(
        self,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        authenticated: bool = False,
    ) -> Any:
        url = path if path.startswith("http") else WEB_API_BASE + path
        headers: Dict[str, str] = {}
        if authenticated or self.cookie_file.is_file():
            try:
                cookies = self._cookies()
            except BiliupError:
                if authenticated:
                    raise
                cookies = {}
            if cookies:
                headers["Cookie"] = "; ".join(
                    f"{name}={value}" for name, value in cookies.items()
                )
        delay = 1.0
        response: Optional[requests.Response] = None
        for attempt in range(1, 4):
            try:
                response = self._http.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=self.timeout,
                )
            except requests.RequestException as e:
                if attempt < 3:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise BiliupError(f"Unable to reach Bilibili: {e}") from e
            if response.status_code in RETRYABLE_STATUSES and attempt < 3:
                time.sleep(delay)
                delay *= 2
                continue
            break
        if response is None:
            raise BiliupError("Unable to reach Bilibili")
        if response.status_code >= 400:
            raise BiliupError(
                f"Bilibili returned HTTP {response.status_code}"
            )
        try:
            payload = response.json()
        except ValueError as e:
            raise BiliupError(
                f"Bilibili returned invalid JSON (HTTP {response.status_code})"
            ) from e
        if not isinstance(payload, dict):
            raise BiliupError("Bilibili returned an invalid response")
        code = payload.get("code")
        if code not in (0, None):
            message = payload.get("message") or "request failed"
            hint = ""
            if code == -101:
                hint = " — login expired, run Bilibili Channel → Log in"
            elif code in (-352, -412):
                hint = " — risk control, wait and avoid rapid requests"
            elif code == -509:
                hint = " — rate limited, try again later"
            raise BiliupError(f"Bilibili API error {code}: {message}{hint}")
        return payload.get("data")

    def user_info(self) -> Dict[str, Any]:
        """Current account profile from the authenticated nav endpoint."""
        data = self._web_get("/x/web-interface/nav", authenticated=True)
        return data if isinstance(data, dict) else {}

    def user_stats(self) -> Dict[str, Any]:
        """Follower/following counts for the logged-in account."""
        uid = self._uid()
        if not uid:
            info = self.user_info()
            uid = info.get("mid")
        if not uid:
            raise BiliupError("Could not determine Bilibili UID from cookies")
        data = self._web_get(
            "/x/relation/stat", params={"vmid": int(uid)}
        )
        return data if isinstance(data, dict) else {}

    def video_info(self, video_id: str) -> Dict[str, Any]:
        """Public video details including ``stat`` (views/likes/etc.)."""
        bvid = _normalize_bvid(video_id)
        data = self._web_get("/x/web-interface/view", params={"bvid": bvid})
        if not isinstance(data, dict):
            raise BiliupError(f"Video not found: {bvid}")
        return data

    def video_stats(self, video_id: str) -> Dict[str, Any]:
        info = self.video_info(video_id)
        return info.get("stat") if isinstance(info.get("stat"), dict) else {}

    def recent_video_stats(self, limit: int = 5) -> List[Dict[str, Any]]:
        """Fetch stats for the newest listed videos (best effort per video)."""
        try:
            limit = max(1, min(20, int(limit)))
        except (TypeError, ValueError) as e:
            raise BiliupError("limit must be an integer") from e
        videos = self.list_videos(max_pages=1)
        results: List[Dict[str, Any]] = []
        for index, video in enumerate(videos[:limit]):
            bvid = video.get("video_id") or ""
            entry: Dict[str, Any] = {
                "video_id": bvid,
                "title": video.get("title") or "",
                "state_desc": video.get("state_desc") or "",
            }
            try:
                info = self.video_info(bvid)
                stat = info.get("stat") if isinstance(info.get("stat"), dict) else {}
                entry["title"] = info.get("title") or entry["title"]
                entry["stat"] = stat
                entry["published_at"] = _format_ts(info.get("pubdate"))
            except BiliupError as e:
                entry["error"] = str(e)
            results.append(entry)
            if index < min(limit, len(videos)) - 1:
                time.sleep(0.5)
        return results
