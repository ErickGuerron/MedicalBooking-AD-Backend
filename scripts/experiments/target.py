"""Target checks for the experiment scripts.

The scripts send requests to a base URL that comes from the command line. This module lets them reach only
the project's own hosts: HTTPS for remote hosts, plain HTTP only for localhost, and no credentials, path,
query or fragment in a base URL. More hosts can be allowed with MEDILO_EXPERIMENT_HOSTS (comma separated).
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
_PROJECT_HOSTS = frozenset(
    {"medilo-backend.duckdns.org", "52.162.216.123", "52.162.33.189", "135.232.219.176"}
)


def _allowed_hosts() -> frozenset[str]:
    extra = os.environ.get("MEDILO_EXPERIMENT_HOSTS", "")
    listed = {host.strip().lower() for host in extra.split(",") if host.strip()}
    return _LOCAL_HOSTS | _PROJECT_HOSTS | frozenset(listed)


def checked_url(url: str) -> str:
    """Return `url` unchanged when it points at an allowed host; raise ValueError otherwise."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host or parts.username is not None or parts.password is not None:
        raise ValueError("the target must be an http(s) URL with a host and no credentials")
    if host not in _allowed_hosts():
        raise ValueError(f"host not allowed for experiments: {host}")
    if parts.scheme == "https" or (parts.scheme == "http" and host in _LOCAL_HOSTS):
        return url
    raise ValueError("remote targets must use https")


def checked_base(value: str) -> str:
    """Validate a base URL given on the command line and return it without a trailing slash."""
    url = checked_url(value)
    parts = urlsplit(url)
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("the base URL must not carry a path, query or fragment")
    return url.rstrip("/")
