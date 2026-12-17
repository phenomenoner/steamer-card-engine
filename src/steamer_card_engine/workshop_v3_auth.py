"""Admission primitives for the v3 local API; no network or storage side effects."""

from __future__ import annotations

from dataclasses import dataclass, field
import ipaddress
import re
import secrets
from urllib.parse import urlsplit

MAX_BODY_BYTES = 1_048_576
MAX_HEADER_CHARS = 2048
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z", re.ASCII)
_CAPABILITIES = {
    "author": frozenset({"catalog", "compile", "dry_run", "propose"}),
    "operator": frozenset({"read", "settings", "preflight", "start", "control", "paper", "diagnostics"}),
}


def valid_identifier(value: object) -> bool:
    """Accept bounded opaque identifiers, never paths or arbitrary agent text."""
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


def _origin(value: str) -> bool:
    if not isinstance(value, str) or not value or len(value) > MAX_HEADER_CHARS:
        return False
    try:
        parts = urlsplit(value)
        port = parts.port
        return (
            parts.scheme in ("http", "https") and bool(parts.hostname) and parts.username is None
            and parts.password is None and not parts.path and not parts.query
            and not parts.fragment and (port is None or 1 <= port <= 65535)
            and parts.netloc == parts.netloc.lower() and parts.netloc.isascii()
            and not any(c.isspace() for c in parts.netloc)
        )
    except ValueError:
        return False


def _host(value: str) -> bool:
    if not isinstance(value, str) or not value or len(value) > 255:
        return False
    if not value.isascii() or value != value.lower() or any(c.isspace() for c in value):
        return False
    try:
        parts = urlsplit("http://" + value)
        return (parts.netloc == value and bool(parts.hostname) and parts.username is None
                and parts.password is None and not parts.path and not parts.query
                and not parts.fragment and (parts.port is None or 1 <= parts.port <= 65535))
    except ValueError:
        return False


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    role: str | None = None


@dataclass(frozen=True)
class LocalAuthority:
    """Session-local credentials and exact, server-configured admission policy."""

    allowed_hosts: frozenset[str]
    allowed_origins: frozenset[str]
    operator_token: str = field(repr=False)
    author_token: str = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.allowed_hosts, frozenset) or not self.allowed_hosts or not all(map(_host, self.allowed_hosts)):
            raise ValueError("at least one valid canonical Host is required")
        if not isinstance(self.allowed_origins, frozenset) or not all(map(_origin, self.allowed_origins)):
            raise ValueError("origins must be canonical HTTP origins")
        for token in (self.operator_token, self.author_token):
            if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token, re.ASCII):
                raise ValueError("invalid session token")
        if secrets.compare_digest(self.operator_token, self.author_token):
            raise ValueError("roles must use distinct credentials")

    @classmethod
    def issue(cls, allowed_hosts: frozenset[str], allowed_origins: frozenset[str]) -> LocalAuthority:
        return cls(allowed_hosts, allowed_origins, secrets.token_urlsafe(32), secrets.token_urlsafe(32))

    def authorize(
        self, *, peer: str, host: str, origin: str | None, authorization: str | None,
        capability: str, body_size: int, identifier: str | None = None,
    ) -> Decision:
        """Return a credential-free audit decision; capability is chosen by the server."""
        try:
            address = ipaddress.ip_address(peer)
            if not address.is_loopback:
                return Decision(False, "peer_denied")
        except (ValueError, TypeError):
            return Decision(False, "peer_denied")
        if not _host(host) or host not in self.allowed_hosts:
            return Decision(False, "host_denied")
        if origin is not None and (not _origin(origin) or origin not in self.allowed_origins):
            return Decision(False, "origin_denied")
        if type(body_size) is not int or not 0 <= body_size <= MAX_BODY_BYTES:
            return Decision(False, "body_denied")
        if identifier is not None and not valid_identifier(identifier):
            return Decision(False, "identifier_denied")
        if not isinstance(authorization, str) or len(authorization) > MAX_HEADER_CHARS or not authorization.startswith("Bearer "):
            return Decision(False, "credential_denied")
        token = authorization[7:]
        # compare_digest rejects non-ASCII strings; malformed input is a denial.
        if not token.isascii():
            return Decision(False, "credential_denied")
        if secrets.compare_digest(token, self.operator_token):
            role = "operator"
        elif secrets.compare_digest(token, self.author_token):
            role = "author"
        else:
            return Decision(False, "credential_denied")
        if not isinstance(capability, str) or capability not in _CAPABILITIES[role]:
            return Decision(False, "capability_denied", role)
        return Decision(True, "allowed", role)
