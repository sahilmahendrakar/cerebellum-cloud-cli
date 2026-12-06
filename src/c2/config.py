"""Where c2 keeps its files, and which API it talks to."""

from __future__ import annotations

import ipaddress
import os
import sys
from typing import Mapping
from urllib.parse import urlsplit

DEFAULT_API_URL = "https://api.cerebellumlabs.ai/v1"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class ConfigError(Exception):
    """A setting in the environment c2 can't use."""


def config_dir(env: Mapping[str, str]) -> str:
    """``C2_CONFIG_DIR``, else ``$XDG_CONFIG_HOME/c2``, else ``~/.config/c2`` (``%APPDATA%\\c2`` on Windows)."""
    if env.get("C2_CONFIG_DIR"):
        return os.path.abspath(os.path.expanduser(env["C2_CONFIG_DIR"]))
    if env.get("XDG_CONFIG_HOME"):
        return os.path.join(os.path.abspath(env["XDG_CONFIG_HOME"]), "c2")
    if sys.platform == "win32" and env.get("APPDATA"):
        return os.path.join(env["APPDATA"], "c2")
    return os.path.join(os.path.expanduser("~"), ".config", "c2")


def is_local(host: str) -> bool:
    h = host.lower().strip("[]")
    if h in LOCAL_HOSTS:
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def api_url(env: Mapping[str, str]) -> str:
    """The API base URL, normalized (no trailing slash). https only, except for this machine."""
    raw = (env.get("C2_API_URL") or DEFAULT_API_URL).strip()
    try:
        u = urlsplit(raw)
        host = u.hostname or ""
        port = u.port
    except ValueError:
        raise ConfigError("C2_API_URL isn't a valid URL.") from None
    if u.scheme not in ("https", "http") or not host:
        raise ConfigError("C2_API_URL must be an https URL, such as https://api.cerebellumlabs.ai/v1.")
    if u.username or u.password or u.query or u.fragment:
        raise ConfigError("C2_API_URL must not hold a user name, password, query or fragment.")
    if u.scheme == "http" and not is_local(host):
        raise ConfigError("C2_API_URL must use https (plain http is allowed only for localhost and 127.0.0.1).")
    netloc = host if ":" not in host else f"[{host}]"
    if port and not (u.scheme == "https" and port == 443) and not (u.scheme == "http" and port == 80):
        netloc += f":{port}"
    path = u.path.rstrip("/")
    return f"{u.scheme}://{netloc.lower()}{path}"


def origin(url: str) -> str:
    u = urlsplit(url)
    port = u.port or (443 if u.scheme == "https" else 80)
    return f"{u.scheme}://{(u.hostname or '').lower()}:{port}"
