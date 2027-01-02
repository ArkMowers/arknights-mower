"""Proxy integration uses only temporary settings and loopback HTTP servers."""

import hashlib
import io
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from flask import Flask

from arknights_mower.utils import github_download as github
from arknights_mower.utils import network_settings as network
from arknights_mower.utils import (
    resource_pkg,
    resource_version,
    software_update,
)
from arknights_mower.utils import update_runtime as runtime
from arknights_mower.utils.maa_resource_update import (
    GITHUB_RESOURCE_ARCHIVE_URL,
    GITHUB_RESOURCE_VERSION_URL,
    download_resource_archive,
    get_github_resource_release,
)
from arknights_mower.utils.maa_update import (
    HTTPRangeReader,
    MaaUpdateError,
    ReleaseAsset,
    download_asset,
    extract_python_folder,
)
from arknights_mower.utils.software_update_worker import Worker
from arknights_mower.views.network import network_bp


class ProxySettingsBase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        for target, name, value in (
            (network, "settings_path", lambda: self.folder / "network.json"),
            (network, "_base_environment", None),
            (network, "_effective_settings", None),
            (urllib.request, "_opener", None),
        ):
            replacement = patch.object(target, name, value)
            replacement.start()
            self.addCleanup(replacement.stop)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for key in (
            *network._ENV_KEYS,
            network._BASE_ENV_KEY,
            "ALL_PROXY",
            "all_proxy",
        ):
            os.environ.pop(key, None)

    def save(self, http="", github_proxy=""):
        settings = network.save_settings(
            {"http_proxy": http, "github_proxy": github_proxy}
        )
        return settings

    def restart(self):
        network._effective_settings = None
        network.apply_http_proxy()


class ProxySettingsTests(ProxySettingsBase):
    def test_unconfigured_download_uses_second_default_station(self):
        url = resource_pkg.RESOURCE_ZIP_URL
        for first_failure in (
            requests.ConnectionError,
            requests.Timeout,
            403,
            429,
            503,
        ):
            with self.subTest(first_failure=first_failure):
                client = Mock()
                response = Mock()
                failed = Mock(status_code=first_failure)
                failed.raise_for_status.side_effect = requests.HTTPError()
                client.get.side_effect = [
                    requests.ConnectionError("direct unavailable"),
                    failed if isinstance(first_failure, int) else first_failure(),
                    response,
                ]
                actual, selected = github.request_download(
                    client, "get", url, timeout=3
                )
                self.assertIs(actual, response)
                self.assertEqual(selected, "https://gh-proxy.com/" + url)
                self.assertEqual(
                    [call.args[0] for call in client.get.call_args_list],
                    [url, "https://ghfast.top/" + url, "https://gh-proxy.com/" + url],
                )
                if isinstance(first_failure, int):
                    failed.close.assert_called_once_with()

    def test_default_stations_stop_after_all_connections_fail(self):
        client = Mock()
        client.get.side_effect = requests.Timeout("unavailable")
        with self.assertRaises(requests.Timeout):
            github.request_download(
                client, "get", resource_pkg.RESOURCE_ZIP_URL, proxy=""
            )
        self.assertEqual(client.get.call_count, 5)

    def test_unconfigured_download_uses_official_service_alternate_stations(self):
        url = resource_pkg.RESOURCE_ZIP_URL
        expected = [
            url,
            "https://ghfast.top/" + url,
            "https://gh-proxy.com/" + url,
            "https://gh-proxy.org/" + url,
            "https://edgeone.gh-proxy.org/" + url,
        ]
        for index in (3, 4):
            with self.subTest(station=expected[index]):
                client = Mock()
                response = Mock()
                client.get.side_effect = [requests.Timeout()] * index + [response]
                actual, selected = github.request_download(client, "get", url, proxy="")
                self.assertIs(actual, response)
                self.assertEqual(selected, expected[index])
                self.assertEqual(
                    [call.args[0] for call in client.get.call_args_list],
                    expected[: index + 1],
                )

    def test_connection_test_reports_selected_station_and_requires_token(self):
        app = Flask(__name__)
        app.token = "local-test-token"
        app.register_blueprint(network_bp)
        client = app.test_client()
        response = requests.Response()
        response.status_code = 200
        response._content_consumed = True
        with patch("requests.Session.head") as head:
            for token in ("", "invalid-token"):
                denied = client.post(
                    "/network/test", headers={"token": token, "X-Mower-Settings": "1"}
                )
                self.assertEqual(denied.status_code, 403)
            head.assert_not_called()
            head.side_effect = [requests.Timeout()] * 4 + [response]
            result = client.post(
                "/network/test",
                headers={"token": app.token, "X-Mower-Settings": "1"},
            ).get_json()
        self.assertTrue(result["results"][0]["ok"])
        self.assertEqual(
            result["results"][0]["message"],
            "默认站点 edgeone.gh-proxy.org 回退连接成功",
        )

    def test_unconfigured_download_retries_connection_failure_via_default_station(self):
        url = resource_pkg.RESOURCE_ZIP_URL
        response = Mock()
        response.raise_for_status.return_value = None
        client = Mock()
        client.get.side_effect = [requests.ConnectionError("offline"), response]
        actual, selected = github.request_download(client, "get", url, timeout=3)
        self.assertIs(actual, response)
        self.assertEqual(selected, "https://ghfast.top/" + url)
        self.assertEqual(
            [call.args[0] for call in client.get.call_args_list],
            [url, "https://ghfast.top/" + url],
        )

    def test_custom_station_and_missing_asset_do_not_use_default_station(self):
        url = resource_pkg.RESOURCE_ZIP_URL
        client = Mock()
        client.get.side_effect = requests.ConnectionError("offline")
        with self.assertRaises(requests.ConnectionError):
            github.request_download(client, "get", url, proxy="https://custom.test/")
        client.get.assert_called_once_with("https://custom.test/" + url)
        response = requests.Response()
        response.status_code = 404
        response.url = url
        response._content_consumed = True
        client.get.reset_mock(side_effect=True)
        client.get.return_value = response
        with self.assertRaises(requests.HTTPError):
            github.request_download(client, "get", url, proxy="")
        client.get.assert_called_once_with(url)

    def test_settings_round_trip_and_clear(self):
        self.assertEqual(
            network.get_settings(),
            {"http_proxy": "", "github_proxy": "", "github_token": ""},
        )
        self.save(" http://127.0.0.1:7897/ ", " https://ghfast.top ")
        self.assertEqual(
            network.get_settings(),
            {
                "http_proxy": "http://127.0.0.1:7897",
                "github_proxy": "https://ghfast.top/",
                "github_token": "",
            },
        )
        self.assertEqual(github.get_proxy(), "https://ghfast.top/")
        self.save()
        self.assertEqual(github.get_proxy(), "")

    def test_invalid_settings_do_not_replace_previous_values(self):
        self.save(github_proxy="https://ghfast.top")
        for value in (
            None,
            123,
            "file:///tmp/proxy",
            "https://user:pass@example.test/",
            "https://example.test/?url=",
            "https://example.test/#x",
            "https://example.test:bad",
            "https://example.test/https://github.com/a/b",
            "https://example.test/a b",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.save(github_proxy=value)
            self.assertEqual(github.get_proxy(), "https://ghfast.top/")
        for value in (
            None,
            "socks4://localhost:1080",
            "socks5h://localhost",
            "http://localhost/path",
            "http://localhost:0",
            "http://localhost:65536",
            "socks5://localhost:0",
            "socks5h://user:password@localhost:1080",
        ):
            with self.subTest(http=value), self.assertRaises(ValueError):
                self.save(http=value)

    def test_settings_shared_between_named_instances(self):
        from arknights_mower.utils import path

        with (
            patch.object(path, "_data_dir", self.folder),
            patch.object(path, "global_space", "one"),
        ):
            first = network.get_path("@app/config/network.json", space="")
            with patch.object(path, "global_space", "two"):
                second = network.get_path("@app/config/network.json", space="")
        self.assertEqual(first, second)
        self.assertEqual(first, self.folder / "config/network.json")

    def test_file_urls_rewritten_once_and_other_urls_unchanged(self):
        self.save(github_proxy="https://proxy.example.test/download/")
        for url in (
            resource_pkg.RESOURCE_ZIP_URL,
            resource_version.RESOURCE_VERSION_URL,
            "https://github.com/ArkMowers/arknights-mower/archive/refs/heads/alpha.zip",
            "https://codeload.github.com/ArkMowers/MowerResource/zip/main",
            GITHUB_RESOURCE_ARCHIVE_URL,
            GITHUB_RESOURCE_VERSION_URL,
            "https://github.com/MaaAssistantArknights/MaaAssistantArknights/releases/download/v1/maa.zip",
        ):
            with self.subTest(url=url):
                rewritten = github.download_url(url)
                self.assertEqual(
                    rewritten, "https://proxy.example.test/download/" + url
                )
                self.assertEqual(github.download_url(rewritten), rewritten)
        for url in (
            "https://api.github.com/repos/ArkMowers/arknights-mower/releases",
            "https://example.test/github.com/file.zip",
            "http://127.0.0.1:8000/screenshot",
            "https://github.com.example.test/a/b",
            "https://user:secret@github.com/a/b",
        ):
            with self.subTest(url=url):
                self.assertEqual(github.download_url(url), url)

    def test_http_proxy_is_inherited_by_sessions_and_children_and_bypasses_local(self):
        os.environ["no_proxy"] = "existing.example.test"
        session = requests.Session()  # MAA creates long-lived sessions too.
        self.addCleanup(session.close)
        self.save("http://127.0.0.1:7897", "https://ghfast.top")
        proxies = session.merge_environment_settings(
            "https://api.maa.plus/version", {}, False, True, None
        )["proxies"]
        self.assertEqual(proxies["https"], "http://127.0.0.1:7897")
        for url in (
            "http://127.0.0.1:54768/status",
            "http://localhost/test",
            "http://[::1]/test",
        ):
            self.assertEqual(requests.utils.get_environ_proxies(url), {})
        self.assertEqual(
            requests.utils.get_environ_proxies("https://existing.example.test/test")[
                "https"
            ],
            "http://127.0.0.1:7897",
        )
        inherited = subprocess.check_output(
            [sys.executable, "-c", "import os; print(os.environ['https_proxy'])"],
            text=True,
        ).strip()
        self.assertEqual(inherited, "http://127.0.0.1:7897")

    def test_global_setting_replaces_all_startup_proxy_variables(self):
        for key in network._PROXY_ENV_KEYS:
            os.environ[key] = "http://old.example.invalid:9999"
        os.environ["NO_PROXY"] = "*"
        self.save("http://127.0.0.1:7897")
        for key in network._PROXY_ENV_KEYS:
            self.assertEqual(os.environ[key], "http://127.0.0.1:7897")
        self.assertNotIn("*", os.environ["NO_PROXY"])
        self.assertEqual(
            requests.utils.get_environ_proxies("https://api.deepseek.com")["https"],
            "http://127.0.0.1:7897",
        )

    def test_clear_restores_launch_environment_even_after_restart(self):
        os.environ["https_proxy"] = "http://original.example.test:8080"
        self.save("http://127.0.0.1:7897")
        # Simulate a restarted child that inherited the active proxy and baseline.
        network._base_environment = network._effective_settings = None
        network.apply_http_proxy()
        self.save()
        self.assertEqual(os.environ["https_proxy"], "http://original.example.test:8080")
        self.assertNotIn("http_proxy", os.environ)

    def test_saving_new_proxies_updates_subsequent_connections(self):
        self.save("http://127.0.0.1:7897", "https://old.example.test/")
        network.save_settings(
            {
                "http_proxy": "http://localhost:8888",
                "github_proxy": "https://new.example.test/",
            }
        )
        network.apply_http_proxy()
        self.assertEqual(os.environ["https_proxy"], "http://localhost:8888")
        self.assertEqual(github.get_proxy(), "https://new.example.test/")

    def test_disabled_setting_preserves_system_proxy_discovery(self):
        self.save()
        self.assertNotIn("no_proxy", os.environ)
        self.assertNotIn("NO_PROXY", os.environ)

    def test_existing_process_syncs_settings_from_another_instance(self):
        self.save("http://127.0.0.1:7897")
        initialization = (
            "import os\nfrom pathlib import Path\n"
            "from arknights_mower.utils import network_settings as n\n"
            f"n.settings_path=lambda:Path({str(network.settings_path())!r})\n"
            "n.start_proxy_sync()\n"
        )
        script = (
            initialization
            + "print(os.environ['https_proxy'],flush=True)\ninput()\n"
            + "import time\ndeadline=time.monotonic()+5\n"
            + "while os.environ['https_proxy'] != 'http://localhost:8888' and time.monotonic()<deadline: time.sleep(0.05)\n"
            + "print(os.environ['https_proxy'])\nn._sync_stop.set()\n"
        )
        process = subprocess.Popen(
            [sys.executable, "-c", script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertEqual(process.stdout.readline().strip(), "http://127.0.0.1:7897")
            network.save_settings(
                {"http_proxy": "http://localhost:8888", "github_proxy": ""}
            )
            output, error = process.communicate("continue\n", timeout=5)
            self.assertEqual(process.returncode, 0, error)
            self.assertEqual(output.strip(), "http://localhost:8888")
            fresh = subprocess.check_output(
                [
                    sys.executable,
                    "-c",
                    initialization + "print(os.environ['https_proxy'])",
                ],
                text=True,
            )
            self.assertEqual(fresh.strip(), "http://localhost:8888")
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()

    def test_routes_save_validate_and_authenticate(self):
        app = Flask(__name__)
        app.token = "local-test-token"
        app.register_blueprint(network_bp)
        client = app.test_client()
        headers = {"token": app.token, "X-Mower-Settings": "1"}
        self.assertEqual(client.get("/network/settings").status_code, 403)
        data = {"http_proxy": "", "github_proxy": "https://ghfast.top"}
        self.assertEqual(
            client.post(
                "/network/settings", json=data, headers={"token": app.token}
            ).status_code,
            403,
        )
        self.assertEqual(
            client.post(
                "/network/settings",
                json=data,
                headers={**headers, "token": "wrong", "Origin": "https://example.test"},
            ).status_code,
            403,
        )
        response = client.post("/network/settings", json=data, headers=headers)
        self.assertTrue(response.get_json()["ok"])
        self.assertEqual(
            client.get("/network/settings", headers=headers).get_json()["github_proxy"],
            "https://ghfast.top/",
        )
        for bad in (
            [],
            {"http_proxy": ""},
            {"http_proxy": "http://localhost/path", "github_proxy": ""},
        ):
            self.assertEqual(
                client.post("/network/settings", json=bad, headers=headers).status_code,
                400,
            )
        self.assertEqual(network.get_settings()["github_proxy"], "https://ghfast.top/")

    def test_copilot_set_requires_token_before_network_and_preserves_member_order(self):
        app = Flask(__name__)
        app.token = "local-test-token"
        app.register_blueprint(network_bp)
        client = app.test_client()
        with patch("arknights_mower.views.network.requests.get") as get:
            for method in (client.get, client.head):
                for headers in ({}, {"token": "wrong"}):
                    self.assertEqual(
                        method(
                            "/network/maa-copilot-set/123", headers=headers
                        ).status_code,
                        403,
                    )
            get.assert_not_called()
            get.return_value.json.return_value = {
                "status_code": 200,
                "data": {"copilot_ids": [456, 789, 456]},
            }
            response = client.get(
                "/network/maa-copilot-set/123", headers={"token": app.token}
            )
            self.assertEqual(response.get_json(), {"ids": ["456", "789", "456"]})
            get.assert_called_once_with(
                "https://prts.maa.plus/set/get", params={"id": 123}, timeout=30
            )

            get.reset_mock()
            self.assertEqual(
                client.head(
                    "/network/maa-copilot-set/123", headers={"token": app.token}
                ).status_code,
                200,
            )
            get.assert_called_once_with(
                "https://prts.maa.plus/set/get", params={"id": 123}, timeout=30
            )

    def test_copilot_set_returns_large_sets_and_marks_invalid_member_positions(self):
        app = Flask(__name__)
        app.token = "local-test-token"
        app.register_blueprint(network_bp)
        ids = list(range(1, 34))
        with patch("arknights_mower.views.network.requests.get") as get:
            get.return_value.json.return_value = {
                "data": {"copilot_ids": [True, -1, 1.5, "https://other.test", *ids, 1]}
            }
            response = app.test_client().get(
                "/network/maa-copilot-set/123", headers={"token": app.token}
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.get_json()["ids"], [None] * 4 + [str(i) for i in ids] + ["1"]
            )

    def test_copilot_set_rejects_missing_member_list_or_upstream_failure(self):
        app = Flask(__name__)
        app.token = "local-test-token"
        app.register_blueprint(network_bp)
        client = app.test_client()
        for payload in (
            {},
            {"data": {"copilot_ids": []}},
            {"status_code": 400, "data": {"copilot_ids": [456]}},
        ):
            with self.subTest(payload=payload):
                with patch("arknights_mower.views.network.requests.get") as get:
                    get.return_value.json.return_value = payload
                    response = client.get(
                        "/network/maa-copilot-set/123", headers={"token": app.token}
                    )
                    self.assertEqual(response.status_code, 502)
                    self.assertNotIn("ids", response.get_json())
        with patch(
            "arknights_mower.views.network.requests.get", side_effect=requests.Timeout
        ):
            self.assertEqual(
                client.get(
                    "/network/maa-copilot-set/123", headers={"token": app.token}
                ).status_code,
                502,
            )

    def test_copilot_download_uses_fixed_backend_endpoint_without_forwarding_token(
        self,
    ):
        app = Flask(__name__)
        app.token = "local-test-token"
        app.register_blueprint(network_bp)
        client = app.test_client()
        self.assertEqual(client.get("/network/maa-copilot/123").status_code, 403)
        self.save("http://127.0.0.1:7897", "https://unused.example.test/")
        payload = {"data": {"content": '{"title":"fixture"}'}}
        with patch("arknights_mower.views.network.requests.get") as get:
            get.return_value.json.return_value = payload
            response = client.get(
                "/network/maa-copilot/123", headers={"token": app.token}
            )
            self.assertEqual(response.get_json(), payload)
            get.assert_called_once_with(
                "https://prts.maa.plus/copilot/get/123", timeout=30
            )
        with patch(
            "arknights_mower.views.network.requests.get", side_effect=requests.Timeout
        ):
            self.assertEqual(
                client.get(
                    "/network/maa-copilot/123", headers={"token": app.token}
                ).status_code,
                502,
            )


class LocalProxyIntegrationTests(ProxySettingsBase):
    def start_server(self, body, headers_seen=None, methods_seen=None, redirects=None):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_HEAD(self):
                self.do_GET()

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.do_GET()

            def do_GET(self):
                seen.append(self.path)
                if methods_seen is not None:
                    methods_seen.append(self.command)
                if redirects and self.path in redirects:
                    self.send_response(302)
                    self.send_header("Location", redirects[self.path])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if headers_seen is not None:
                    headers_seen.append(dict(self.headers))
                payload = body(self.path)
                range_header = self.headers.get("Range")
                if range_header:
                    start, end = map(
                        int, range_header.removeprefix("bytes=").split("-")
                    )
                    total = len(payload)
                    payload = payload[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                else:
                    self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}", seen

    def test_resource_package_uses_default_station_after_direct_connection_failure(
        self,
    ):
        station, seen = self.start_server(lambda path: b"fixture resource")
        self.save()
        direct_get = requests.get

        def get(url, **kwargs):
            if url in (resource_pkg.RESOURCE_UPDATE_URL, resource_pkg.RESOURCE_ZIP_URL):
                raise requests.ConnectionError("GitHub unavailable")
            if not url.startswith(station + "/"):
                raise AssertionError(f"Unexpected non-fixture request: {url}")
            return direct_get(url, **kwargs)

        with (
            patch.object(github, "FALLBACK_PROXIES", (station + "/",)),
            patch.object(requests, "get", side_effect=get),
        ):
            self.assertEqual(resource_pkg.download_resource_pkg(), b"fixture resource")
        self.assertEqual(
            seen,
            [
                "/" + resource_pkg.RESOURCE_UPDATE_URL,
                "/" + resource_pkg.RESOURCE_ZIP_URL,
            ],
        )

    def test_maa_program_resource_and_range_downloads_use_github_station(self):
        def body(path):
            if path.endswith("version.json"):
                return b'{"last_updated":"2026-09-05 10:00:00.000","activity":{"name":"fixture"}}'
            return b"fixture"

        proxy, seen = self.start_server(body)
        self.save(github_proxy=proxy)
        release = get_github_resource_release()
        download_resource_archive(release, self.folder / "resource.zip")
        url = "https://github.com/MaaAssistantArknights/MaaAssistantArknights/releases/download/v1/maa.zip"
        asset = ReleaseAsset(name="maa.zip", url=url, size=7)
        download_asset(asset, self.folder / "maa.zip")
        with HTTPRangeReader(url) as reader:
            self.assertEqual(reader.read(3), b"fix")
        self.assertEqual(
            seen,
            [
                "/" + GITHUB_RESOURCE_VERSION_URL,
                "/" + GITHUB_RESOURCE_ARCHIVE_URL,
                "/" + url,
                "/" + url,
                "/" + url,
            ],
        )

    def test_connection_test_checks_download_route_without_forwarding_credentials(self):
        from arknights_mower.views import network as view

        headers_seen, methods_seen = [], []
        proxy, seen = self.start_server(
            lambda path: b"download fixture", headers_seen, methods_seen
        )
        self.save(http=proxy, github_proxy="http://download.example.invalid/")
        app = Flask(__name__)
        app.token = "private-local-token"
        app.register_blueprint(network_bp)
        client = app.test_client()
        self.assertEqual(client.post("/network/test").status_code, 403)
        headers = {"token": app.token, "X-Mower-Settings": "1"}
        self.assertEqual(
            client.post(
                "/network/test",
                headers={**headers, "token": "wrong", "Origin": "https://other.test"},
            ).status_code,
            403,
        )
        result = client.post("/network/test", headers=headers).get_json()
        self.assertTrue(result["ok"])
        self.assertEqual([item["ok"] for item in result["results"]], [True])
        self.assertCountEqual(
            seen,
            [
                "http://download.example.invalid/" + view.FILE_TEST_URL,
            ],
        )
        self.assertEqual(methods_seen, ["HEAD"])
        self.assertEqual(view.FILE_TEST_URL, resource_pkg.RESOURCE_ZIP_URL)
        for item in result["results"]:
            self.assertGreaterEqual(item["elapsed_ms"], 0)
        self.assertEqual(result["settings"], network.get_settings())
        for sent in headers_seen:
            self.assertNotIn("token", {key.lower() for key in sent})
            self.assertNotIn("authorization", {key.lower() for key in sent})

        head = Mock(side_effect=requests.Timeout)
        download = view.request_download

        def timeout(session, *args, **kwargs):
            with patch.object(session, "head", head):
                return download(session, *args, **kwargs)

        with patch.object(view, "request_download", timeout):
            result = client.post("/network/test", headers=headers).get_json()
        head.assert_called_once()
        self.assertEqual(head.call_args.kwargs["timeout"], (10, 10))
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["results"]), 1)
        failure = result["results"][0]
        self.assertIs(failure["ok"], False)
        self.assertIn("超时", failure["message"])

    def test_connection_test_follows_redirects_without_requesting_body(self):
        from arknights_mower.views.network import _probe_connection

        methods = []
        url, paths = self.start_server(
            lambda path: b"<html>No JSON validation for connectivity</html>",
            methods_seen=methods,
            redirects={"/download": "/asset"},
        )
        result = _probe_connection("fixture", url + "/download", None)
        self.assertTrue(result["ok"])
        self.assertEqual(paths, ["/download", "/asset"])
        self.assertEqual(methods, ["HEAD", "HEAD"])

    def test_connection_test_distinguishes_connect_and_response_timeouts(self):
        from arknights_mower.views.network import _probe_connection

        for error, message in (
            (requests.ConnectTimeout, "建立连接超过 10 秒"),
            (requests.ReadTimeout, "下载接口响应超过 10 秒"),
        ):
            with (
                self.subTest(error=error),
                patch("requests.Session.head", side_effect=error),
            ):
                result = _probe_connection("fixture", "https://github.com/", None)
                self.assertFalse(result["ok"])
                self.assertIn(message, result["message"])

    def test_connection_test_reports_http_errors(self):
        from arknights_mower.views.network import _probe_connection

        with patch("requests.Session.head", side_effect=requests.HTTPError("404")):
            result = _probe_connection("fixture", "https://github.com/", None)
        self.assertFalse(result["ok"])
        self.assertIn("连接失败", result["message"])

    def test_resource_and_raw_version_downloads_use_site(self):
        proxy, seen = self.start_server(
            lambda path: b'{"res_version":"v2026.09.05-test"}'
        )
        self.save(github_proxy=proxy)
        self.assertIsNotNone(resource_pkg.download_resource_pkg())
        self.assertIsNotNone(resource_version._fetch_remote_version_json())
        self.assertEqual(
            seen,
            [
                "/" + resource_pkg.RESOURCE_UPDATE_URL,
                "/" + resource_pkg.RESOURCE_ZIP_URL,
                "/" + resource_version.RESOURCE_VERSION_URL,
            ],
        )

    def test_github_site_can_be_reached_through_global_http_proxy(self):
        proxy, seen = self.start_server(lambda path: b"fixture resource")
        self.save(http=proxy, github_proxy="http://download.example.invalid/")
        self.assertEqual(resource_pkg.download_resource_pkg(), b"fixture resource")
        self.assertEqual(
            seen,
            [
                "http://download.example.invalid/" + resource_pkg.RESOURCE_UPDATE_URL,
                "http://download.example.invalid/" + resource_pkg.RESOURCE_ZIP_URL,
            ],
        )

    def test_global_proxy_reaches_maa_and_urllib_on_non_github_hosts(self):
        proxy, seen = self.start_server(
            lambda path: (
                b'{"last_updated":"2026-09-05 10:00:00.000000","activity":{"name":"test"}}'
            )
        )
        session = requests.Session()
        self.addCleanup(session.close)
        self.save(http=proxy, github_proxy="https://unused.example.test/")
        # HTTP fixture avoids external TLS while exercising the real MAA session.
        with patch(
            "arknights_mower.utils.maa_resource_update.GITHUB_RESOURCE_VERSION_URL",
            "http://maa.example.invalid/version.json",
        ):
            result = get_github_resource_release(session)
        self.assertEqual(result.url, GITHUB_RESOURCE_ARCHIVE_URL)
        with urllib.request.urlopen(
            "http://mower.example.invalid/check", timeout=3
        ) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(
            seen,
            [
                "http://maa.example.invalid/version.json",
                "http://mower.example.invalid/check",
            ],
        )

    def test_detached_release_worker_downloads_through_site_and_checks_digest(self):
        buf = io.BytesIO()
        executable = "mower.exe" if sys.platform == "win32" else "mower"
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr(f"mower/{executable}", "fixture")
            archive.writestr(
                "mower/_internal/arknights_mower/utils/update_runtime.py", "# fixture"
            )
        data = buf.getvalue()
        proxy, seen = self.start_server(lambda path: data)
        package_url = "https://github.com/ArkMowers/arknights-mower/releases/download/v4.2.0/package.zip"
        job = {
            "id": "proxy-test",
            "root": str(self.folder / "install"),
            "state_dir": str(self.folder / "state"),
            "version": "v4.2.0",
            "deployment": "release",
            "background": False,
            "proxy": "",
            "github_proxy": proxy,
            "asset": {
                "name": "package.zip",
                "url": package_url,
                "sha256": hashlib.sha256(data).hexdigest(),
            },
        }
        job_path = self.folder / "job/job.json"
        runtime.write_json(job_path, job)
        worker = Worker(job_path)
        worker.prepare_package()
        self.assertEqual((worker.prepared / executable).read_text(), "fixture")
        self.assertEqual(seen, ["/" + package_url])
        worker.job["asset"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            worker.prepare_package()

    def test_source_updater_copies_proxy_helper_and_global_settings(self):
        root = self.folder / "source"
        root.mkdir()
        state = self.folder / "state"
        network.save_settings(
            {
                "http_proxy": "http://127.0.0.1:7897",
                "github_proxy": "https://ghfast.top/",
                "github_token": "github_pat_test",
            }
        )
        plan = {
            "deployment": "source",
            "channel": "dev",
            "version": "alpha@test",
            "proxy": "http://old.example.test:80",
        }
        with (
            patch.object(runtime, "installation_root", return_value=root),
            patch.object(runtime, "state_dir", return_value=state),
            patch.object(software_update, "info", return_value={"blockers": []}),
            patch.object(
                software_update,
                "source_tools",
                return_value={"git": "git", "base_python": sys.executable},
            ),
            patch.object(subprocess, "check_output", return_value=b""),
            patch.object(subprocess, "Popen", return_value=Mock(pid=os.getpid())),
        ):
            result = software_update.start_job(plan)
        work = state / "jobs" / result["id"]
        job = runtime.read_json(work / "job.json")
        self.assertEqual(job["proxy"], "http://127.0.0.1:7897")
        self.assertEqual(job["github_proxy"], "https://ghfast.top/")
        self.assertNotIn("github_token", job)
        self.assertEqual(job["network_settings_path"], str(network.settings_path()))
        self.assertNotIn("github_pat_test", (work / "job.json").read_text())
        self.assertTrue((work / "github_download.py").is_file())
        # Copied worker must import without access to the application package.
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                f"import sys; sys.path.insert(0, {str(work)!r}); import software_update_worker",
            ],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()


class GithubTokenTests(ProxySettingsBase):
    def token_settings(self):
        return network.save_settings(
            {
                "http_proxy": "",
                "github_proxy": "https://mirror.invalid/",
                "github_token": "github_pat_test",
            }
        )

    def test_saved_token_bypasses_every_mirror_and_preserves_headers(self):
        self.token_settings()
        for url in (
            resource_pkg.RESOURCE_ZIP_URL,
            resource_version.RESOURCE_VERSION_URL,
            GITHUB_RESOURCE_ARCHIVE_URL,
            "https://codeload.github.com/ArkMowers/MowerResource/zip/main",
        ):
            with self.subTest(url=url):
                client = Mock()
                headers = {"Range": "bytes=0-9"}
                response, selected = github.request_download(
                    client, "get", url, headers=headers, timeout=3
                )
                self.assertEqual(selected, url)
                self.assertIs(response, client.get.return_value)
                self.assertEqual(
                    client.get.call_args.kwargs["headers"],
                    {"Range": "bytes=0-9", "Authorization": "Bearer github_pat_test"},
                )
                self.assertEqual(headers, {"Range": "bytes=0-9"})
                self.assertEqual(github.download_urls(url), (url,))
                client.get.assert_called_once()

    def test_failed_authenticated_download_never_tries_a_mirror(self):
        self.token_settings()
        for failure in (requests.ConnectionError(), requests.Timeout(), 401, 403, 503):
            client = Mock()
            if isinstance(failure, int):
                client.get.return_value.status_code = failure
                client.get.return_value.raise_for_status.side_effect = (
                    requests.HTTPError()
                )
            else:
                client.get.side_effect = failure
            with self.assertRaises(requests.RequestException):
                github.request_download(client, "get", resource_pkg.RESOURCE_ZIP_URL)
            client.get.assert_called_once()

    def test_token_only_goes_to_exact_official_https_hosts(self):
        self.token_settings()
        for url in (
            "http://github.com/a",
            "https://github.com:444/a",
            "https://user@github.com/a",
            "https://github.com.attacker.test/a",
            "https://mirror.invalid/https://github.com/a",
            "https://api.maa.plus/a",
            "https://mirrorchyan.com/a",
            "https://release-assets.githubusercontent.com/a",
        ):
            client = Mock()
            github.request_github(client, "get", url, headers={"Range": "bytes=0-9"})
            self.assertNotIn("Authorization", client.get.call_args.kwargs["headers"])
        client = Mock()
        github.request_github(
            client, "get", "https://api.github.com/repos/ArkMowers/MowerResource"
        )
        self.assertEqual(
            client.get.call_args.kwargs["headers"]["Authorization"],
            "Bearer github_pat_test",
        )

    def test_requests_redirect_removes_token_before_external_cdn(self):
        seen = []

        class Adapter(requests.adapters.BaseAdapter):
            def send(self, request, **kwargs):
                seen.append(request)
                response = requests.Response()
                response.request = request
                response.url = request.url
                response._content = b""
                response._content_consumed = True
                response.status_code = 302 if len(seen) == 1 else 200
                if len(seen) == 1:
                    response.headers["Location"] = "https://cdn.example.test/file"
                return response

            def close(self):
                pass

        with requests.Session() as client:
            client.trust_env = False
            client.mount("https://", Adapter())
            response, _ = github.request_download(
                client, "get", resource_pkg.RESOURCE_ZIP_URL, token="github_pat_test"
            )
            response.close()
        self.assertEqual(seen[0].headers["Authorization"], "Bearer github_pat_test")
        self.assertNotIn("Authorization", seen[1].headers)

    def test_maa_python_zip_uses_signed_get_ranges_with_token(self):
        self.token_settings()
        url = "https://github.com/owner/repo/releases/download/v1/win-arm64.zip"
        cdn = "https://objects.githubusercontent.com/asset?signature=fixture"
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("Python/asst/__init__.py", "VALUE = 1")
            archive.writestr("resource/large.dat", bytes(1024 * 1024))
        payload = data.getvalue()
        seen = []

        def send(request, **kwargs):
            seen.append(request)
            response = requests.Response()
            response.request = request
            response.url = request.url
            response.raw = io.BytesIO()
            if request.url == url:
                response.status_code = 302
                response.headers["Location"] = cdn
            elif request.method == "HEAD":
                response.status_code = 401
            else:
                self.assertEqual(request.url, cdn)
                self.assertTrue(kwargs["stream"])
                start, end = map(
                    int, request.headers["Range"].removeprefix("bytes=").split("-")
                )
                body = payload[start : end + 1]
                response.status_code = 206
                response.headers["Content-Range"] = (
                    f"bytes {start}-{end}/{len(payload)}"
                )
                response.headers["Content-Length"] = str(len(body))
                response.raw = io.BytesIO(body)
            return response

        with requests.Session() as client:
            client.trust_env = False
            with patch.object(client.get_adapter(url), "send", side_effect=send):
                downloaded = extract_python_folder(
                    ReleaseAsset("win-arm64.zip", url, len(payload)),
                    self.folder,
                    client,
                )
        self.assertEqual(seen[0].headers["Authorization"], "Bearer github_pat_test")
        self.assertEqual(seen[0].headers["Range"], "bytes=0-0")
        for request in seen[1:]:
            self.assertEqual(request.url, cdn)
            self.assertEqual(request.method, "GET")
            self.assertNotIn("Authorization", request.headers)
        self.assertLess(downloaded, len(payload))
        self.assertEqual(
            (self.folder / "Python/asst/__init__.py").read_bytes(), b"VALUE = 1"
        )
        self.assertFalse((self.folder / "resource").exists())

    def test_maa_zip_accepts_outer_whitespace_in_content_range(self):
        self.token_settings()
        url = "https://github.com/owner/repo/releases/download/v1/win-arm64.zip"
        probe, block = requests.Response(), requests.Response()
        for response, body in ((probe, b"a"), (block, b"abc")):
            response.url = url
            response.status_code = 206
            response.raw = io.BytesIO(body)
        probe.headers["Content-Range"] = " bytes 0-0/3\t"
        block.headers["Content-Range"] = "\tbytes 0-2/3 "
        client = Mock()
        client.get.side_effect = [probe, block]
        with HTTPRangeReader(url, client) as reader:
            self.assertEqual(reader.length, 3)
            self.assertEqual(reader.read(), b"abc")

    def test_maa_zip_reports_redirect_limit_without_echoing_url(self):
        self.token_settings()
        response = requests.Response()
        response.status_code = 302
        response.url = "https://objects.githubusercontent.com/asset?signature=fixture"
        client = Mock()
        client.get.side_effect = requests.TooManyRedirects(
            response.url, response=response
        )
        with self.assertRaises(MaaUpdateError) as caught:
            HTTPRangeReader("https://github.com/owner/repo/file.zip", client)
        self.assertIn("TooManyRedirects", str(caught.exception))
        self.assertNotIn("302", str(caught.exception))
        self.assertNotIn("signature", str(caught.exception))

    def test_maa_zip_rejects_bad_probes_without_reading_body_or_echoing_url(self):
        self.token_settings()
        for status, content_range in (
            (200, ""),
            (206, "bytes 0-1/123"),
            (206, "bytes 0-0/*"),
            (206, "bytes 0-0/0"),
            (401, ""),
        ):
            with self.subTest(status=status, content_range=content_range):
                response = requests.Response()
                response.url = (
                    "https://objects.githubusercontent.com/asset?signature=fixture"
                )
                response.status_code = status
                response.headers["Content-Range"] = content_range
                response.raw = Mock()
                client = Mock()
                client.get.return_value = response
                with self.assertRaises(MaaUpdateError) as caught:
                    HTTPRangeReader("https://github.com/owner/repo/file.zip", client)
                self.assertNotIn("signature", str(caught.exception))
                if status == 401:
                    self.assertIn("401", str(caught.exception))
                response.raw.read.assert_not_called()
                response.raw.stream.assert_not_called()
                response.raw.close.assert_called_once()

    def test_maa_zip_rejects_changed_total_before_reading_range(self):
        self.token_settings()
        url = "https://github.com/owner/repo/releases/download/v1/win-arm64.zip"
        probe, block = requests.Response(), requests.Response()
        for response in (probe, block):
            response.url = url
            response.status_code = 206
            response.raw = Mock()
        probe.headers["Content-Range"] = "bytes 0-0/10"
        block.headers["Content-Range"] = "bytes 0-9/11"
        client = Mock()
        client.get.side_effect = [probe, block]
        with HTTPRangeReader(url, client) as reader:
            with self.assertRaisesRegex(MaaUpdateError, "大小"):
                reader.read(1)
        block.raw.stream.assert_not_called()
        block.raw.close.assert_called_once()

    def test_setting_compatibility_clear_and_private_storage(self):
        self.token_settings()
        self.assertEqual(
            network.get_effective_settings()["github_token"], "github_pat_test"
        )
        self.save(http="http://127.0.0.1:7890")
        self.assertEqual(github.get_token(), "github_pat_test")
        if os.name != "nt":
            self.assertEqual(network.settings_path().stat().st_mode & 0o777, 0o600)
        for token in (
            None,
            123,
            "ghp_bad\r\nInjected",
            "https://github.com/token",
            "a" * 256,
        ):
            with self.assertRaises(ValueError):
                network.save_settings(
                    {"http_proxy": "", "github_proxy": "", "github_token": token}
                )
            self.assertEqual(github.get_token(), "github_pat_test")
        network.save_settings(
            {"http_proxy": "", "github_proxy": "", "github_token": ""}
        )
        self.assertEqual(github.get_token(), "")
        self.assertEqual(len(github.download_urls(resource_pkg.RESOURCE_ZIP_URL)), 5)

    def test_git_credentials_are_scoped_and_preserve_existing_environment(self):
        base = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.sslVerify",
            "GIT_CONFIG_VALUE_0": "true",
        }
        env = github.git_environment(base, "github_pat_test")
        self.assertEqual(base["GIT_CONFIG_COUNT"], "1")
        self.assertEqual(env["GIT_CONFIG_COUNT"], "2")
        for url, expected in (
            (
                "https://github.com/ArkMowers/repo.git",
                "Authorization: Basic eC1hY2Nlc3MtdG9rZW46Z2l0aHViX3BhdF90ZXN0",
            ),
            ("https://github.com.attacker.test/repo.git", ""),
            ("https://mirror.invalid/repo.git", ""),
        ):
            result = subprocess.run(
                ["git", "config", "--get-urlmatch", "http.extraHeader", url],
                env={**os.environ, **env},
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(result.stdout.strip(), expected)

    def test_routes_reject_tokens_before_read_save_or_network(self):
        from arknights_mower.views import network as view

        app = Flask(__name__)
        app.token = "instance_token"
        app.register_blueprint(network_bp)
        client = app.test_client()
        with (
            patch.object(view, "network_settings", spec=network) as settings_api,
            patch.object(view, "requests", spec=requests) as http,
        ):
            for credential in ({}, {"token": "wrong"}):
                for method, path in (
                    (client.get, "/network/settings"),
                    (client.head, "/network/settings"),
                    (client.post, "/network/settings"),
                    (client.post, "/network/test"),
                ):
                    self.assertEqual(
                        method(
                            path,
                            headers={**credential, "X-Mower-Settings": "1"},
                            json={},
                        ).status_code,
                        403,
                    )
            settings_api.get_settings.assert_not_called()
            settings_api.get_effective_settings.assert_not_called()
            settings_api.apply_http_proxy.assert_not_called()
            settings_api.proxy_for_url.assert_not_called()
            settings_api.save_settings.assert_not_called()
            http.get.assert_not_called()
            http.Session.assert_not_called()
        settings = self.token_settings()
        from unittest.mock import MagicMock

        response = MagicMock(status_code=401)
        response.__enter__.return_value = response
        with (
            patch.object(view, "_probe_connection", return_value={"ok": True}),
            patch.object(view, "requests", spec=requests) as http,
        ):
            http.get.return_value = response
            tested = client.post(
                "/network/test",
                json={},
                headers={"token": app.token, "X-Mower-Settings": "1"},
            ).get_json()
        self.assertFalse(tested["results"][1]["ok"])
        self.assertIn("无效", tested["results"][1]["message"])
        self.assertNotIn(settings["github_token"], str(tested["results"]))
        self.assertEqual(
            http.get.call_args.kwargs["headers"]["Authorization"],
            "Bearer github_pat_test",
        )

    def test_real_software_check_uses_token(self):
        self.token_settings()
        response = Mock(status_code=200)
        response.json.return_value = {"tag_name": "v1.0.0"}
        with patch.object(requests, "get", return_value=response) as get:
            self.assertEqual(
                software_update.github("/releases/latest"), {"tag_name": "v1.0.0"}
            )
        self.assertEqual(
            get.call_args.kwargs["headers"]["Authorization"], "Bearer github_pat_test"
        )

    def test_maa_channel_checks_use_official_api_with_token(self):
        from unittest.mock import MagicMock

        from arknights_mower.utils import maa_update

        self.token_settings()
        payload = {
            "tag_name": "v6.21.4",
            "assets": [
                {
                    "name": "MAAComponent-v6.21.4-android-arm64.tar.gz",
                    "browser_download_url": "https://github.com/MaaAssistantArknights/MaaAssistantArknights/releases/download/v6.21.4/MAAComponent-v6.21.4-android-arm64.tar.gz",
                    "size": 193639461,
                    "digest": "sha256:" + "a" * 64,
                }
            ],
        }
        for channel in ("stable", "beta"):
            client = MagicMock()
            client.get.return_value.__enter__.return_value.json.return_value = (
                payload if channel == "stable" else [{"draft": True}, payload]
            )
            release = maa_update.get_latest_release(
                client, system="android", machine="arm64", channel=channel
            )
            self.assertEqual(release.tag, "v6.21.4")
            self.assertTrue(
                client.get.call_args.args[0].startswith("https://api.github.com/")
            )
            self.assertEqual(
                client.get.call_args.kwargs["headers"]["Authorization"],
                "Bearer github_pat_test",
            )
            client.get.assert_called_once()
