"""SSRF-hardened HTTPS fetch used by the asset providers.

Security properties (master §17.2):
  * HTTPS only, no URL userinfo, no non-443 port.
  * Exact host allow-list, plus explicit leading-dot suffixes (``.archive.org``)
    only where a provider's own CDN redirects across numbered subdomains; the
    host is resolved with ``socket.getaddrinfo`` and **every** returned address
    must be public.
  * The actual TCP connection is pinned to a resolved IP via a tiny
    ``http.client.HTTPSConnection`` subclass, so a second DNS lookup cannot
    rebind the target between validation and connect.  TLS still verifies the
    certificate and sends the real hostname as SNI.
  * Redirects are followed manually: each ``Location`` is revalidated (https,
    allow-list, public DNS) before it is requested.
  * Bodies are streamed into memory in chunks and aborted at ``max_bytes``.
  * ``Accept-Encoding: identity`` is sent and any other ``Content-Encoding``
    is refused, so a compressed response cannot expand past the byte cap.

This module never logs or includes a full URL with its query string in an
error message; Pixabay puts its API key in the query string.
"""
from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import urllib.parse
from collections.abc import Iterable

from vidcraft.domain.errors import DomainError
from vidcraft.providers.contracts import (
    provider_media_error,
    provider_policy_error,
    provider_schema_error,
)

REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_CHUNK = 64 * 1024


def _normalize_hosts(allowed_hosts: Iterable[str] | str) -> set[str]:
    if isinstance(allowed_hosts, str):
        allowed_hosts = [allowed_hosts]
    return {str(h).strip().rstrip(".").lower() for h in allowed_hosts if str(h).strip()}


def _safe_url(url: str) -> str:
    """URL for an error message: scheme/host/path only, never query/userinfo."""
    try:
        parsed = urllib.parse.urlsplit(str(url))
        host = parsed.hostname or "<no-host>"
    except ValueError:
        return "<invalid-url>"
    path = parsed.path or "/"
    return f"{parsed.scheme}://{host}{path}"


def _validate_target(url: str, allowed_hosts: set[str]) -> tuple[str, int, str]:
    """Validate scheme/userinfo/host/port and return (host, port, request_path)."""
    raw = str(url)
    if not raw or any(ord(c) < 32 or ord(c) == 127 for c in raw):
        raise provider_policy_error("URL contains control characters or is empty")
    if "\\" in raw:
        raise provider_policy_error("URL must not contain backslashes")
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        raise provider_policy_error("URL is not parseable") from None
    if (parsed.scheme or "").lower() != "https":
        raise provider_policy_error("Only https URLs are allowed")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise provider_policy_error("URL must not contain userinfo")
    try:
        host = (parsed.hostname or "").strip().rstrip(".").lower()
    except ValueError:
        raise provider_policy_error("URL has an invalid host") from None
    if not host:
        raise provider_policy_error("URL has no host")
    try:
        port = parsed.port if parsed.port is not None else 443
    except ValueError:
        raise provider_policy_error("URL has an invalid port") from None
    if port != 443:
        raise provider_policy_error("Only the default https port is allowed")
    if host not in allowed_hosts and not any(
        entry.startswith(".") and host.endswith(entry)
        for entry in allowed_hosts
    ):
        raise provider_policy_error(
            f"Host {host!r} is not allow-listed for this provider",
            details={"host": host},
        )
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return host, port, path


def _is_forbidden(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


def _resolve_public_ip(host: str, port: int) -> str:
    """Resolve once and reject if *any* address is non-public.  Return first."""
    try:
        infos = socket.getaddrinfo(
            host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
        )
    except (socket.gaierror, OSError, UnicodeError):
        raise provider_policy_error(
            f"DNS resolution failed for host {host!r}", details={"host": host}
        ) from None
    if not infos:
        raise provider_policy_error(
            f"DNS resolution returned no address for host {host!r}",
            details={"host": host},
        )
    first: str | None = None
    for info in infos:
        sockaddr = info[4]
        raw_ip = str(sockaddr[0])
        try:
            ip = ipaddress.ip_address(raw_ip.split("%", 1)[0])
        except ValueError:
            raise provider_policy_error(
                f"Resolved address for host {host!r} is not an IP"
            ) from None
        if _is_forbidden(ip):
            raise provider_policy_error(
                f"Host {host!r} resolves to a non-public address",
                details={"host": host, "address_class": type(ip).__name__},
            )
        if first is None:
            first = raw_ip
    assert first is not None
    return first


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection pinned to one already-validated IP address."""

    def __init__(
        self,
        host: str,
        port: int,
        *,
        server_hostname: str,
        addr: tuple[str, int],
        timeout: float,
        context: ssl.SSLContext,
    ) -> None:
        super().__init__(host, port, timeout=timeout, context=context)
        self._server_hostname = server_hostname
        self._pinned_addr = addr
        self._ssl_context = context

    def connect(self) -> None:  # noqa: D401 - stdlib override
        sock = socket.create_connection(self._pinned_addr, self.timeout)
        try:
            sock.settimeout(self.timeout)
            self.sock = self._ssl_context.wrap_socket(
                sock, server_hostname=self._server_hostname
            )
        except BaseException:
            sock.close()
            raise


def _read_capped(resp: http.client.HTTPResponse, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = resp.read(_CHUNK)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise provider_policy_error(
                f"Response exceeds max_bytes={max_bytes}",
                details={"max_bytes": max_bytes},
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _fetch_once(
    *,
    host: str,
    port: int,
    path: str,
    method: str,
    headers: dict[str, str],
    timeout: float,
    ip: str,
    max_bytes: int,
) -> tuple[int, dict[str, str], bytes]:
    """One request against the pinned IP.  Status is returned even for 4xx."""
    context = ssl.create_default_context()
    conn = _PinnedHTTPSConnection(
        host,
        port,
        server_hostname=host,
        addr=(ip, port),
        timeout=timeout,
        context=context,
    )
    try:
        conn.request(method, path, headers=headers)
        resp = conn.getresponse()
        status = int(resp.status)
        hdrs = {str(k).lower(): str(v) for k, v in resp.getheaders()}
        encoding = (hdrs.get("content-encoding") or "").strip().lower()
        if encoding and encoding != "identity":
            raise provider_policy_error(
                "Compressed responses are not supported by safe_fetch",
                details={"content_encoding": encoding},
            )
        declared = hdrs.get("content-length")
        if declared is not None:
            try:
                length = int(str(declared).strip())
            except (TypeError, ValueError):
                raise provider_policy_error("Invalid Content-Length header") from None
            if length < 0:
                raise provider_policy_error("Invalid Content-Length header")
            if length > max_bytes:
                raise provider_policy_error(
                    f"Declared Content-Length {length} exceeds max_bytes={max_bytes}",
                    details={"max_bytes": max_bytes, "declared_bytes": length},
                )
        if method == "HEAD" or status in (204, 304):
            body = b""
        else:
            body = _read_capped(resp, max_bytes)
        return status, hdrs, body
    finally:
        conn.close()


def safe_fetch(
    url: str,
    *,
    allowed_hosts: set[str] | Iterable[str],
    headers: dict[str, str] | None = None,
    max_bytes: int,
    timeout: float = 20,
    max_redirects: int = 4,
    method: str = "GET",
) -> tuple[int, dict[str, str], bytes, str]:
    """Fetch an allow-listed HTTPS URL with SSRF/redirect/byte protections.

    Returns ``(status, headers, body, final_url)``.  HTTP 401/403/404/429 are
    returned to the caller, never raised.  Policy/transport failures raise a
    typed ``DomainError`` whose message never contains the query string.
    """
    try:
        limit = int(max_bytes)
    except (TypeError, ValueError):
        raise provider_schema_error("max_bytes must be a positive integer") from None
    if limit <= 0:
        raise provider_schema_error("max_bytes must be a positive integer")
    try:
        timeout_f = float(timeout)
        redirect_limit = int(max_redirects)
    except (TypeError, ValueError):
        raise provider_schema_error("timeout/max_redirects must be numeric") from None
    if timeout_f <= 0:
        raise provider_schema_error("timeout must be positive")
    if redirect_limit < 0:
        raise provider_schema_error("max_redirects must be >= 0")
    verb = str(method or "GET").upper()
    if verb not in ("GET", "HEAD"):
        raise provider_schema_error("safe_fetch only supports GET/HEAD")
    allowed = _normalize_hosts(allowed_hosts)

    request_headers: dict[str, str] = {
        "Accept-Encoding": "identity",
        "User-Agent": "VIDCraft/1.0 (+https://vidcraft.local)",
    }
    for key, value in (headers or {}).items():
        k = str(key)
        v = str(value)
        if "\r" in k or "\n" in k or "\r" in v or "\n" in v:
            raise provider_schema_error("Header names/values must not contain newlines")
        request_headers[k] = v
    # Always identity, even if a caller passed a different value: refusing
    # compressed responses is a byte-cap invariant, not a preference.
    request_headers["Accept-Encoding"] = "identity"

    current = str(url)
    seen = {current}
    redirects = 0
    while True:
        host, port, path = _validate_target(current, allowed)
        ip = _resolve_public_ip(host, port)
        request_headers["Host"] = host
        try:
            status, hdrs, body = _fetch_once(
                host=host,
                port=port,
                path=path,
                method=verb,
                headers=request_headers,
                timeout=timeout_f,
                ip=ip,
                max_bytes=limit,
            )
        except DomainError:
            raise
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise provider_media_error(
                f"HTTPS request to {_safe_url(current)} failed",
                details={"host": host, "error": type(exc).__name__},
            ) from None
        # Tests/monkeypatched transports may return mixed-case keys; normalize
        # here so every downstream lookup is case-insensitive.
        hdrs = {str(k).lower(): str(v) for k, v in hdrs.items()}

        # Re-check after a monkeypatched/injected transport too: the real
        # transport already streamed under the cap, but the invariant must
        # hold for every code path that returns a body.
        encoding = (hdrs.get("content-encoding") or "").strip().lower()
        if encoding and encoding != "identity":
            raise provider_policy_error(
                "Compressed responses are not supported by safe_fetch",
                details={"content_encoding": encoding},
            )
        if len(body) > limit:
            raise provider_policy_error(
                f"Response exceeds max_bytes={limit}",
                details={"max_bytes": limit},
            )
        declared = hdrs.get("content-length")
        if declared not in (None, ""):
            try:
                if int(str(declared).strip()) > limit:
                    raise provider_policy_error(
                        f"Declared Content-Length exceeds max_bytes={limit}",
                        details={"max_bytes": limit},
                    )
            except (TypeError, ValueError):
                raise provider_policy_error("Invalid Content-Length header") from None

        location = hdrs.get("location")
        if status in REDIRECT_STATUSES and location:
            if redirects >= redirect_limit:
                raise provider_policy_error(
                    f"Too many redirects (max_redirects={redirect_limit})"
                )
            try:
                nxt = urllib.parse.urljoin(current, location)
            except ValueError:
                raise provider_policy_error("Redirect Location is not a valid URL") from None
            if not nxt or nxt in seen:
                raise provider_policy_error("Redirect loop detected")
            seen.add(nxt)
            # Validate the next hop *before* following it.  The loop validates
            # again immediately before connecting, so DNS is checked twice.
            next_host, next_port, _ = _validate_target(nxt, allowed)
            _resolve_public_ip(next_host, next_port)
            if next_host != host:
                # Never forward credentials across an allow-listed host hop.
                for header_name in list(request_headers):
                    if header_name.lower() in (
                        "authorization",
                        "cookie",
                        "proxy-authorization",
                    ):
                        request_headers.pop(header_name, None)
            current = nxt
            redirects += 1
            continue

        return status, hdrs, body, current


def validate_download_url(
    url: str,
    allowed_hosts: set[str] | Iterable[str],
    *,
    resolve: bool = False,
) -> str:
    """Validate a provider-returned URL without fetching it.

    By default this is a cheap URL-level check (https, no userinfo, default
    port, exact host allow-list) suitable for normalizing a candidate's
    download options.  Pass ``resolve=True`` to also reject hosts that resolve
    to non-public addresses; acquisition's ``safe_fetch`` always resolves.
    """
    allowed = _normalize_hosts(allowed_hosts)
    host, port, _ = _validate_target(url, allowed)
    if resolve:
        _resolve_public_ip(host, port)
    return str(url)


__all__ = ["safe_fetch", "validate_download_url"]
