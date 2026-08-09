from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


SCRIPT = Path(__file__).parents[1] / "scripts" / "imagegen.py"
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
GIF_BYTES = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==")
JPEG_BYTES = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0a"
    "HBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIy"
    "MjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAABAAEDASIA"
    "AhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAA"
    "F9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6"
    "Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqr"
    "KztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEB"
    "AQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcR"
    "MiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpj"
    "ZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyM"
    "nK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDi6KKK+ZP3E//Z"
)


class MockHandler(BaseHTTPRequestHandler):
    records: list[dict[str, object]] = []

    def log_message(self, format: str, *args: object) -> None:
        return

    def send_bytes(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        path = urllib.parse.urlsplit(self.path).path
        self.records.append(
            {
                "method": "POST",
                "path": path,
                "headers": dict(self.headers),
                "body": body,
            }
        )
        if path == "/base64":
            payload = {"data": [{"b64_json": base64.b64encode(PNG_BYTES).decode("ascii")}]}
            self.send_bytes(json.dumps(payload).encode(), "application/json")
        elif path == "/url":
            image_url = f"http://127.0.0.1:{self.server.server_port}/image?signature=temporary"
            payload = {"data": [{"url": image_url}]}
            self.send_bytes(json.dumps(payload).encode(), "application/json")
        elif path == "/url-redirect":
            image_url = f"http://127.0.0.1:{self.server.server_port}/redirect-image"
            payload = {"data": [{"url": image_url}]}
            self.send_bytes(json.dumps(payload).encode(), "application/json")
        elif path == "/private-url":
            image_url = f"http://localhost:{self.server.server_port}/image"
            payload = {"data": [{"url": image_url}]}
            self.send_bytes(json.dumps(payload).encode(), "application/json")
        elif path == "/public-url":
            payload = {"data": [{"url": "https://example.com/generated.png"}]}
            self.send_bytes(json.dumps(payload).encode(), "application/json")
        elif path == "/public-http-url":
            payload = {"data": [{"url": "http://example.com/generated.png"}]}
            self.send_bytes(json.dumps(payload).encode(), "application/json")
        elif path == "/custom":
            data_uri = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode("ascii")
            payload = {"result": {"images": [data_uri]}}
            self.send_bytes(json.dumps(payload).encode(), "application/json")
        elif path == "/direct":
            self.send_bytes(PNG_BYTES, "image/png")
        elif path == "/fake-avif":
            self.send_bytes(b"\x00\x00\x00\x18ftypavifnot-an-image", "image/avif")
        elif path == "/fake-gif":
            self.send_bytes(b"GIF89a\x01\x00\x01\x00\x3b", "image/gif")
        elif path == "/fake-jpeg":
            self.send_bytes(
                b"\xff\xd8\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00\xff\xd9",
                "image/jpeg",
            )
        elif path == "/valid-gif":
            self.send_bytes(GIF_BYTES, "image/gif")
        elif path == "/valid-jpeg":
            self.send_bytes(JPEG_BYTES, "image/jpeg")
        elif path == "/error":
            payload = {"error": {"message": "denied fake-api-secret fake-query-secret"}}
            self.send_bytes(json.dumps(payload).encode(), "application/json", status=401)
        else:
            self.send_bytes(b"not found", "text/plain", status=404)

    def do_GET(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        self.records.append(
            {
                "method": "GET",
                "path": path,
                "headers": dict(self.headers),
                "body": b"",
            }
        )
        if path == "/image":
            self.send_bytes(PNG_BYTES, "image/png")
        elif path == "/redirect-image":
            self.send_response(302)
            self.send_header(
                "Location",
                f"http://localhost:{self.server.server_port}/image",
            )
            self.end_headers()
        else:
            self.send_bytes(b"not found", "text/plain", status=404)


class ImagegenCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        MockHandler.records = []
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self) -> None:
        MockHandler.records.clear()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.prompt_file = self.root / "prompt.txt"
        self.prompt_file.write_text("一只戴墨镜的猫，纯白背景", encoding="utf-8")

    def env(self, **values: str) -> dict[str, str]:
        env = os.environ.copy()
        for name in list(env):
            if name.startswith("THIRD_PARTY_IMAGEGEN_") or name.startswith("MOCK_"):
                env.pop(name)
        env["PYTHONUTF8"] = "1"
        env.update(values)
        return env

    def invoke(
        self,
        *args: str,
        env: dict[str, str],
        python_flags: tuple[str, ...] = (),
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, *python_flags, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=30,
            check=False,
        )

    def common_args(self, endpoint: str, name: str) -> list[str]:
        return [
            "--endpoint-url",
            endpoint,
            "--prompt-file",
            str(self.prompt_file),
            "--out-dir",
            str(self.root / "output"),
            "--name",
            name,
        ]

    def test_openai_base64_preserves_utf8_prompt_and_auth(self) -> None:
        result = self.invoke(
            *self.common_args(f"{self.base_url}/base64", "base64-result"),
            env=self.env(
                THIRD_PARTY_IMAGEGEN_API_KEY="fake-api-secret",
                THIRD_PARTY_IMAGEGEN_MODEL="mock-model",
            ),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(Path(payload["files"][0]["path"]).is_file())
        request = next(item for item in MockHandler.records if item["path"] == "/base64")
        body = json.loads(request["body"].decode("utf-8"))
        self.assertEqual(body["prompt"], "一只戴墨镜的猫，纯白背景")
        self.assertEqual(body["model"], "mock-model")
        self.assertEqual(request["headers"]["Authorization"], "Bearer fake-api-secret")

    def test_url_result_is_downloaded_without_generation_auth(self) -> None:
        result = self.invoke(
            *self.common_args(f"{self.base_url}/url", "url-result"),
            env=self.env(THIRD_PARTY_IMAGEGEN_API_KEY="fake-api-secret"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        get_request = next(item for item in MockHandler.records if item["method"] == "GET")
        self.assertNotIn("Authorization", get_request["headers"])
        self.assertEqual(json.loads(result.stdout)["files"][0]["mime"], "image/png")

    def test_cross_origin_redirect_strips_explicit_download_auth(self) -> None:
        config = {
            "name": "redirect-test",
            "url": f"{self.base_url}/url-redirect",
            "response": {
                "download_headers": {
                    "Authorization": "Bearer ${MOCK_DOWNLOAD_KEY}",
                },
                "allowed_download_origins": [
                    f"http://localhost:{self.server.server_port}"
                ],
                "allow_private_network": True,
            },
        }
        config_path = self.root / "redirect-provider.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        result = self.invoke(
            "--config",
            str(config_path),
            "--prompt-file",
            str(self.prompt_file),
            "--out-dir",
            str(self.root / "redirect-output"),
            "--name",
            "redirect-result",
            env=self.env(MOCK_DOWNLOAD_KEY="download-secret"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        requests = [item for item in MockHandler.records if item["method"] == "GET"]
        redirect_headers = {key.lower(): value for key, value in requests[0]["headers"].items()}
        final_headers = {key.lower(): value for key, value in requests[1]["headers"].items()}
        self.assertEqual(redirect_headers["authorization"], "Bearer download-secret")
        self.assertNotIn("authorization", final_headers)

    def test_custom_json_pointer_mapping_and_typed_variable(self) -> None:
        config = {
            "name": "mock-custom",
            "endpoint_url": "${MOCK_URL}",
            "headers": {"X-API-Key": "${MOCK_KEY}"},
            "defaults": {"model": "nested-model", "count": 1},
            "request": {
                "template": {"input": {}, "parameters": {}},
                "fields": {
                    "prompt": "/input/text",
                    "model": "/parameters/model",
                    "seed": "/parameters/seed",
                },
            },
            "response": {
                "items_path": "/result/images",
                "base64_path": "",
                "url_path": None,
            },
        }
        config_path = self.root / "provider.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        result = self.invoke(
            "--config",
            str(config_path),
            "--prompt-file",
            str(self.prompt_file),
            "--var-json",
            "seed=42",
            "--out-dir",
            str(self.root / "custom-output"),
            "--name",
            "custom-result",
            env=self.env(MOCK_URL=f"{self.base_url}/custom", MOCK_KEY="mock-header-secret"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        request = next(item for item in MockHandler.records if item["path"] == "/custom")
        body = json.loads(request["body"].decode("utf-8"))
        self.assertEqual(body["input"]["text"], "一只戴墨镜的猫，纯白背景")
        self.assertEqual(body["parameters"], {"model": "nested-model", "seed": 42})
        received_headers = {key.lower(): value for key, value in request["headers"].items()}
        self.assertEqual(received_headers["x-api-key"], "mock-header-secret")

    def test_direct_image_and_non_overwrite_versioning(self) -> None:
        args = self.common_args(f"{self.base_url}/direct", "direct-result")
        first = self.invoke(*args, env=self.env())
        second = self.invoke(*args, env=self.env())
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertTrue(json.loads(first.stdout)["files"][0]["path"].endswith("direct-result.png"))
        self.assertTrue(json.loads(second.stdout)["files"][0]["path"].endswith("direct-result-v2.png"))

    def test_dry_run_redacts_headers_and_query_values(self) -> None:
        endpoint = f"{self.base_url}/base64?token=fake-query-secret"
        result = self.invoke(
            *self.common_args(endpoint, "dry-result"),
            "--dry-run",
            env=self.env(THIRD_PARTY_IMAGEGEN_API_KEY="fake-api-secret"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("fake-api-secret", result.stdout)
        self.assertNotIn("fake-query-secret", result.stdout)
        self.assertIn("[REDACTED]", result.stdout)
        self.assertEqual(MockHandler.records, [])

    def test_dry_run_keeps_environment_endpoint_and_model_visible(self) -> None:
        endpoint = f"{self.base_url}/base64?token=fake-query-secret"
        result = self.invoke(
            "--prompt-file",
            str(self.prompt_file),
            "--out-dir",
            str(self.root / "dry-output"),
            "--name",
            "dry-environment",
            "--dry-run",
            env=self.env(
                THIRD_PARTY_IMAGEGEN_URL=endpoint,
                THIRD_PARTY_IMAGEGEN_MODEL="visible-model",
            ),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["request"]["url"], f"{self.base_url}/base64?token=[REDACTED]")
        self.assertEqual(payload["request"]["body"]["model"], "visible-model")
        self.assertNotIn("fake-query-secret", result.stdout)

    def test_dry_run_redacts_environment_value_in_endpoint_path(self) -> None:
        config_path = self.root / "path-token-provider.json"
        config_path.write_text(
            json.dumps(
                {
                    "endpoint_url": (
                        f"{self.base_url}/secret/${{MOCK_PATH_TOKEN}}/generations"
                    )
                }
            ),
            encoding="utf-8",
        )
        result = self.invoke(
            "--config",
            str(config_path),
            "--prompt-file",
            str(self.prompt_file),
            "--out-dir",
            str(self.root / "path-token-output"),
            "--name",
            "path-token",
            "--dry-run",
            env=self.env(MOCK_PATH_TOKEN="path-secret-value"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("path-secret-value", result.stdout)
        self.assertIn("[REDACTED:MOCK_PATH_TOKEN]", result.stdout)

    def test_http_error_redacts_echoed_secrets(self) -> None:
        endpoint = f"{self.base_url}/error?token=fake-query-secret"
        result = self.invoke(
            *self.common_args(endpoint, "error-result"),
            env=self.env(THIRD_PARTY_IMAGEGEN_API_KEY="fake-api-secret"),
        )
        self.assertEqual(result.returncode, 3)
        self.assertNotIn("fake-api-secret", result.stderr)
        self.assertNotIn("fake-query-secret", result.stderr)
        self.assertIn("REDACTED", result.stderr)

    def test_rejects_non_http_endpoint(self) -> None:
        result = self.invoke(
            *self.common_args("file:///tmp/image.json", "bad-url"),
            env=self.env(),
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("http:// or https://", result.stderr)

    def test_legacy_url_cli_alias_and_config_field_still_work(self) -> None:
        legacy_config = {
            "name": "legacy-provider",
            "url": f"{self.base_url}/base64",
        }
        config_path = self.root / "legacy-provider.json"
        config_path.write_text(json.dumps(legacy_config), encoding="utf-8")
        result = self.invoke(
            "--config",
            str(config_path),
            "--url",
            f"{self.base_url}/direct",
            "--prompt-file",
            str(self.prompt_file),
            "--out-dir",
            str(self.root / "legacy-output"),
            "--name",
            "legacy-result",
            env=self.env(),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        request = next(item for item in MockHandler.records if item["method"] == "POST")
        self.assertEqual(request["path"], "/direct")

        MockHandler.records.clear()
        config_only = self.invoke(
            "--config",
            str(config_path),
            "--prompt-file",
            str(self.prompt_file),
            "--out-dir",
            str(self.root / "legacy-config-output"),
            "--name",
            "legacy-config-result",
            env=self.env(),
        )
        self.assertEqual(config_only.returncode, 0, config_only.stderr)
        config_request = next(item for item in MockHandler.records if item["method"] == "POST")
        self.assertEqual(config_request["path"], "/base64")

    def test_cli_override_ignores_unused_config_endpoint_environment(self) -> None:
        config_path = self.root / "unused-endpoint.json"
        config_path.write_text(
            json.dumps({"endpoint_url": "${UNSET_PROVIDER_URL}"}),
            encoding="utf-8",
        )
        result = self.invoke(
            "--config",
            str(config_path),
            *self.common_args(f"{self.base_url}/direct", "cli-override"),
            env=self.env(),
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_cli_endpoint_cannot_reuse_cross_origin_profile_credentials(self) -> None:
        config = {
            "endpoint_url": "https://provider-a.example/v1/images/generations",
            "headers": {"Authorization": "Bearer ${MOCK_PROFILE_KEY}"},
        }
        config_path = self.root / "cli-provider-a.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        result = self.invoke(
            "--config",
            str(config_path),
            *self.common_args(f"{self.base_url}/direct", "cli-credential-guard"),
            env=self.env(MOCK_PROFILE_KEY="profile-secret"),
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("cli endpoint override changes the provider origin", result.stderr)
        self.assertNotIn("profile-secret", result.stderr)
        self.assertEqual(MockHandler.records, [])

    def test_environment_endpoint_cannot_reuse_cross_origin_profile_credentials(self) -> None:
        config = {
            "endpoint_url": "https://provider-a.example/v1/images/generations",
            "headers": {"Authorization": "Bearer ${MOCK_PROFILE_KEY}"},
        }
        config_path = self.root / "provider-a.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        result = self.invoke(
            "--config",
            str(config_path),
            "--prompt-file",
            str(self.prompt_file),
            "--out-dir",
            str(self.root / "override-output"),
            "--name",
            "override-result",
            env=self.env(
                THIRD_PARTY_IMAGEGEN_URL=f"{self.base_url}/direct",
                MOCK_PROFILE_KEY="profile-secret",
            ),
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("changes the provider origin", result.stderr)
        self.assertNotIn("profile-secret", result.stderr)
        self.assertEqual(MockHandler.records, [])

    def test_environment_api_key_overrides_profile_authorization(self) -> None:
        config = {
            "endpoint_url": f"{self.base_url}/base64",
            "headers": {"Authorization": "Bearer ${MOCK_PROFILE_KEY}"},
        }
        config_path = self.root / "authorization-precedence.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        result = self.invoke(
            "--config",
            str(config_path),
            "--prompt-file",
            str(self.prompt_file),
            "--out-dir",
            str(self.root / "auth-output"),
            "--name",
            "auth-result",
            env=self.env(
                MOCK_PROFILE_KEY="profile-secret",
                THIRD_PARTY_IMAGEGEN_API_KEY="environment-secret",
            ),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        request = next(item for item in MockHandler.records if item["method"] == "POST")
        self.assertEqual(request["headers"]["Authorization"], "Bearer environment-secret")

    def test_private_cross_origin_download_requires_allowlist(self) -> None:
        result = self.invoke(
            *self.common_args(f"{self.base_url}/private-url", "blocked-private"),
            env=self.env(),
        )
        self.assertEqual(result.returncode, 5)
        self.assertIn("allowed_download_origins", result.stderr)
        get_requests = [item for item in MockHandler.records if item["method"] == "GET"]
        self.assertEqual(get_requests, [])

    def test_public_cross_origin_download_requires_allowlist(self) -> None:
        result = self.invoke(
            *self.common_args(f"{self.base_url}/public-url", "blocked-public"),
            env=self.env(),
        )
        self.assertEqual(result.returncode, 5)
        self.assertIn("allowed_download_origins", result.stderr)

    def test_allowlisted_private_cross_origin_download_succeeds(self) -> None:
        config = {
            "endpoint_url": f"{self.base_url}/private-url",
            "response": {
                "allowed_download_origins": [
                    f"http://localhost:{self.server.server_port}"
                ],
                "allow_private_network": True,
            },
        }
        config_path = self.root / "private-allowlist.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        result = self.invoke(
            "--config",
            str(config_path),
            "--prompt-file",
            str(self.prompt_file),
            "--out-dir",
            str(self.root / "private-output"),
            "--name",
            "private-result",
            env=self.env(),
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_download_headers_require_an_approved_origin(self) -> None:
        config = {
            "endpoint_url": f"{self.base_url}/public-url",
            "response": {
                "download_headers": {
                    "Authorization": "Bearer ${MOCK_DOWNLOAD_KEY}"
                }
            },
        }
        config_path = self.root / "unapproved-download-headers.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        result = self.invoke(
            "--config",
            str(config_path),
            "--prompt-file",
            str(self.prompt_file),
            "--out-dir",
            str(self.root / "header-output"),
            "--name",
            "header-result",
            env=self.env(MOCK_DOWNLOAD_KEY="download-secret"),
        )
        self.assertEqual(result.returncode, 5)
        self.assertIn("unapproved image origin", result.stderr)
        self.assertNotIn("download-secret", result.stderr)

    def test_download_headers_are_not_sent_over_external_plain_http(self) -> None:
        config = {
            "endpoint_url": f"{self.base_url}/public-http-url",
            "response": {
                "download_headers": {
                    "Authorization": "Bearer ${MOCK_DOWNLOAD_KEY}"
                },
                "allowed_download_origins": ["http://example.com"],
            },
        }
        config_path = self.root / "plain-http-download.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        result = self.invoke(
            "--config",
            str(config_path),
            "--prompt-file",
            str(self.prompt_file),
            "--out-dir",
            str(self.root / "plain-http-download-output"),
            "--name",
            "plain-http-download",
            env=self.env(MOCK_DOWNLOAD_KEY="download-secret"),
        )
        self.assertEqual(result.returncode, 5)
        self.assertIn("plain HTTP", result.stderr)
        self.assertNotIn("download-secret", result.stderr)

    def test_external_plain_http_rejects_configured_headers(self) -> None:
        result = self.invoke(
            "--endpoint-url",
            "http://example.com/v1/images/generations",
            "--prompt-file",
            str(self.prompt_file),
            "--out-dir",
            str(self.root / "http-output"),
            "--name",
            "http-result",
            "--dry-run",
            env=self.env(THIRD_PARTY_IMAGEGEN_API_KEY="transport-secret"),
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("plain HTTP", result.stderr)
        self.assertNotIn("transport-secret", result.stderr)

    def test_rejects_sensitive_command_line_header_without_echoing_value(self) -> None:
        result = self.invoke(
            *self.common_args(f"{self.base_url}/base64", "bad-header"),
            "--header",
            "Authorization=command-line-secret",
            env=self.env(),
        )
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("command-line-secret", result.stderr)
        self.assertIn("provider config", result.stderr)

    def test_rejects_subscription_key_command_line_header(self) -> None:
        result = self.invoke(
            *self.common_args(f"{self.base_url}/base64", "bad-subscription-key"),
            "--header",
            "Ocp-Apim-Subscription-Key=command-line-secret",
            env=self.env(),
        )
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("command-line-secret", result.stderr)
        self.assertIn("provider config", result.stderr)

    def test_rejects_truncated_png(self) -> None:
        original = MockHandler.do_POST

        def truncated(handler: MockHandler) -> None:
            length = int(handler.headers.get("Content-Length", "0"))
            handler.rfile.read(length)
            handler.send_bytes(PNG_BYTES[:24], "image/png")

        MockHandler.do_POST = truncated
        self.addCleanup(setattr, MockHandler, "do_POST", original)
        result = self.invoke(
            *self.common_args(f"{self.base_url}/direct", "truncated"),
            env=self.env(),
            python_flags=("-S",),
        )
        self.assertEqual(result.returncode, 4)
        self.assertIn("corrupt or unsafe", result.stderr)

    def test_fake_avif_is_rejected_without_pillow(self) -> None:
        result = self.invoke(
            *self.common_args(f"{self.base_url}/fake-avif", "fake-avif"),
            env=self.env(),
            python_flags=("-S",),
        )
        self.assertEqual(result.returncode, 4)
        self.assertIn("Pillow is required", result.stderr)

    def test_fake_gif_is_rejected_without_pillow(self) -> None:
        result = self.invoke(
            *self.common_args(f"{self.base_url}/fake-gif", "fake-gif"),
            env=self.env(),
            python_flags=("-S",),
        )
        self.assertEqual(result.returncode, 4)
        self.assertIn("corrupt or unsafe GIF", result.stderr)

    def test_fake_jpeg_without_scan_data_is_rejected_without_pillow(self) -> None:
        result = self.invoke(
            *self.common_args(f"{self.base_url}/fake-jpeg", "fake-jpeg"),
            env=self.env(),
            python_flags=("-S",),
        )
        self.assertEqual(result.returncode, 4)
        self.assertIn("corrupt or unsafe JPEG", result.stderr)

    def test_valid_gif_and_jpeg_are_accepted_without_pillow(self) -> None:
        gif_result = self.invoke(
            *self.common_args(f"{self.base_url}/valid-gif", "valid-gif"),
            env=self.env(),
            python_flags=("-S",),
        )
        jpeg_result = self.invoke(
            *self.common_args(f"{self.base_url}/valid-jpeg", "valid-jpeg"),
            env=self.env(),
            python_flags=("-S",),
        )
        self.assertEqual(gif_result.returncode, 0, gif_result.stderr)
        self.assertEqual(jpeg_result.returncode, 0, jpeg_result.stderr)
        self.assertEqual(json.loads(gif_result.stdout)["files"][0]["mime"], "image/gif")
        self.assertEqual(json.loads(jpeg_result.stdout)["files"][0]["mime"], "image/jpeg")

    def test_concurrent_non_overwrite_uses_unique_paths(self) -> None:
        args = self.common_args(f"{self.base_url}/direct", "concurrent-result")
        command = [sys.executable, str(SCRIPT), *args]
        processes = [
            subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                env=self.env(),
            )
            for _ in range(4)
        ]
        payloads: list[dict[str, object]] = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 0, stderr)
            payloads.append(json.loads(stdout))
        paths = [payload["files"][0]["path"] for payload in payloads]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertTrue(all(Path(path).is_file() for path in paths))
        self.assertEqual(list((self.root / "output").glob("*.part")), [])


if __name__ == "__main__":
    unittest.main()
