# Sumit Download API

A small FastAPI service for authorized, unencrypted MP4, HLS (M3U8) and MPEG-DASH (MPD) sources, designed for a Telegram downloader running on Heroku or another worker. It checks the origin and redirects the downloader to the original media URL. It does not host, decrypt, re-encode or merge a video on the Heroku API dyno.

## Deploy to Heroku

### Using the Heroku dashboard

1. Extract the ZIP and upload its contents to the root of your own GitHub repository, including `Procfile`, `app.json`, `.python-version` and `requirements.txt`.
2. In the Heroku dashboard, create a new Cedar-generation application and connect your GitHub repository under Deploy.
3. Under Settings → Config Vars, add `ALLOWED_MEDIA_HOSTS` with the exact comma-separated trusted media hostname(s) that you are authorized to use. For the normal PW media source previously supplied, use `d1d34p8vz63oiq.cloudfront.net`.
4. Optionally add `DOWNLOAD_API_KEY` with a long secret. Use the JSON-mode bot adapter if you configure this key.
5. Deploy the branch. Ensure the app has one enabled **web** dyno under Resources. Choose a dyno plan that fits your account.
6. Open the actual app URL listed in the dashboard. The root should report status active. Open /health for health checks or /docs for interactive API documentation.

Heroku auto-detects Python from the dependency file. If a buildpack needs to be set manually for a Cedar app, select the official Python buildpack `heroku/python`. No FFmpeg buildpack is needed for the API because the Telegram downloader performs media downloading and merging.

### Using the Heroku CLI

Run these commands from your own Git repository after logging in with the Heroku CLI. Replace YOUR-APP with your actual app name:

    heroku create YOUR-APP
    heroku config:set ALLOWED_MEDIA_HOSTS=d1d34p8vz63oiq.cloudfront.net
    heroku buildpacks:set heroku/python
    git add .
    git commit -m "Deploy normal download API"
    git push heroku HEAD:main
    heroku ps:scale web=1
    heroku open

An active Heroku account and appropriate dyno plan are required. This package does not create or bill a live app by itself.

## Endpoints

| Endpoint | Behavior |
| --- | --- |
| GET / | Service status and supported formats |
| GET /health | Health check |
| GET /download | Check source, return HTTP 307 redirect to original media |
| GET /download?response=json | Check source, return JSON containing download_url, format and requested quality |

Arguments to /download:
- mpd_url: complete HTTPS source URL (works for MP4, M3U8, and MPD). The alias url also works. Supply exactly one.
- quality: 144, 240, 360, 480, 540, 720, 1080, 1440, 2160, or best. Default: 480. The trailing p is also accepted.
- response: redirect (default) or json.

The full source URL must be encoded as a single query value. This matters when it contains its own & or ? parameters. The service does not rewrite source signatures, insert authorization parameters, impersonate a provider, or sidestep access restrictions.

    from bot_client import build_api_url
    link = build_api_url("https://YOUR-ACTUAL-APP-URL", media_url, "480")

Example structure (the hostnames are placeholders; use your actual Heroku app URL and an authorized media URL):
    https://YOUR-ACTUAL-APP-URL/download?mpd_url=https%3A%2F%2Fmedia.example.com%2Fvideo%2Fmaster.mpd&quality=480

## Bot integration

If your downloader already uses yt-dlp on an API URL and follows redirects, it can use the new domain and the encoded link above. Adaptive formats need the bot's yt-dlp format selector to enforce quality. The API preserves the master manifest so the downloader can choose a compatible audio/video pair.

For the recommended JSON flow, copy bot_client.py into your bot project:

    from bot_client import resolve_media, yt_dlp_format
    from yt_dlp import YoutubeDL

    result = resolve_media(
        "https://YOUR-ACTUAL-APP-URL",
        media_url,
        "480",
        api_key="",  # Load from your bot's environment if enabled.
    )
    options = {"format": yt_dlp_format("480"), "outtmpl": "downloads/%(id)s.%(ext)s", "merge_output_format": "mp4"}
    if result["format"] == "mp4":
        options.pop("format")  # Direct MP4 is already encoded at source quality.
    with YoutubeDL(options) as downloader:
        downloader.download([result["download_url"]])

The bot needs yt-dlp and FFmpeg for adaptive audio/video merging. Run the blocking example in a worker thread if the bot uses asyncio. JSON mode avoids forwarding your resolver secret to the media CDN. Your bot should create unique output paths and use its existing upload/cleanup flow.

Quality is a preference passed to the bot. In redirect mode, 480 is not enforced by the API. A direct MP4 keeps its source quality, and the adaptive format selector chooses the highest available rendition at or below the requested height. Missing compatible formats produce a downloader error. No transcoding is performed.

## Error responses

The API returns structured JSON with status, code and message. Common codes:

- HOST_NOT_ALLOWED: the origin or redirect target is not on the configured allowlist.
- UPSTREAM_ACCESS_DENIED (401/403): the origin denied access. Obtain a valid authorized source from the provider; this service does not circumvent CDN restrictions.
- PROTECTED_SOURCE / ENCRYPTED_MEDIA (422): protected path or manifest encryption indicators detected.
- TIMEOUT (504): origin timed out or validation exceeded the time budget.
- INVALID_QUERY (400): encode the entire source URL into one query parameter.
- UNSUPPORTED_FORMAT (415): input is not a supported media URL.

This resolver checks common encryption signaling (HLS key tags and DASH ContentProtection) and rejects explicitly DRM-designated paths. It does not perform a comprehensive forensic test of actual media payloads. Use it only for sources you are authorized to download and process.

## Design and limitations

The Heroku web dyno handles lightweight URL and manifest checks. The downloader fetches media directly from the provider, so large files do not flow through the Heroku web process. The service does not mint signed URLs or refresh tokens. Signed URLs may expire between validation and the actual downloader request. If this occurs, get a fresh authorized URL from the provider.

Only configured HTTPS media hosts are accepted, including checked redirects and HLS child playlists. Configure stable origins you trust; do not accept arbitrary user-provided hosts. Manifests are capped at 1 MiB, and inspection limits nesting/redirects and elapsed time. Dynamic references and encrypted sources are rejected. Very large or complex playlists may exceed inspection limits. The API cannot validate every remote segment or guarantee the downloader's own access.

Source queries may contain sensitive signatures. Avoid publishing them, avoid access logs that retain full query strings, and do not share these URLs with services outside your authorized workflow.

## Local development

    python -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    export ALLOWED_MEDIA_HOSTS=media.example.com
    uvicorn app:app --port 8000 --no-access-log

Run the offline tests:

    python -m unittest discover -s tests -v

Tests use simulated origins and do not download third-party media. Production deployment and real-source access depend on the domains and permissions you configure.
