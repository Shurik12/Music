"""Xiaoheihe (小黑盒) integration backed by the external ``xiaoheihe-cli``.

Why wrap the CLI and not its MCP server or raw HTTP API:

* the upstream project (https://github.com/AaronZ345/xiaoheihe-cli) owns the
  browser/QR login, session storage, request signing, media upload and
  read-back verification; reimplementing the HTTP contract here would be
  brittle;
* its MCP server is a tool-calling interface for AI assistants and adds a
  protocol/server layer without any capability the CLI lacks;
* its JSON CLI mode (``xiaoheihe-cli -f json …``) returns a stable envelope
  (``{"ok": true, "data": …}`` or ``{"ok": false, "error": {...}}``) and fits
  the same external-tool pattern as :mod:`src.biliup`.

The module is lazy: no subprocess or network call happens at import or
construction time.  The Xiaoheihe session (cookies) is stored project-locally
under ``config/xiaoheihe/session.json`` by default (mode 0700 dir / 0600 file,
gitignored) via ``XHH_OPERATOR_HOME``; override with ``xiaoheihe.session_home``.

Configuration lives in ``config/config.yaml`` under ``xiaoheihe:``:

* ``binary`` (default ``xiaoheihe-cli``) — path or command name of the CLI;
* ``session_home`` (default ``config/xiaoheihe``) — runtime directory passed
  as ``XHH_OPERATOR_HOME`` (contains ``session.json``);
* ``timeout`` (default 120) — timeout in seconds for regular commands;
* ``login_timeout`` (default 300) — interactive login wait (1..600);
* ``proxy`` — resolved by ``main._resolve_proxy`` like the other services and
  exported to the subprocess through ``HTTPS_PROXY``/``HTTP_PROXY``/``ALL_PROXY``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Union

from . import paths

logger = logging.getLogger(__name__)

DEFAULT_BINARY = "xiaoheihe-cli"
DEFAULT_TIMEOUT = 120
DEFAULT_LOGIN_TIMEOUT = 300
IDENTIFIER_RE = re.compile(r"[A-Za-z0-9_-]{1,80}")

ERROR_HINTS = {
    "auth": "run Xiaoheihe → Log in",
    "captcha": "open Xiaoheihe → Log in and complete verification in the browser",
    "rate_limit": "rate limited — wait before retrying",
    "network": "check the network/proxy connection",
}


class XiaoheiheError(RuntimeError):
    """Raised for xiaoheihe-cli failures (CLI exit or API error envelope)."""

    def __init__(
        self,
        message: str,
        code: Optional[str] = None,
        exit_code: Optional[int] = None,
    ):
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code


def _parse_json_output(text: str) -> Any:
    """Parse the CLI's single JSON document, tolerating leading noise."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    return json.loads(line)
                except json.JSONDecodeError:
                    continue
    return None


def _error_from_payload(payload: Any) -> tuple[Optional[str], Optional[str]]:
    if not isinstance(payload, dict):
        return None, None
    error = payload.get("error")
    if not isinstance(error, dict):
        return None, None
    code = error.get("code")
    message = error.get("message")
    return (
        str(code) if code is not None else None,
        str(message) if message is not None else None,
    )


def _tail(text: Optional[str], limit: int = 500) -> str:
    return (text or "").strip()[-limit:]


class XiaoheiheClient:
    """Thin wrapper around ``xiaoheihe-cli -f json``."""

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
        if not self.binary:
            raise ValueError("config 'xiaoheihe.binary' is empty")

        home = config.get("session_home")
        self.session_home = (
            paths.resolve(str(home).strip())
            if home not in (None, "")
            else paths.XIAOHEIHE_SESSION_HOME
        )

        timeout_value = config.get("timeout")
        if timeout_value is None:
            timeout_value = DEFAULT_TIMEOUT
        try:
            self.timeout = int(timeout_value)
        except (TypeError, ValueError) as e:
            raise ValueError("config 'xiaoheihe.timeout' must be an integer") from e
        if self.timeout <= 0:
            raise ValueError("config 'xiaoheihe.timeout' must be positive")

        login_timeout_value = config.get("login_timeout")
        if login_timeout_value is None:
            login_timeout_value = DEFAULT_LOGIN_TIMEOUT
        try:
            self.login_timeout = int(login_timeout_value)
        except (TypeError, ValueError) as e:
            raise ValueError("config 'xiaoheihe.login_timeout' must be an integer") from e
        if not 1 <= self.login_timeout <= 600:
            raise ValueError("config 'xiaoheihe.login_timeout' must be between 1 and 600")

    # ===== Binary / session state =====

    @property
    def session_file(self) -> Path:
        return self.session_home / "session.json"

    def _binary_path(self) -> str:
        binary = self.binary
        expanded = Path(binary).expanduser()
        if expanded.is_absolute():
            if expanded.is_file():
                return str(expanded)
            raise XiaoheiheError(f"xiaoheihe-cli binary not found: {expanded}")
        if "/" in binary or "\\" in binary:
            candidate = paths.resolve(binary)
            if candidate.is_file():
                return str(candidate)
            raise XiaoheiheError(f"xiaoheihe-cli binary not found: {candidate}")
        found = shutil.which(binary)
        if found:
            return found
        raise XiaoheiheError(
            "xiaoheihe-cli not found in PATH — install it with "
            "`uv tool install git+https://github.com/AaronZ345/xiaoheihe-cli.git` "
            "(then run `xiaoheihe-cli doctor`), or set `xiaoheihe.binary` in "
            "config/config.yaml"
        )

    @property
    def binary_found(self) -> bool:
        try:
            self._binary_path()
            return True
        except XiaoheiheError:
            return False

    @property
    def configured(self) -> bool:
        return self.binary_found

    def _session_meta(self) -> Dict[str, Any]:
        """Read non-secret session metadata (user id, cookie count)."""
        if not self.session_file.is_file():
            return {}
        try:
            raw = json.loads(self.session_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        cookies = raw.get("cookies")
        return {
            "user_id": raw.get("user_id"),
            "cookie_count": len(cookies) if isinstance(cookies, list) else 0,
        }

    def is_authorized(self) -> bool:
        """Local-only check: is a saved Xiaoheihe session present?"""
        meta = self._session_meta()
        return bool(meta.get("user_id") and meta.get("cookie_count", 0) > 0)

    def status(self) -> Dict[str, Any]:
        """Return local binary/session state (no subprocess or network calls)."""
        meta = self._session_meta()
        return {
            "configured": self.configured,
            "binary": self.binary,
            "binary_found": self.binary_found,
            "session_home": str(self.session_home),
            "session_file": str(self.session_file),
            "authorized": self.is_authorized(),
            "user_id": meta.get("user_id"),
            "proxy": self.proxy,
            "timeout": self.timeout,
            "login_timeout": self.login_timeout,
        }

    # ===== Subprocess helpers =====

    def _env(self) -> Dict[str, str]:
        env = os.environ.copy()
        env["XHH_OPERATOR_HOME"] = str(self.session_home)
        proxy_keys = (
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "http_proxy",
            "https_proxy",
            "all_proxy",
        )
        if self.proxy:
            for key in proxy_keys:
                env[key] = self.proxy
        else:
            for key in proxy_keys:
                env.pop(key, None)
        return env

    def _command(self, args: Iterable[str]) -> List[str]:
        return [self._binary_path(), "-f", "json", *[str(a) for a in args]]

    def _raise_failure(
        self,
        args: Iterable[str],
        *,
        payload: Any,
        stdout: str = "",
        stderr: str = "",
        returncode: Optional[int] = None,
    ) -> None:
        code, message = _error_from_payload(payload)
        if not message:
            detail = _tail(stderr) or _tail(stdout)
            message = detail or (
                f"xiaoheihe-cli exited with status {returncode}"
                if returncode is not None
                else "xiaoheihe-cli returned an invalid response"
            )
        hint = ERROR_HINTS.get(code or "")
        if hint:
            message = f"{message} ({hint})"
        command = " ".join(list(args)[:2])
        raise XiaoheiheError(
            f"Xiaoheihe {command} failed: {message}",
            code=code,
            exit_code=returncode,
        )

    def _run_json(
        self,
        args: List[str],
        *,
        timeout: Optional[float] = None,
    ) -> Any:
        cmd = self._command(args)
        logger.info("Running xiaoheihe-cli command: %s", " ".join(args[:2]))
        try:
            result = subprocess.run(
                cmd,
                cwd=str(paths.PROJECT_ROOT),
                env=self._env(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout or self.timeout,
            )
        except FileNotFoundError as e:
            raise XiaoheiheError(f"xiaoheihe-cli binary not found: {self.binary}") from e
        except subprocess.TimeoutExpired as e:
            raise XiaoheiheError(
                f"xiaoheihe-cli {args[0]} timed out after "
                f"{timeout or self.timeout:g}s"
            ) from e
        except OSError as e:
            raise XiaoheiheError(f"Failed to run xiaoheihe-cli: {e}") from e

        payload = _parse_json_output(result.stdout or "")
        if result.returncode == 0 and isinstance(payload, dict) and payload.get("ok") is True:
            return payload.get("data")
        if payload is None and result.returncode == 0:
            raise XiaoheiheError(
                f"xiaoheihe-cli returned invalid JSON: {_tail(result.stdout) or '(empty)'}"
            )
        self._raise_failure(
            args,
            payload=payload,
            stdout=result.stdout or "",
            stderr=result.stderr or "",
            returncode=result.returncode,
        )

    # ===== Login / logout =====

    def login(
        self,
        method: str = "browser",
        *,
        browser: Optional[str] = None,
        cookie_file: Optional[Union[str, Path]] = None,
        timeout: Optional[int] = None,
        qr_file: Optional[Union[str, Path]] = None,
    ) -> Dict[str, Any]:
        """Log in via browser, QR code or an imported cookie file.

        Browser and QR progress is printed by the upstream CLI on stderr; its
        final JSON result is parsed and returned.
        """
        method = (method or "browser").strip().lower()
        if timeout is None:
            timeout = self.login_timeout
        timeout = int(timeout)
        if not 1 <= timeout <= 600:
            raise XiaoheiheError("Login timeout must be between 1 and 600 seconds")

        if method in ("browser", "web"):
            args = ["login", "--browser"]
            if browser and str(browser).strip().lower() not in ("auto", "default"):
                args.append(str(browser).strip())
            args += ["--timeout", str(timeout)]
        elif method in ("qr", "qrcode"):
            args = ["login", "--timeout", str(timeout)]
            if qr_file is not None:
                args.append(f"--qr-file={paths.resolve(qr_file)}")
        elif method in ("cookie", "cookie-file"):
            if cookie_file in (None, ""):
                raise XiaoheiheError("A cookie file path is required")
            cookie_path = paths.resolve(str(cookie_file).strip())
            if not cookie_path.is_file():
                raise XiaoheiheError(f"Cookie file not found: {cookie_path}")
            args = ["login", f"--cookie-file={cookie_path}"]
        else:
            raise XiaoheiheError(
                "Login method must be 'browser', 'qr' or 'cookie'"
            )

        cmd = self._command(args)
        logger.info("Running interactive xiaoheihe-cli %s login", method)
        sys.stdout.flush()
        sys.stderr.flush()
        try:
            result = subprocess.run(
                cmd,
                cwd=str(paths.PROJECT_ROOT),
                env=self._env(),
                stdout=subprocess.PIPE,
                stderr=None,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout + 60,
            )
        except FileNotFoundError as e:
            raise XiaoheiheError(f"xiaoheihe-cli binary not found: {self.binary}") from e
        except subprocess.TimeoutExpired as e:
            raise XiaoheiheError(
                f"xiaoheihe-cli login timed out after {timeout + 60}s"
            ) from e
        except OSError as e:
            raise XiaoheiheError(f"Failed to run xiaoheihe-cli login: {e}") from e

        payload = _parse_json_output(result.stdout or "")
        if result.returncode == 0 and isinstance(payload, dict) and payload.get("ok") is True:
            logger.info("Xiaoheihe login succeeded (%s)", method)
            return payload.get("data") or {}
        self._raise_failure(
            args,
            payload=payload,
            stdout=result.stdout or "",
            returncode=result.returncode,
        )

    def logout(self) -> Dict[str, Any]:
        """Delete the locally stored Xiaoheihe session (no server revoke)."""
        if self.binary_found:
            data = self._run_json(["logout"])
        else:
            # The upstream logout is a local file delete; allow cleanup even
            # when the CLI was uninstalled.
            try:
                self.session_file.unlink()
            except FileNotFoundError:
                pass
            except OSError as e:
                raise XiaoheiheError(
                    f"Cannot remove Xiaoheihe session {self.session_file}: {e}"
                ) from e
            data = {"authenticated": False, "local_session_deleted": True}
        logger.info("Xiaoheihe local session deleted")
        return data if isinstance(data, dict) else {"authenticated": False}

    def auth_status(self, offline: bool = False) -> Dict[str, Any]:
        """Check session status; online verification unless ``offline``."""
        args = ["auth", "status"]
        if offline:
            args.append("--offline")
        data = self._run_json(args, timeout=min(self.timeout, 60))
        return data if isinstance(data, dict) else {}

    # ===== Personal games & reviews =====

    @staticmethod
    def _paging(offset: int, limit: int) -> tuple[int, int]:
        try:
            offset = int(offset)
            limit = int(limit)
        except (TypeError, ValueError) as e:
            raise XiaoheiheError("offset/limit must be integers") from e
        if offset < 0 or not 1 <= limit <= 100:
            raise XiaoheiheError("offset must be >= 0 and limit between 1 and 100")
        return offset, limit

    @staticmethod
    def _identifier(value: Any, label: str = "id") -> str:
        text = str(value or "").strip()
        if not IDENTIFIER_RE.fullmatch(text):
            raise XiaoheiheError(
                f"Invalid {label}: expected letters, digits, '_' or '-' (max 80)"
            )
        return text

    def games(
        self, *, offset: int = 0, limit: int = 20, query: str = ""
    ) -> Dict[str, Any]:
        offset, limit = self._paging(offset, limit)
        args = ["games", "--offset", str(offset), "--limit", str(limit)]
        if query and str(query).strip():
            args.append(f"--query={str(query).strip()}")
        data = self._run_json(args)
        return data if isinstance(data, dict) else {"result": data}

    def reviews(
        self,
        *,
        platform: str = "steam",
        offset: int = 0,
        limit: int = 20,
        summary: bool = False,
    ) -> Dict[str, Any]:
        offset, limit = self._paging(offset, limit)
        platform = str(platform or "steam").strip() or "steam"
        args = [
            "review", "list",
            f"--platform={platform}",
            "--offset", str(offset),
            "--limit", str(limit),
        ]
        if summary:
            args.append("--summary")
        data = self._run_json(args)
        return data if isinstance(data, dict) else {"items": data}

    def review(self, appid: Any) -> Dict[str, Any]:
        appid = self._identifier(appid, "appid")
        data = self._run_json(["review", "get", appid])
        return data if isinstance(data, dict) else {"exists": False, "appid": appid}

    def write_review(
        self,
        appid: Any,
        *,
        score: Optional[int] = None,
        content: Optional[str] = None,
        edit: bool = False,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        appid = self._identifier(appid, "appid")
        if score is not None:
            try:
                score = int(score)
            except (TypeError, ValueError) as e:
                raise XiaoheiheError("Score must be an integer from 1 to 5") from e
            if not 1 <= score <= 5:
                raise XiaoheiheError("Score must be an integer from 1 to 5")
        if content is not None:
            content = str(content)
            if not content.strip():
                raise XiaoheiheError("Review text cannot be empty")
        if edit:
            if score is None and content is None:
                raise XiaoheiheError("Edit needs a score or text")
            args = ["review", "edit", appid]
        else:
            if score is None or content is None:
                raise XiaoheiheError("Create needs both a score and text")
            args = ["review", "create", appid]
        if score is not None:
            args.append(f"--score={score}")
        if content is not None:
            args.append(f"--text={content}")
        if dry_run:
            args.append("--dry-run")
        data = self._run_json(args)
        return data if isinstance(data, dict) else {"result": data}

    def delete_review(self, appid: Any, *, dry_run: bool = False) -> Dict[str, Any]:
        appid = self._identifier(appid, "appid")
        args = ["review", "delete", appid]
        if dry_run:
            args.append("--dry-run")
        data = self._run_json(args)
        return data if isinstance(data, dict) else {"result": data}

    # ===== Community feed / profile / search =====

    def feed(self, *, offset: int = 0, limit: int = 20) -> Dict[str, Any]:
        offset, limit = self._paging(offset, limit)
        data = self._run_json(["feed", "--offset", str(offset), "--limit", str(limit)])
        return data if isinstance(data, dict) else {"result": data}

    def profile(self, *, limit: int = 10) -> Dict[str, Any]:
        try:
            limit = int(limit)
        except (TypeError, ValueError) as e:
            raise XiaoheiheError("limit must be an integer") from e
        if not 1 <= limit <= 100:
            raise XiaoheiheError("limit must be between 1 and 100")
        data = self._run_json(["profile", "--limit", str(limit)])
        return data if isinstance(data, dict) else {"user": {}, "posts": []}

    def search(
        self,
        keyword: str,
        *,
        kind: str = "post",
        offset: int = 0,
        limit: int = 20,
    ) -> Dict[str, Any]:
        keyword = str(keyword or "").strip()
        if not keyword:
            raise XiaoheiheError("Search keyword cannot be empty")
        kind = str(kind or "post").strip().lower()
        if kind not in ("post", "game", "topic", "user"):
            raise XiaoheiheError("Search kind must be post, game, topic or user")
        offset, limit = self._paging(offset, limit)
        args = [
            "search",
            f"--type={kind}",
            "--offset", str(offset),
            "--limit", str(limit),
            "--", keyword,
        ]
        data = self._run_json(args)
        return data if isinstance(data, dict) else {"result": data}

    # ===== Posts & comments =====

    def post(self, post_id: Any, *, offset: int = 0, limit: int = 20) -> Dict[str, Any]:
        post_id = self._identifier(post_id, "post id")
        offset, limit = self._paging(offset, limit)
        data = self._run_json(
            ["post", "get", post_id, "--offset", str(offset), "--limit", str(limit)]
        )
        return data if isinstance(data, dict) else {"result": data}

    def comments(
        self,
        post_id: Any,
        *,
        sort: str = "hot",
        offset: int = 0,
        limit: int = 20,
    ) -> Dict[str, Any]:
        post_id = self._identifier(post_id, "post id")
        offset, limit = self._paging(offset, limit)
        sort = str(sort or "hot").strip().lower()
        if sort not in ("hot", "oldest", "latest"):
            raise XiaoheiheError("Comment sort must be hot, oldest or latest")
        data = self._run_json(
            [
                "comment", "list", post_id,
                f"--sort={sort}",
                "--offset", str(offset),
                "--limit", str(limit),
            ]
        )
        return data if isinstance(data, dict) else {"result": data}

    def posts(self, *, offset: int = 0, limit: int = 20) -> Dict[str, Any]:
        offset, limit = self._paging(offset, limit)
        data = self._run_json(
            ["post", "list", "--offset", str(offset), "--limit", str(limit)]
        )
        return data if isinstance(data, dict) else {"result": data}

    def _media_paths(self, images: Iterable[Union[str, Path]]) -> List[str]:
        result: List[str] = []
        for raw in images or ():
            path = paths.resolve(Path(str(raw)).expanduser())
            if not path.is_file():
                raise XiaoheiheError(f"Image file not found: {path}")
            result.append(str(path))
        return result

    def comment(
        self,
        post_id: Any,
        text: str,
        *,
        reply_id: Optional[str] = None,
        root_id: Optional[str] = None,
        target_text: Optional[str] = None,
        images: Iterable[Union[str, Path]] = (),
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        post_id = self._identifier(post_id, "post id")
        text = str(text or "")
        media = self._media_paths(images)
        if not text.strip() and not media:
            raise XiaoheiheError("Comment text or at least one image is required")

        is_reply = False
        if target_text is not None:
            if reply_id is not None or root_id is not None:
                raise XiaoheiheError(
                    "target_text cannot be combined with explicit reply_id/root_id"
                )
            target_text = str(target_text).strip()
            if not target_text:
                raise XiaoheiheError("Target comment text cannot be empty")
            is_reply = True
        elif reply_id is not None or root_id is not None:
            if reply_id is None or root_id is None:
                raise XiaoheiheError("A reply needs both reply_id and root_id")
            reply_id = self._identifier(reply_id, "reply_id")
            root_id = self._identifier(root_id, "root_id")
            is_reply = True

        args = ["comment", "reply" if is_reply else "create", post_id]
        args.append(f"--text={text}")
        if target_text is not None:
            args.append(f"--target-text={target_text}")
        if reply_id is not None:
            args.append(f"--reply-id={reply_id}")
            args.append(f"--root-id={root_id}")
        for image in media:
            args.append(f"--image={image}")
        if dry_run:
            args.append("--dry-run")
        data = self._run_json(args)
        return data if isinstance(data, dict) else {"result": data}

    # ===== Publishing posts =====

    def write_post(
        self,
        title: str,
        content: Optional[str] = None,
        *,
        post_kind: str = "article",
        tag: Optional[int] = None,
        images: Iterable[Union[str, Path]] = (),
        communities: Iterable[str] = (),
        hashtags: Iterable[str] = (),
        publish: bool = False,
        dry_run: bool = False,
        content_file: Optional[Union[str, Path]] = None,
        post_id: Any = None,
    ) -> Dict[str, Any]:
        title = str(title or "").strip()
        if not title:
            raise XiaoheiheError("Post title cannot be empty")
        post_kind = str(post_kind or "article").strip().lower()
        if post_kind not in ("article", "image_text"):
            raise XiaoheiheError("Post kind must be 'article' or 'image_text'")
        if content_file is not None and content is not None:
            raise XiaoheiheError("Give either content or content_file, not both")
        file_path: Optional[Path] = None
        if content_file is not None:
            file_path = paths.resolve(str(content_file).strip())
            if not file_path.is_file():
                raise XiaoheiheError(f"Content file not found: {file_path}")
        media = self._media_paths(images)
        if not (content and str(content).strip()) and file_path is None and not media:
            raise XiaoheiheError(
                "Post content (text, file) or at least one image is required"
            )
        if tag is not None:
            try:
                tag = int(tag)
            except (TypeError, ValueError) as e:
                raise XiaoheiheError("Tag must be an integer") from e
            if tag <= 0:
                raise XiaoheiheError("Tag must be positive")

        if post_id is not None:
            post_id = self._identifier(post_id, "post id")
            args = ["post", "edit", post_id]
        else:
            args = ["post", "create"]
        args.append(f"--title={title}")
        args.append(f"--kind={post_kind}")
        if tag is not None:
            args.append(f"--tag={tag}")
        if file_path is not None:
            args.append(f"--file={file_path}")
        elif content is not None:
            args.append(f"--text={content}")
        for image in media:
            args.append(f"--image={image}")
        for community in communities or ():
            name = str(community).strip()
            if name:
                args.append(f"--community={name}")
        for hashtag in hashtags or ():
            name = str(hashtag).strip()
            if name:
                args.append(f"--hashtag={name}")
        if publish:
            args.append("--publish")
        if dry_run:
            args.append("--dry-run")
        data = self._run_json(args, timeout=max(self.timeout, 180))
        return data if isinstance(data, dict) else {"result": data}

    def delete_post(
        self,
        post_id: Any,
        *,
        dry_run: bool = False,
        draft: bool = False,
    ) -> Dict[str, Any]:
        post_id = self._identifier(post_id, "post id")
        args = ["post", "delete", post_id]
        if draft:
            args.append("--draft")
        if dry_run:
            args.append("--dry-run")
        data = self._run_json(args)
        return data if isinstance(data, dict) else {"result": data}
