"""Resolve authorized, unencrypted media URLs for a separate downloader."""
from __future__ import annotations

import hmac
import ipaddress
import os
import re
import socket
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from urllib.parse import unquote, urljoin, urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse

app = FastAPI(title="Normal Download API", version="1.0.0")
NO_CACHE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
MAX_MANIFEST = 1024 * 1024
MAX_PLAYLISTS = 24
MAX_REDIRECTS = 4
QUALITIES = {"144", "240", "360", "480", "540", "720", "1080", "1440", "2160", "best"}
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
MEDIA_TYPES = {".mp4": "mp4", ".m3u8": "hls", ".mpd": "dash"}
URI_ATTRIBUTE = re.compile(r'(?:^|,)\s*URI="([^"]+)"', re.I)


class ResolverError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class MediaResult:
    url: str
    kind: str
    quality: str


@app.exception_handler(ResolverError)
async def error_handler(_request: Request, error: ResolverError):
    return JSONResponse(
        status_code=error.status,
        content={"status": "error", "code": error.code, "message": error.message},
        headers=NO_CACHE,
    )


def allowed_hosts() -> set[str]:
    return {
        host.strip().lower().rstrip(".")
        for host in os.getenv("ALLOWED_MEDIA_HOSTS", "").split(",")
        if host.strip()
    }


def require_public_dns(host: str) -> None:
    """An allowlist should contain only stable, trusted media origins."""
    try:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        if not addresses or any(
            not ipaddress.ip_address(record[4][0]).is_global
            for record in addresses
        ):
            raise ResolverError(403, "UNSAFE_HOST", "Private or reserved network addresses are not allowed.")
    except socket.gaierror as error:
        raise ResolverError(502, "DNS_ERROR", "The media origin could not be resolved.") from error


def validate_url(url: str, *, check_dns: bool = True) -> str:
    if not url or len(url) > 16384 or any(ord(char) < 32 or ord(char) == 127 for char in url):
        raise ResolverError(400, "INVALID_URL", "Supply a valid HTTPS media URL.")
    if "\\" in url:
        raise ResolverError(400, "INVALID_URL", "Backslashes are not permitted in media URLs.")
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError as error:
        raise ResolverError(400, "INVALID_URL", "Malformed media URL.") from error
    if parts.scheme != "https" or not host or parts.username or parts.password or port not in (None, 443) or parts.fragment:
        raise ResolverError(400, "INVALID_URL", "Use HTTPS without credentials, fragments or custom ports.")
    if host not in allowed_hosts():
        raise ResolverError(403, "HOST_NOT_ALLOWED", "This media host is not configured in ALLOWED_MEDIA_HOSTS.")
    # The normal-download service does not process explicitly DRM-designated URLs.
    if "/drm/" in unquote(parts.path).lower() or unquote(parts.path).lower().endswith("/drm"):
        raise ResolverError(422, "PROTECTED_SOURCE", "This service accepts only authorized, unprotected media.")
    if check_dns:
        require_public_dns(host)
    return url


def media_kind(url: str) -> str | None:
    path = urlsplit(url).path.lower()
    return next((kind for extension, kind in MEDIA_TYPES.items() if path.endswith(extension)), None)


def check_upstream_status(status: int) -> None:
    if status in (401, 403):
        raise ResolverError(status, "UPSTREAM_ACCESS_DENIED", f"The media origin returned HTTP {status}. Check the provider-issued URL and access permissions.")
    if status == 404:
        raise ResolverError(404, "UPSTREAM_NOT_FOUND", "The media origin did not find this URL.")
    if status == 429:
        raise ResolverError(429, "UPSTREAM_RATE_LIMITED", "The media origin is rate-limiting requests. Try again later.")
    if not 200 <= status < 300:
        raise ResolverError(502, "UPSTREAM_ERROR", f"The media origin returned HTTP {status}.")


class MediaResolver:
    def __init__(self, client: httpx.Client, budget_seconds: float = 25.0, pw_token: str = ""):
        self.client = client
        self.deadline = time.monotonic() + budget_seconds
        self.seen_playlists: set[str] = set()
        self.pw_token = pw_token.strip()

    def check_budget(self):
        if time.monotonic() >= self.deadline:
            raise ResolverError(504, "TIMEOUT", "The media checks exceeded the time limit.")

    def fetch(self, url: str, *, manifest: bool) -> tuple[str, bytes, str]:
        """Check a media URL or read a small manifest. Never relay video bodies."""
        for hop in range(MAX_REDIRECTS + 1):
            self.check_budget()
            validate_url(url)
            headers = {"Accept": "*/*", "Accept-Encoding": "identity"}
            if self.pw_token:
                headers["Authorization"] = (
                    self.pw_token
                    if self.pw_token.lower().startswith("bearer ")
                    else f"Bearer {self.pw_token}"
                )
            if not manifest:
                headers["Range"] = "bytes=0-0"
            try:
                with self.client.stream(
                    "GET", url, headers=headers,
                    follow_redirects=False,
                    timeout=min(8.0, max(0.1, self.deadline - time.monotonic())),
                ) as response:
                    if response.status_code in REDIRECT_STATUSES:
                        location = response.headers.get("location")
                        if not location or hop >= MAX_REDIRECTS:
                            raise ResolverError(502, "INVALID_REDIRECT", "The media origin returned an invalid or excessive redirect.")
                        url = urljoin(url, location)
                        continue

                    check_upstream_status(response.status_code)
                    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    if not manifest:
                        if content_type not in ("video/mp4", "application/mp4", "application/octet-stream", "binary/octet-stream"):
                            raise ResolverError(415, "INVALID_MEDIA", "The origin did not return an MP4 media response.")
                        return url, b"", content_type

                    chunks = bytearray()
                    for chunk in response.iter_bytes(chunk_size=16384):
                        self.check_budget()
                        chunks.extend(chunk)
                        if len(chunks) > MAX_MANIFEST:
                            raise ResolverError(413, "MANIFEST_TOO_LARGE", "The manifest exceeds the 1 MiB inspection limit.")
                    return url, bytes(chunks), content_type
            except httpx.TimeoutException as error:
                raise ResolverError(504, "TIMEOUT", "The media origin timed out.") from error
            except httpx.RequestError as error:
                raise ResolverError(502, "NETWORK_ERROR", "The media origin could not be reached.") from error
        raise ResolverError(502, "INVALID_REDIRECT", "Too many redirects.")

    def inspect_hls(self, url: str) -> str:
        if url in self.seen_playlists:
            return url
        if len(self.seen_playlists) >= MAX_PLAYLISTS:
            raise ResolverError(422, "PLAYLIST_LIMIT", "Too many nested playlists to verify.")
        self.seen_playlists.add(url)
        final_url, raw, _ = self.fetch(url, manifest=True)
        self.seen_playlists.add(final_url)
        try:
            playlist = raw.decode("utf-8-sig")
        except UnicodeError as error:
            raise ResolverError(415, "INVALID_MANIFEST", "The HLS playlist could not be decoded.") from error
        lines = [line.strip() for line in playlist.splitlines() if line.strip()]
        if not lines or lines[0] != "#EXTM3U":
            raise ResolverError(415, "INVALID_MANIFEST", "The origin did not return an HLS playlist.")

        children = []
        awaiting_variant = False
        for line in lines:
            upper = line.upper()
            if upper.startswith(("#EXT-X-KEY:", "#EXT-X-SESSION-KEY:")):
                attrs = upper.split(":", 1)[1]
                if not re.search(r"(?:^|,)\s*METHOD=NONE(?:\s*,|\s*$)", attrs):
                    raise ResolverError(422, "ENCRYPTED_MEDIA", "The HLS playlist declares encryption. Only clear media is supported.")
            if upper.startswith(("#EXT-X-DEFINE:", "#EXT-X-CONTENT-STEERING:")):
                raise ResolverError(422, "UNSUPPORTED_PLAYLIST", "This playlist uses dynamic references that this resolver cannot inspect.")
            if upper.startswith("#EXT-X-STREAM-INF:"):
                if awaiting_variant:
                    raise ResolverError(415, "INVALID_MANIFEST", "A variant playlist URL is missing.")
                awaiting_variant = True
            elif upper.startswith(("#EXT-X-MEDIA:", "#EXT-X-I-FRAME-STREAM-INF:", "#EXT-X-IMAGE-STREAM-INF:")):
                match = URI_ATTRIBUTE.search(line.split(":", 1)[1])
                if match:
                    children.append(urljoin(final_url, match.group(1)))
            elif awaiting_variant and not line.startswith("#"):
                children.append(urljoin(final_url, line))
                awaiting_variant = False
        if awaiting_variant:
            raise ResolverError(415, "INVALID_MANIFEST", "A variant playlist URL is missing.")
        for child in dict.fromkeys(children):
            self.inspect_hls(child)
        return final_url

    def inspect_dash(self, url: str) -> str:
        final_url, raw, _ = self.fetch(url, manifest=True)
        try:
            # DASH manifests are normally UTF-8. Reject entity/DTD expansion.
            decoded = raw.decode("utf-8-sig")
            if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", decoded, re.IGNORECASE):
                raise ValueError("DTD or entity declaration")
            root = ET.fromstring(decoded)
        except (ValueError, UnicodeError, ET.ParseError) as error:
            raise ResolverError(415, "INVALID_MANIFEST", "The origin did not return a supported DASH XML manifest.") from error
        if root.tag.rsplit("}", 1)[-1] != "MPD":
            raise ResolverError(415, "INVALID_MANIFEST", "The XML document is not an MPD.")
        for element in root.iter():
            if element.tag.rsplit("}", 1)[-1] == "ContentProtection":
                raise ResolverError(422, "ENCRYPTED_MEDIA", "The MPD declares content protection. Only clear media is supported.")
            if any(key.startswith("{http://www.w3.org/1999/xlink}") for key in element.attrib):
                raise ResolverError(422, "UNSUPPORTED_MANIFEST", "External DASH XML references are not supported.")
        return final_url

    def resolve(self, url: str, quality: str) -> MediaResult:
        validate_url(url, check_dns=False)
        kind = media_kind(url)
        if kind is None:
            raise ResolverError(415, "UNSUPPORTED_FORMAT", "Supply an MP4, M3U8 or MPD media URL.")
        if kind == "hls":
            final_url = self.inspect_hls(url)
        elif kind == "dash":
            final_url = self.inspect_dash(url)
        else:
            final_url, _, _ = self.fetch(url, manifest=False)
        return MediaResult(final_url, kind, quality)


def resolve_media(url: str, quality: str, pw_token: str = "") -> MediaResult:
    with httpx.Client(follow_redirects=False, trust_env=False) as client:
        return MediaResolver(client, pw_token=pw_token).resolve(url, quality)


@app.get("/")
def home():
    return JSONResponse(
        {"status": "active", "message": "Normal Download API is running.", "version": "1.0.0",
         "formats": ["mp4", "hls", "dash"], "drm_supported": False},
        headers=NO_CACHE,
    )


@app.get("/health")
def health():
    return JSONResponse({"status": "ok"}, headers=NO_CACHE)


@app.get("/download")
def download(request: Request, mpd_url: str | None = None, url: str | None = None,
             quality: str = "480", response: str = "redirect", pw_token: str = ""):
    api_key = os.getenv("DOWNLOAD_API_KEY", "")
    if api_key and not hmac.compare_digest(request.headers.get("x-api-key", "").encode(), api_key.encode()):
        raise ResolverError(401, "INVALID_API_KEY", "A valid X-API-Key header is required.")
    if not allowed_hosts():
        raise ResolverError(503, "NOT_CONFIGURED", "Set ALLOWED_MEDIA_HOSTS in the server environment.")
    if bool(mpd_url) == bool(url):
        raise ResolverError(400, "MISSING_OR_AMBIGUOUS_URL", "Supply either mpd_url or url.")
    # Reject a commonly malformed nested URL instead of silently losing its query.
    unexpected = set(request.query_params.keys()) - {"mpd_url", "url", "quality", "response", "pw_token"}
    if unexpected or any(len(request.query_params.getlist(key)) > 1 for key in request.query_params.keys()):
        raise ResolverError(400, "INVALID_QUERY", "Encode the complete media URL as one query parameter.")
    quality = quality.lower().strip()
    if quality.endswith("p"):
        quality = quality[:-1]
    if quality not in QUALITIES:
        raise ResolverError(400, "INVALID_QUALITY", "Use a supported video height, or best.")
    if response not in {"redirect", "json"}:
        raise ResolverError(400, "INVALID_RESPONSE_MODE", "Use response=redirect or response=json.")
    result = resolve_media(mpd_url or url or "", quality, pw_token)
    if response == "json":
        return JSONResponse(
            {"status": "success", "url": result.url, "download_url": result.url,
             "format": result.kind, "quality": result.quality,
             "quality_selected_by": "downloader" if result.kind != "mp4" else "source"},
            headers=NO_CACHE,
        )
    return RedirectResponse(result.url, status_code=307, headers=NO_CACHE)
