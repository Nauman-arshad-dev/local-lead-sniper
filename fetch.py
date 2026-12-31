"""
A polite, standard-library-only website fetcher for the audit.

- Only http:// and https:// URLs; hosts that resolve to private, loopback or link-local addresses are
  refused (so a lead list can't make the auditor probe a local network).
- robots.txt is read once per host and honoured for every request.
- A per-host delay between requests, a timeout and a size cap on every body.
- Records the redirect chain, the time to the response headers (TTFB) and the total time.
- If a certificate fails verification, the page is re-read without verification so its content can still
  be audited; the certificate problem itself is reported by tls_probe() as a finding.

The transport (the function that performs one HTTP request) and the TLS probe are injectable, so the test
suite runs fully offline against saved HTML files.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

USER_AGENT = "LocalLeadSniper-Audit/1.0 (website audit; respects robots.txt)"
DEFAULT_TIMEOUT = 12.0
DEFAULT_DELAY = 0.6          # seconds between two requests to the same host
MIN_DELAY = 0.2
MAX_BODY_BYTES = 3 * 1024 * 1024
MAX_REDIRECTS = 8


@dataclass
class Response:
    url: str
    final_url: str = ""
    status: int = 0
    headers: dict = field(default_factory=dict)      # lower-case header names
    body: bytes = b""
    ttfb_ms: float | None = None
    total_ms: float | None = None
    redirects: list = field(default_factory=list)    # [{"from", "to", "status"}]
    error: str = ""
    truncated: bool = False
    insecure_retry: bool = False                     # content read without certificate verification

    @property
    def ok(self) -> bool:
        return not self.error and 200 <= self.status < 400

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].strip().lower()

    def text(self) -> str:
        return decode_body(self.body, self.headers.get("content-type", ""))


def decode_body(body: bytes, content_type: str = "") -> str:
    charset = ""
    m = re.search(r"charset=([\w.-]+)", content_type or "", re.I)
    if m:
        charset = m.group(1)
    if not charset:
        m = re.search(rb"<meta[^>]+charset=[\"']?([\w.-]+)", body[:4096], re.I)
        if m:
            charset = m.group(1).decode("ascii", "ignore")
    for enc in (charset, "utf-8", "cp1252"):
        if not enc:
            continue
        try:
            return body.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------------------------------------
# URL helpers and the host guard
# --------------------------------------------------------------------------------------------------------

def normalize_url(raw: str) -> str:
    """'example.com/x' -> 'https://example.com/x'. Returns '' for anything that isn't a web URL."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    if raw.startswith("//"):
        raw = "https:" + raw
    if not re.match(r"^[a-z][a-z0-9+.-]*://", raw, re.I):
        raw = "https://" + raw
    try:
        parts = urllib.parse.urlsplit(raw)
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return ""
    netloc = parts.hostname.lower().rstrip(".")
    if port:
        netloc += f":{port}"
    path = parts.path or "/"
    return urllib.parse.urlunsplit((parts.scheme.lower(), netloc, path, parts.query, ""))


def host_of(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def registrable_host(url_or_host: str) -> str:
    """Host without a leading 'www.', for comparing 'is this link on the same site'."""
    h = host_of(url_or_host) if "://" in url_or_host else url_or_host.lower()
    return h[4:] if h.startswith("www.") else h


class BlockedHost(Exception):
    pass


def public_host_guard(url: str) -> None:
    """Raise BlockedHost unless the URL's host resolves only to public internet addresses."""
    host = host_of(url)
    if not host:
        raise BlockedHost("no host in URL")
    if host in ("localhost",) or host.endswith((".local", ".internal", ".localhost")):
        raise BlockedHost(f"{host} is a local host name")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise BlockedHost(f"DNS lookup failed for {host}: {exc}") from None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast \
                or ip.is_unspecified:
            raise BlockedHost(f"{host} resolves to a non-public address ({ip})")


# --------------------------------------------------------------------------------------------------------
# The default transport (urllib)
# --------------------------------------------------------------------------------------------------------

class _RedirectRecorder(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def __init__(self, guard: Callable[[str], None] | None):
        super().__init__()
        self.chain: list[dict] = []
        self.guard = guard

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        newurl = urllib.parse.urljoin(req.full_url, newurl)
        if urllib.parse.urlsplit(newurl).scheme.lower() not in ("http", "https"):
            return None
        if self.guard:
            self.guard(newurl)
        self.chain.append({"from": req.full_url, "to": newurl, "status": code})
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def urllib_transport(url: str, method: str, timeout: float, max_bytes: int,
                     guard: Callable[[str], None] | None = None, verify: bool = True) -> Response:
    recorder = _RedirectRecorder(guard)
    # verify=False is only used by Fetcher as a read-only fallback AFTER strict TLS verification has already
    # failed and been recorded as a finding: it lets us still read the public page (to audit its HTML) on
    # sites with expired/self-signed certificates. Nothing is ever sent except a plain GET/HEAD request.
    ctx = ssl.create_default_context() if verify else ssl._create_unverified_context()  # noqa: S323
    opener = urllib.request.build_opener(recorder, urllib.request.HTTPSHandler(context=ctx))
    req = urllib.request.Request(url, method=method, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        "Accept-Language": "en,ar;q=0.8,*;q=0.5",
    })
    start = time.perf_counter()
    resp = Response(url=url)
    try:
        handle = opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:        # 4xx / 5xx still carry headers and a body
        handle = exc
    except BlockedHost as exc:
        resp.error = f"blocked: {exc}"
        return resp
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, ssl.SSLError):
            resp.error = f"ssl: {getattr(reason, 'verify_message', '') or reason}"
        else:
            resp.error = f"unreachable: {reason}"
        return resp
    except (TimeoutError, socket.timeout):
        resp.error = f"timeout after {timeout:.0f}s"
        return resp
    except (OSError, ValueError) as exc:
        resp.error = f"unreachable: {exc}"
        return resp
    resp.ttfb_ms = round((time.perf_counter() - start) * 1000)
    try:
        resp.status = handle.getcode() or 0
        resp.headers = {k.lower(): v for k, v in handle.headers.items()}
        resp.final_url = handle.geturl() or url
        if method != "HEAD":
            data = handle.read(max_bytes + 1)
            resp.truncated = len(data) > max_bytes
            resp.body = data[:max_bytes]
    except (OSError, ValueError) as exc:
        resp.error = resp.error or f"read failed: {exc}"
    finally:
        try:
            handle.close()
        except Exception:  # noqa: BLE001
            pass
    resp.total_ms = round((time.perf_counter() - start) * 1000)
    resp.redirects = recorder.chain
    return resp


# --------------------------------------------------------------------------------------------------------
# TLS certificate probe
# --------------------------------------------------------------------------------------------------------

# OpenSSL verify codes that prove a visitor-facing problem. Others (notably 20 "unable to get local issuer
# certificate") often only mean THIS machine's CA store lacks a root that browsers have (common on Windows,
# which downloads roots on demand), so they are reported as "unverified here", never as a flaw.
HARD_VERIFY_CODES = {
    9: "certificate is not yet valid", 10: "certificate has expired", 18: "self-signed certificate",
    19: "self-signed certificate in the chain", 23: "certificate has been revoked",
    62: "certificate is for a different hostname",
}


def _der_validity(der: bytes) -> datetime | None:
    """notAfter from a DER certificate: the second UTCTime/GeneralizedTime in the TBSCertificate."""
    times = []
    for m in re.finditer(rb"\x17\x0d(\d{12}Z)|\x18\x0f(\d{14}Z)", der[:2048]):
        if m.group(1):
            yy = int(m.group(1)[:2])
            raw = (b"20" if yy < 50 else b"19") + m.group(1)
        else:
            raw = m.group(2)
        try:
            times.append(datetime.strptime(raw.decode(), "%Y%m%d%H%M%SZ").replace(tzinfo=timezone.utc))
        except ValueError:
            continue
        if len(times) == 2:
            return times[1]
    return None


def _unverified_cert_expiry(host: str, port: int, timeout: float) -> datetime | None:
    # Read-only fallback, used only after strict TLS verification in tls_probe() has failed: it opens the
    # handshake just to inspect the (expired/self-signed) certificate's dates. No request is sent.
    ctx = ssl._create_unverified_context()  # noqa: S323
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                der = tls.getpeercert(binary_form=True) or b""
    except (OSError, ssl.SSLError):
        return None
    return _der_validity(der)


def tls_probe(host: str, port: int = 443, timeout: float = 8.0, now: datetime | None = None) -> dict:
    """Connect to host:443 and report whether its certificate verifies, and when it expires.

    valid: True (verified), False (a visitor-facing failure: expired, wrong host, self-signed...), or None
    (no HTTPS, or the chain could not be verified with this machine's CA store; see 'unverified_here')."""
    now = now or datetime.now(timezone.utc)
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                cert = tls.getpeercert() or {}
                protocol = tls.version()
    except ssl.SSLCertVerificationError as exc:
        code = getattr(exc, "verify_code", None)
        message = exc.verify_message or str(exc)
        info = {"https": True, "error": message, "verify_code": code}
        expires = _unverified_cert_expiry(host, port, timeout)
        if expires is not None:
            info["not_after"] = expires.date().isoformat()
            info["days_left"] = (expires - now).days
        if code in HARD_VERIFY_CODES or (expires is not None and expires < now):
            info.update(valid=False, error=HARD_VERIFY_CODES.get(code, message))
        else:
            info.update(valid=None, unverified_here=True)
        return info
    except ssl.SSLError as exc:
        return {"https": True, "valid": False, "error": f"TLS handshake failed: {exc.reason or exc}"}
    except (OSError, socket.timeout) as exc:
        return {"https": False, "valid": None, "error": f"no HTTPS on port {port}: {exc}"}
    info = {"https": True, "valid": True, "protocol": protocol, "error": ""}
    if cert.get("notAfter"):
        expires = datetime.fromtimestamp(ssl.cert_time_to_seconds(cert["notAfter"]), timezone.utc)
        info["not_after"] = expires.date().isoformat()
        info["days_left"] = (expires - now).days
    issuer = dict(x[0] for x in cert.get("issuer", ()) if x)
    info["issuer"] = issuer.get("organizationName", "")
    return info


# --------------------------------------------------------------------------------------------------------
# The fetcher: robots.txt, per-host rate limit, host guard, one retry without certificate verification
# --------------------------------------------------------------------------------------------------------

Transport = Callable[..., Response]


class Fetcher:
    def __init__(self, transport: Transport | None = None, delay: float = DEFAULT_DELAY,
                 timeout: float = DEFAULT_TIMEOUT, max_bytes: int = MAX_BODY_BYTES,
                 guard: Callable[[str], None] | None = public_host_guard,
                 sleep: Callable[[float], None] = time.sleep, respect_robots: bool = True):
        self.transport = transport or urllib_transport
        self.delay = max(delay, 0.0)
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.guard = guard
        self.sleep = sleep
        self.respect_robots = respect_robots
        self._last: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self.requests = 0

    def _wait(self, host: str) -> None:
        last = self._last.get(host)
        if last is not None and self.delay:
            remaining = self.delay - (time.monotonic() - last)
            if remaining > 0:
                self.sleep(remaining)
        self._last[host] = time.monotonic()

    def _raw(self, url: str, method: str, max_bytes: int, verify: bool = True) -> Response:
        if self.guard:
            try:
                self.guard(url)
            except BlockedHost as exc:
                return Response(url=url, error=f"blocked: {exc}")
        self._wait(host_of(url))
        self.requests += 1
        return self.transport(url, method=method, timeout=self.timeout, max_bytes=max_bytes,
                              guard=self.guard, verify=verify)

    def allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        parts = urllib.parse.urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            parser: urllib.robotparser.RobotFileParser | None = None
            resp = self._raw(origin + "/robots.txt", "GET", 256 * 1024)
            if resp.error.startswith("ssl"):
                resp = self._raw(origin + "/robots.txt", "GET", 256 * 1024, verify=False)
            if not resp.error:
                if resp.status in (401, 403):
                    parser = urllib.robotparser.RobotFileParser()
                    parser.disallow_all = True
                elif resp.status == 200 and "html" not in resp.content_type:
                    parser = urllib.robotparser.RobotFileParser()
                    parser.parse(resp.text().splitlines())
            self._robots[origin] = parser
        parser = self._robots[origin]
        return True if parser is None else parser.can_fetch(USER_AGENT, url)

    def get(self, url: str, max_bytes: int | None = None, method: str = "GET") -> Response:
        if not self.allowed(url):
            return Response(url=url, error="robots: robots.txt asks automated tools not to fetch this URL")
        resp = self._raw(url, method, max_bytes or self.max_bytes)
        if resp.error.startswith("ssl"):
            retry = self._raw(url, method, max_bytes or self.max_bytes, verify=False)
            if not retry.error:
                retry.insecure_retry = True
                return retry
        return resp

    def head(self, url: str) -> Response:
        return self.get(url, method="HEAD", max_bytes=0)
