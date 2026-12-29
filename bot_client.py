"""Example adapter for an existing Telegram downloader using yt-dlp."""
import json
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def build_api_url(api_base: str, media_url: str, quality: str = "480", *, json_mode: bool = False) -> str:
    params = {"mpd_url": media_url, "quality": str(quality)}
    if json_mode:
        params["response"] = "json"
    return api_base.rstrip("/") + "/download?" + urlencode(params)


def resolve_media(api_base: str, media_url: str, quality: str = "480", api_key: str = "") -> dict:
    endpoint = build_api_url(api_base, media_url, quality, json_mode=True)
    request = Request(endpoint, headers={"X-API-Key": api_key} if api_key else {})
    with urlopen(request, timeout=35) as response:
        return json.load(response)


def yt_dlp_format(quality: str = "480") -> str:
    quality = str(quality).lower().removesuffix("p")
    if quality == "best":
        return "bv*+ba/b"
    if not quality.isdigit() or not 1 <= int(quality) <= 2160:
        raise ValueError("Invalid height")
    # Prefer the best video and audio at or below the requested height.
    return f"bv*[height<={quality}]+ba/b[height<={quality}]"
