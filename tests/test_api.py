import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.testclient import TestClient

import app as service
import bot_client

BASE = "https://media.example.com"
CLEAR_MPD = b'<MPD xmlns="urn:mpeg:dash:schema:mpd:2011"><Period><AdaptationSet><Representation id="1" height="480"/></AdaptationSet></Period></MPD>'
PROTECTED_MPD = b'<MPD xmlns="urn:mpeg:dash:schema:mpd:2011"><Period><AdaptationSet><ContentProtection schemeIdUri="urn:example:protected"/></AdaptationSet></Period></MPD>'
CLEAR_HLS = b"#EXTM3U\n#EXT-X-TARGETDURATION:8\n#EXTINF:8,\npart.ts\n#EXT-X-ENDLIST\n"
ENCRYPTED_HLS = b'#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="key"\n#EXTINF:8,\npart.ts\n'


class ResolverTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict("os.environ", {"ALLOWED_MEDIA_HOSTS": "media.example.com", "DOWNLOAD_API_KEY": ""})
        self.dns = patch.object(service, "require_public_dns")
        self.env.start()
        self.dns.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.dns.stop)

    def resolve(self, path, routes):
        self.visited = []
        def handler(request):
            self.visited.append(str(request.url))
            result = routes[request.url.path]
            if callable(result):
                return result(request)
            return result
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            return service.MediaResolver(client).resolve(BASE + path, "480")

    def assert_error(self, code, path, routes):
        with self.assertRaises(service.ResolverError) as ctx:
            self.resolve(path, routes)
        self.assertEqual(ctx.exception.code, code)

    def test_clear_mpd_and_query(self):
        result = self.resolve("/master.mpd?key=a%2Bb&x=1", {"/master.mpd": httpx.Response(200, content=CLEAR_MPD)})
        self.assertEqual(result.url, BASE + "/master.mpd?key=a%2Bb&x=1")
        self.assertEqual(result.kind, "dash")

    def test_direct_mp4(self):
        def handler(request):
            self.assertEqual(request.headers.get("range"), "bytes=0-0")
            return httpx.Response(206, headers={"content-type": "video/mp4"}, content=b"x")
        self.assertEqual(self.resolve("/video.mp4", {"/video.mp4": handler}).kind, "mp4")

    def test_hls_master_with_audio(self):
        master = b'#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",URI="audio.m3u8"\n#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=854x480,AUDIO="a"\n480/index.m3u8\n'
        result = self.resolve("/master.m3u8", {
            "/master.m3u8": httpx.Response(200, content=master),
            "/audio.m3u8": httpx.Response(200, content=CLEAR_HLS),
            "/480/index.m3u8": httpx.Response(200, content=CLEAR_HLS),
        })
        self.assertEqual(result.url, BASE + "/master.m3u8")
        self.assertEqual(len(self.visited), 3)

    def test_protected_mpd(self):
        self.assert_error("ENCRYPTED_MEDIA", "/protected.mpd", {"/protected.mpd": httpx.Response(200, content=PROTECTED_MPD)})

    def test_encrypted_hls(self):
        self.assert_error("ENCRYPTED_MEDIA", "/media.m3u8", {"/media.m3u8": httpx.Response(200, content=ENCRYPTED_HLS)})

    def test_encrypted_child_of_master(self):
        master = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=100\nchild.m3u8\n"
        self.assert_error("ENCRYPTED_MEDIA", "/master.m3u8", {
            "/master.m3u8": httpx.Response(200, content=master),
            "/child.m3u8": httpx.Response(200, content=ENCRYPTED_HLS),
        })

    def test_explicit_protected_path(self):
        self.assert_error("PROTECTED_SOURCE", "/drm/video.mpd", {})
        self.assert_error("PROTECTED_SOURCE", "/%64rm/video.mpd", {})

    def test_upstream_403(self):
        self.assert_error("UPSTREAM_ACCESS_DENIED", "/master.mpd", {"/master.mpd": httpx.Response(403)})

    def test_upstream_404(self):
        self.assert_error("UPSTREAM_NOT_FOUND", "/master.mpd", {"/master.mpd": httpx.Response(404)})

    def test_unsafe_redirect(self):
        self.assert_error("HOST_NOT_ALLOWED", "/master.mpd", {"/master.mpd": httpx.Response(302, headers={"location": "https://untrusted.example.org/video.mpd"})})

    def test_redirect_within_allowlist(self):
        result = self.resolve("/master.mpd", {
            "/master.mpd": httpx.Response(302, headers={"location": "/other.mpd"}),
            "/other.mpd": httpx.Response(200, content=CLEAR_MPD),
        })
        self.assertEqual(result.url, BASE + "/other.mpd")

    def test_manifest_size_limit(self):
        self.assert_error("MANIFEST_TOO_LARGE", "/master.mpd", {"/master.mpd": httpx.Response(200, content=b"x" * (service.MAX_MANIFEST + 1))})

    def test_xml_dtd(self):
        self.assert_error("INVALID_MANIFEST", "/master.mpd", {"/master.mpd": httpx.Response(200, content=b'<!DOCTYPE MPD [<!ENTITY x "text">]><MPD>&x;</MPD>')})

    def test_html_is_not_video(self):
        self.assert_error("INVALID_MEDIA", "/video.mp4", {"/video.mp4": httpx.Response(200, headers={"content-type": "text/html"})})

    def test_invalid_scheme(self):
        with self.assertRaises(service.ResolverError):
            service.validate_url("http://media.example.com/video.mp4", check_dns=False)


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict("os.environ", {"ALLOWED_MEDIA_HOSTS": "media.example.com", "DOWNLOAD_API_KEY": ""})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(service.app)
        self.source = BASE + "/master.mpd?x=1&y=2"

    def test_health(self):
        self.assertEqual(self.client.get("/").json()["status"], "active")
        self.assertFalse(self.client.get("/").json()["drm_supported"])

    def test_redirect(self):
        with patch.object(service, "resolve_media", return_value=service.MediaResult(self.source, "dash", "480")) as mock:
            response = self.client.get("/download", params={"mpd_url": self.source, "quality": "480"}, follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.headers["location"], self.source)
        mock.assert_called_once_with(self.source, "480")

    def test_json(self):
        with patch.object(service, "resolve_media", return_value=service.MediaResult(self.source, "dash", "720")):
            response = self.client.get("/download", params={"url": self.source, "quality": "720p", "response": "json"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["download_url"], self.source)
        self.assertEqual(response.json()["quality"], "720")
        self.assertEqual(response.json()["quality_selected_by"], "downloader")

    def test_malformed_nested_query(self):
        response = self.client.get("/download?mpd_url=https://media.example.com/master.mpd?x=1&y=2&quality=480")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "INVALID_QUERY")

    def test_missing_url(self):
        self.assertEqual(self.client.get("/download").status_code, 400)

    def test_invalid_quality(self):
        self.assertEqual(self.client.get("/download", params={"mpd_url": self.source, "quality": "xxx"}).status_code, 400)

    def test_configured_secret(self):
        with patch.dict("os.environ", {"DOWNLOAD_API_KEY": "private-test-key"}):
            self.assertEqual(self.client.get("/download", params={"mpd_url": self.source}).status_code, 401)
            with patch.object(service, "resolve_media", return_value=service.MediaResult(self.source, "dash", "480")):
                response = self.client.get("/download", params={"mpd_url": self.source}, headers={"X-API-Key": "private-test-key"}, follow_redirects=False)
        self.assertEqual(response.status_code, 307)

    def test_origin_error_response(self):
        error = service.ResolverError(403, "UPSTREAM_ACCESS_DENIED", "Access denied.")
        with patch.object(service, "resolve_media", side_effect=error):
            response = self.client.get("/download", params={"url": self.source})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "UPSTREAM_ACCESS_DENIED")


class BotClientTests(unittest.TestCase):
    def test_url_encoding(self):
        source = BASE + "/master.mpd?x=1&y=a%2Bb"
        result = bot_client.build_api_url("https://api.example.com/", source, "480")
        self.assertEqual(parse_qs(urlsplit(result).query), {"mpd_url": [source], "quality": ["480"]})

    def test_quality(self):
        self.assertEqual(bot_client.yt_dlp_format("480p"), "bv*[height<=480]+ba/b[height<=480]")


if __name__ == "__main__":
    unittest.main()
