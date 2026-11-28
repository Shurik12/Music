"""System proxy discovery.

The standard ``*_proxy`` environment variables are the primary source (they are
what a shell, a systemd unit or a proxy client such as Nekoray/v2rayN exports).
On a Linux desktop the GNOME proxy settings are used as a fallback for processes
that do not inherit those variables.

Only proxy configuration is read here — no network calls are made.
"""

import os
import shutil
import subprocess
from typing import Optional

# HTTPS proxies first: YouTube traffic is HTTPS and a proxy that works for it
# usually also CONNECTs the API requests. HTTP(S) is preferred over SOCKS so
# ``requests`` (which needs PySocks for SOCKS) works without extra packages.
_ENV_KEYS = (
    "https_proxy",
    "HTTPS_PROXY",
    "http_proxy",
    "HTTP_PROXY",
    "all_proxy",
    "ALL_PROXY",
)

_GSETTINGS_TIMEOUT = 2


def normalize_proxy(value: str) -> Optional[str]:
    """Normalize a proxy URL; ``None`` for an empty value."""
    url = value.strip()
    if not url:
        return None
    if "://" not in url:
        url = "http://" + url
    # requests/urllib3 understand socks4/socks5 only; ``socks://`` is used by
    # some clients (e.g. a v2rayN ``all_proxy``) and is a SOCKS5 alias.
    if url.startswith("socks://"):
        url = "socks5://" + url[len("socks://"):]
    return url


def _read_env() -> Optional[str]:
    for key in _ENV_KEYS:
        value = os.environ.get(key)
        if value and value.strip():
            return normalize_proxy(value)
    return None


def _gsettings_get(key: str) -> Optional[str]:
    try:
        result = subprocess.run(
            ["gsettings", "get", key],
            capture_output=True,
            text=True,
            timeout=_GSETTINGS_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = result.stdout.strip().strip("'")
    return value or None


def _read_gsettings() -> Optional[str]:
    if not shutil.which("gsettings"):
        return None
    if _gsettings_get("org.gnome.system.proxy.mode") != "manual":
        return None
    for schema, scheme in (
        ("org.gnome.system.proxy.https", "http"),
        ("org.gnome.system.proxy.http", "http"),
        ("org.gnome.system.proxy.socks", "socks5"),
    ):
        host = _gsettings_get(f"{schema}.host")
        port = _gsettings_get(f"{schema}.port")
        if host and port and port != "0":
            return f"{scheme}://{host}:{port}"
    return None


def system_proxy() -> Optional[str]:
    """Return the configured system proxy URL, or ``None`` when there is none.

    Environment variables win over GNOME settings. ``socks://`` is normalized to
    ``socks5://`` and a bare ``host:port`` gets an ``http://`` scheme.
    """
    return _read_env() or _read_gsettings()
