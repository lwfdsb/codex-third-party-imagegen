#!/usr/bin/env python3
"""Call a configurable synchronous image API and save validated local files."""

from __future__ import annotations

import argparse
import base64
import binascii
import copy
import datetime as dt
import ipaddress
import json
import os
import re
import socket
import struct
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import warnings
import zlib
from io import BytesIO
from pathlib import Path
from typing import Any, Callable


DEFAULT_CONFIG = Path.home() / ".codex" / "third-party-imagegen.json"
DEFAULT_FIELDS = {
    "prompt": "/prompt",
    "model": "/model",
    "size": "/size",
    "count": "/n",
    "quality": "/quality",
}
DEFAULT_RESPONSE = {
    "items_path": "/data",
    "base64_path": "/b64_json",
    "url_path": "/url",
    "download_headers": {},
    "allowed_download_origins": [],
    "allow_private_network": False,
}
DEFAULT_LIMITS = {
    "timeout_seconds": 300,
    "max_images": 16,
    "max_image_bytes": 50 * 1024 * 1024,
    "max_response_bytes": 64 * 1024 * 1024,
}
MAX_REQUEST_BYTES = 4 * 1024 * 1024
MAX_IMAGE_PIXELS = 100_000_000
ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
HEADER_PATTERN = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
SENSITIVE_KEY_PATTERN = re.compile(
    r"(?:authorization|cookie|credential|password|passwd|secret|signature|token|"
    r"api[-_]?key|access[-_]?key|subscription[-_]?key|client[-_]?(?:key|secret)|private[-_]?key|"
    r"(?:^|[-_])key(?:$|[-_])|"
    r"(?:^|[-_])auth(?:$|[-_]))",
    re.IGNORECASE,
)
MISSING = object()


class ClientError(Exception):
    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


class SecretRedactor:
    def __init__(self) -> None:
        self._secrets: dict[str, str] = {}

    def add(self, value: str, label: str) -> None:
        if value:
            self._secrets[value] = f"[REDACTED:{label}]"

    def expand(self, value: Any) -> Any:
        if isinstance(value, str):
            def replace(match: re.Match[str]) -> str:
                name = match.group(1)
                env_value = os.environ.get(name)
                if env_value is None:
                    raise ClientError(f"Missing environment variable referenced by config: {name}")
                self.add(env_value, name)
                return env_value

            return ENV_PATTERN.sub(replace, value)
        if isinstance(value, list):
            return [self.expand(item) for item in value]
        if isinstance(value, dict):
            return {key: self.expand(item) for key, item in value.items()}
        return value

    def scrub(self, text: str) -> str:
        result = str(text)
        for secret, marker in sorted(self._secrets.items(), key=lambda item: -len(item[0])):
            result = result.replace(secret, marker)
        result = re.sub(
            r"(?i)(bearer\s+)[A-Za-z0-9._~+\-/]+=*",
            r"\1[REDACTED]",
            result,
        )
        result = re.sub(
            r"(?i)((?:api[-_]?key|token|secret|password|authorization)"
            r"[\"']?\s*[:=]\s*[\"']?)([^\"'\s,}]+)",
            r"\1[REDACTED]",
            result,
        )
        return result

    def display_url(self, url: str) -> str:
        try:
            parsed = urllib.parse.urlsplit(url)
            host = parsed.hostname or ""
            if parsed.port:
                host = f"{host}:{parsed.port}"
            pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            query = urllib.parse.urlencode([(key, "[REDACTED]") for key, _ in pairs])
            clean = urllib.parse.urlunsplit((parsed.scheme, host, parsed.path, query, ""))
            return self.scrub(clean)
        except (TypeError, ValueError):
            return "[INVALID URL]"

    def redact_value(self, value: Any, key: str = "") -> Any:
        if key and SENSITIVE_KEY_PATTERN.search(key):
            return "[REDACTED]"
        if isinstance(value, dict):
            return {str(k): self.redact_value(v, str(k)) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        if isinstance(value, str):
            clean = self.scrub(value)
            if len(clean) > 500:
                return f"{clean[:500]}...[truncated {len(clean) - 500} chars]"
            return clean
        return value


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, validate_redirect: Callable[[str], None] | None = None) -> None:
        super().__init__()
        self.validate_redirect = validate_redirect

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        if self.validate_redirect is not None:
            self.validate_redirect(newurl)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is None or same_origin(req.full_url, redirected.full_url):
            return redirected
        safe_cross_origin_headers = {"accept", "user-agent"}
        for name in list(redirected.headers) + list(redirected.unredirected_hdrs):
            if name.lower() not in safe_cross_origin_headers:
                redirected.remove_header(name)
        return redirected


def url_origin(url: str) -> tuple[str, str, int]:
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else 80
    return scheme, (parsed.hostname or "").lower(), port


def same_origin(left: str, right: str) -> bool:
    try:
        return url_origin(left) == url_origin(right)
    except ValueError:
        return False


def canonical_origin(url: str, *, origin_only: bool = False) -> str:
    validate_http_url(url)
    parsed = urllib.parse.urlsplit(url)
    if parsed.username or parsed.password:
        raise ClientError("URLs containing user information are not supported")
    if origin_only and (parsed.query or parsed.fragment or parsed.path not in {"", "/"}):
        raise ClientError("Allowed download origins must contain only scheme, host, and port")
    scheme, host, port = url_origin(url)
    rendered_host = f"[{host}]" if ":" in host else host
    default_port = 443 if scheme == "https" else 80
    port_text = "" if port == default_port else f":{port}"
    return f"{scheme}://{rendered_host}{port_text}"


def ensure_public_download_host(url: str) -> None:
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ClientError(f"Cannot resolve image download host {host!r}: {exc}", 5) from None
    for address in addresses:
        raw_ip = address[4][0].split("%", 1)[0]
        try:
            parsed_ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            raise ClientError(f"Image download host resolved to an invalid address: {raw_ip}", 5)
        if not parsed_ip.is_global:
            raise ClientError(
                "Refusing a cross-origin image download to a private or non-public address; "
                "add its exact origin to response.allowed_download_origins if it is trusted",
                5,
            )


def download_origin_is_approved(
    download_url: str,
    generation_url: str,
    allowed_origins: set[str],
) -> bool:
    return same_origin(download_url, generation_url) or canonical_origin(download_url) in allowed_origins


def validate_download_url(
    download_url: str,
    generation_url: str,
    allowed_origins: set[str],
    allow_private_network: bool,
    allow_insecure_http: bool,
) -> None:
    validate_http_url(download_url)
    if same_origin(download_url, generation_url):
        return
    origin = canonical_origin(download_url)
    if origin not in allowed_origins:
        raise ClientError(
            "Refusing a cross-origin image download whose exact origin is not listed in "
            "response.allowed_download_origins",
            5,
        )
    if (
        urllib.parse.urlsplit(download_url).scheme.lower() != "https"
        and not is_loopback_url(download_url)
        and not allow_insecure_http
    ):
        raise ClientError(
            "Refusing a cross-origin image download over external plain HTTP; use HTTPS or "
            "set allow_insecure_http to true for a trusted development endpoint",
            5,
        )
    if not allow_private_network:
        ensure_public_download_host(download_url)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate images through a configurable synchronous third-party API."
    )
    prompt_group = parser.add_mutually_exclusive_group(required=True)
    prompt_group.add_argument("--prompt", help="Image prompt")
    prompt_group.add_argument("--prompt-file", help="UTF-8 text file containing the image prompt")
    parser.add_argument("--config", help="Provider profile JSON path")
    parser.add_argument(
        "--endpoint-url",
        "--url",
        dest="endpoint_url",
        help="Exact generation endpoint; --url remains as a compatibility alias",
    )
    parser.add_argument("--model")
    parser.add_argument("--size")
    parser.add_argument("--count", type=int)
    parser.add_argument("--quality")
    parser.add_argument("--negative-prompt")
    parser.add_argument("--var", action="append", default=[], metavar="NAME=TEXT")
    parser.add_argument("--var-json", action="append", default=[], metavar="NAME=JSON")
    parser.add_argument("--header", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument("--out-dir", default=str(Path.cwd() / "output" / "imagegen"))
    parser.add_argument("--name", help="ASCII filename stem without an extension")
    parser.add_argument("--timeout", type=float)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--overwrite", action="store_true")
    return parser.parse_args(argv)


def load_profile(path_arg: str | None, redactor: SecretRedactor) -> tuple[dict[str, Any], Path | None]:
    env_path = os.environ.get("THIRD_PARTY_IMAGEGEN_CONFIG")
    if env_path:
        redactor.add(env_path, "THIRD_PARTY_IMAGEGEN_CONFIG")
    selected = path_arg or env_path
    path: Path | None = Path(selected).expanduser() if selected else None
    if path is None and DEFAULT_CONFIG.exists():
        path = DEFAULT_CONFIG
    if path is None:
        return {}, None
    if not path.is_file():
        raise ClientError(f"Provider config does not exist: {path}")
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ClientError(f"Cannot read provider config: {exc}") from None
    if not isinstance(profile, dict):
        raise ClientError("Provider config root must be a JSON object")
    return profile, path


def expand_profile_for_url_source(
    profile: dict[str, Any],
    source: str,
    redactor: SecretRedactor,
) -> dict[str, Any]:
    selected = copy.deepcopy(profile)
    selected.pop("endpoint_url", None)
    selected.pop("url", None)
    expanded = redactor.expand(selected)
    if not isinstance(expanded, dict):
        raise ClientError("Provider config root must be a JSON object")
    return expanded


def expand_url_template(value: str, redactor: SecretRedactor) -> str:
    scheme_marker = value.find("://")
    authority_start = scheme_marker + 3 if scheme_marker >= 0 else 0
    authority_end_candidates = [
        index for marker in "/?#" if (index := value.find(marker, authority_start)) >= 0
    ]
    authority_end = min(authority_end_candidates, default=len(value))
    userinfo_end = value.find("@", authority_start, authority_end)

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        env_value = os.environ.get(name)
        if env_value is None:
            raise ClientError(f"Missing environment variable referenced by config: {name}")
        in_authority = authority_start <= match.start() < authority_end
        in_userinfo = in_authority and userinfo_end >= 0 and match.start() < userinfo_end
        if not in_authority or in_userinfo:
            redactor.add(env_value, name)
        return env_value

    return ENV_PATTERN.sub(replace, value)


def parse_assignment(value: str, option: str) -> tuple[str, str]:
    if "=" not in value:
        raise ClientError(f"{option} requires NAME=VALUE")
    name, raw = value.split("=", 1)
    if not name:
        raise ClientError(f"{option} requires a non-empty name")
    return name, raw


def parse_headers(values: list[str], redactor: SecretRedactor) -> dict[str, str]:
    headers: dict[str, str] = {}
    for value in values:
        name, raw = parse_assignment(value, "--header")
        validate_header(name, raw)
        if SENSITIVE_KEY_PATTERN.search(name):
            raise ClientError(
                f"Do not pass sensitive header {name!r} on the command line; "
                "reference an environment variable from the provider config instead"
            )
        headers[name] = raw
    return headers


def validate_header(name: str, value: str) -> None:
    if not HEADER_PATTERN.fullmatch(name):
        raise ClientError(f"Invalid HTTP header name: {name!r}")
    if "\r" in value or "\n" in value:
        raise ClientError(f"Invalid newline in HTTP header: {name}")


def merge_headers(*groups: dict[str, str]) -> dict[str, str]:
    merged: dict[str, str] = {}
    names: dict[str, str] = {}
    for group in groups:
        for name, value in group.items():
            prior = names.get(name.lower())
            if prior:
                merged.pop(prior, None)
            merged[name] = value
            names[name.lower()] = name
    return merged


def profile_headers(profile: dict[str, Any], redactor: SecretRedactor) -> dict[str, str]:
    raw = profile.get("headers", {})
    if not isinstance(raw, dict):
        raise ClientError("Config headers must be a JSON object")
    result: dict[str, str] = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not isinstance(value, str):
            raise ClientError("Config header names and values must be strings")
        validate_header(name, value)
        result[name] = value
        if name.lower() not in {"accept", "content-type", "user-agent"}:
            redactor.add(value, name)
    return result


def resolve_url(
    args: argparse.Namespace,
    profile: dict[str, Any],
    redactor: SecretRedactor,
) -> tuple[str, str]:
    env_url = os.environ.get("THIRD_PARTY_IMAGEGEN_URL")
    if args.endpoint_url:
        url, source = args.endpoint_url, "cli"
    elif env_url:
        url, source = env_url, "environment"
    elif profile.get("endpoint_url"):
        raw_url = profile["endpoint_url"]
        url, source = (
            expand_url_template(raw_url, redactor) if isinstance(raw_url, str) else raw_url
        ), "config.endpoint_url"
    elif profile.get("url"):
        raw_url = profile["url"]
        url, source = (
            expand_url_template(raw_url, redactor) if isinstance(raw_url, str) else raw_url
        ), "config.url"
    else:
        url, source = None, "missing"
    if not isinstance(url, str) or not url.strip():
        raise ClientError(
            "No generation endpoint configured; use --endpoint-url, "
            "THIRD_PARTY_IMAGEGEN_URL, or config.endpoint_url"
        )
    validate_http_url(url)
    for _, value in urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query, keep_blank_values=True):
        redactor.add(value, "URL_QUERY")
    return url, source


def guard_endpoint_override(
    profile: dict[str, Any],
    selected_url: str,
    source: str,
    redactor: SecretRedactor,
) -> None:
    raw_headers = profile.get("headers", {})
    safe_reusable_headers = {"accept", "content-type", "user-agent"}
    if not isinstance(raw_headers, dict) or not any(
        isinstance(name, str) and name.lower() not in safe_reusable_headers for name in raw_headers
    ):
        return
    raw_profile_url = profile.get("endpoint_url") or profile.get("url")
    if raw_profile_url is None:
        return
    if not isinstance(raw_profile_url, str):
        raise ClientError("Config endpoint_url must be a string")
    try:
        profile_url = expand_url_template(raw_profile_url, redactor)
    except ClientError:
        raise ClientError(
            "Cannot safely combine an endpoint override with headers from a "
            "provider profile whose configured endpoint cannot be resolved"
        ) from None
    validate_http_url(profile_url)
    if not same_origin(profile_url, selected_url):
        raise ClientError(
            f"The {source} endpoint override changes the provider origin while the selected "
            "profile contains origin-bound headers; use a matching provider profile"
        )


def validate_http_url(url: str) -> None:
    try:
        parsed = urllib.parse.urlsplit(url)
        _ = parsed.port
    except ValueError as exc:
        raise ClientError(f"Invalid URL: {exc}") from None
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ClientError("Only absolute http:// or https:// URLs are supported")
    if parsed.username or parsed.password:
        raise ClientError("URLs containing user information are not supported")


def is_loopback_url(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def validate_generation_transport(
    url: str,
    configured_headers: dict[str, str],
    profile: dict[str, Any],
    error_code: int = 2,
) -> None:
    allow_insecure = profile.get("allow_insecure_http", False)
    if not isinstance(allow_insecure, bool):
        raise ClientError("Config allow_insecure_http must be true or false")
    if urllib.parse.urlsplit(url).scheme.lower() == "https" or is_loopback_url(url) or allow_insecure:
        return
    if configured_headers:
        raise ClientError(
            "Refusing to send configured headers over external plain HTTP; use HTTPS or set "
            "allow_insecure_http to true for a trusted development endpoint",
            error_code,
        )


def resolve_limits(args: argparse.Namespace, profile: dict[str, Any]) -> dict[str, int | float]:
    configured = profile.get("limits", {})
    if not isinstance(configured, dict):
        raise ClientError("Config limits must be a JSON object")
    limits: dict[str, int | float] = dict(DEFAULT_LIMITS)
    for key in DEFAULT_LIMITS:
        if key in configured:
            value = configured[key]
            integer_limit = key in {"max_images", "max_image_bytes", "max_response_bytes"}
            valid_type = isinstance(value, int) if integer_limit else isinstance(value, (int, float))
            if not valid_type or isinstance(value, bool) or value <= 0:
                raise ClientError(f"Config limits.{key} must be a positive number")
            limits[key] = value
    if args.timeout is not None:
        if args.timeout <= 0:
            raise ClientError("--timeout must be positive")
        limits["timeout_seconds"] = args.timeout
    limits["max_images"] = int(limits["max_images"])
    limits["max_image_bytes"] = int(limits["max_image_bytes"])
    limits["max_response_bytes"] = int(limits["max_response_bytes"])
    return limits


def resolve_variables(
    args: argparse.Namespace,
    profile: dict[str, Any],
    redactor: SecretRedactor,
) -> dict[str, Any]:
    defaults = profile.get("defaults", {})
    if not isinstance(defaults, dict):
        raise ClientError("Config defaults must be a JSON object")
    variables = copy.deepcopy(defaults)
    if args.prompt_file:
        prompt_path = Path(args.prompt_file).expanduser()
        if not prompt_path.is_file():
            raise ClientError(f"Prompt file does not exist: {prompt_path}")
        try:
            prompt = prompt_path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            raise ClientError(f"Cannot read UTF-8 prompt file: {exc}") from None
    else:
        prompt = args.prompt
    if not isinstance(prompt, str) or not prompt.strip():
        raise ClientError("Image prompt must not be empty")
    variables["prompt"] = prompt

    env_model = os.environ.get("THIRD_PARTY_IMAGEGEN_MODEL")
    overrides = {
        "model": args.model if args.model is not None else env_model,
        "size": args.size,
        "count": args.count,
        "quality": args.quality,
        "negative_prompt": args.negative_prompt,
    }
    for name, value in overrides.items():
        if value is not None:
            variables[name] = value
    variables.setdefault("count", 1)

    for value in args.var:
        name, raw = parse_assignment(value, "--var")
        variables[name] = raw
    for value in args.var_json:
        name, raw = parse_assignment(value, "--var-json")
        try:
            variables[name] = json.loads(raw)
        except json.JSONDecodeError:
            raise ClientError(f"Invalid JSON supplied for variable {name!r}") from None
    return variables


def decode_pointer(pointer: str) -> list[str]:
    if pointer == "":
        return []
    if not pointer.startswith("/"):
        raise ClientError(f"Invalid JSON Pointer {pointer!r}: it must start with '/' or be empty")
    tokens: list[str] = []
    for raw in pointer[1:].split("/"):
        if re.search(r"~(?![01])", raw):
            raise ClientError(f"Invalid JSON Pointer escape in {pointer!r}")
        tokens.append(raw.replace("~1", "/").replace("~0", "~"))
    return tokens


def set_pointer(document: Any, pointer: str, value: Any) -> Any:
    tokens = decode_pointer(pointer)
    if not tokens:
        return copy.deepcopy(value)
    current = document
    for index, token in enumerate(tokens[:-1]):
        next_is_list = tokens[index + 1].isdigit() or tokens[index + 1] == "-"
        if isinstance(current, dict):
            if token not in current or current[token] is None:
                current[token] = [] if next_is_list else {}
            current = current[token]
        elif isinstance(current, list):
            if token == "-":
                current.append([] if next_is_list else {})
                current = current[-1]
            elif token.isdigit():
                position = int(token)
                while len(current) <= position:
                    current.append(None)
                if current[position] is None:
                    current[position] = [] if next_is_list else {}
                current = current[position]
            else:
                raise ClientError(f"JSON Pointer token {token!r} is not a list index")
        else:
            raise ClientError(f"JSON Pointer {pointer!r} crosses a scalar value")

    final = tokens[-1]
    if isinstance(current, dict):
        current[final] = copy.deepcopy(value)
    elif isinstance(current, list):
        if final == "-":
            current.append(copy.deepcopy(value))
        elif final.isdigit():
            position = int(final)
            while len(current) <= position:
                current.append(None)
            current[position] = copy.deepcopy(value)
        else:
            raise ClientError(f"JSON Pointer token {final!r} is not a list index")
    else:
        raise ClientError(f"JSON Pointer {pointer!r} crosses a scalar value")
    return document


def get_pointer(document: Any, pointer: str | None) -> Any:
    if pointer is None:
        return MISSING
    current = document
    for token in decode_pointer(pointer):
        if isinstance(current, dict) and token in current:
            current = current[token]
        elif isinstance(current, list) and token.isdigit() and int(token) < len(current):
            current = current[int(token)]
        else:
            return MISSING
    return current


def build_request_body(profile: dict[str, Any], variables: dict[str, Any]) -> Any:
    request_config = profile.get("request", {})
    if not isinstance(request_config, dict):
        raise ClientError("Config request must be a JSON object")
    template = request_config.get("template", {})
    if not isinstance(template, (dict, list)):
        raise ClientError("Config request.template must be a JSON object or array")
    fields = request_config["fields"] if "fields" in request_config else DEFAULT_FIELDS
    if not isinstance(fields, dict):
        raise ClientError("Config request.fields must be a JSON object")

    body = copy.deepcopy(template)
    for variable, pointer in fields.items():
        if not isinstance(variable, str) or not isinstance(pointer, str):
            raise ClientError("Config request.fields keys and values must be strings")
        if variable in variables:
            body = set_pointer(body, pointer, variables[variable])
    try:
        encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ClientError(f"Request body is not valid JSON: {exc}") from None
    if len(encoded) > MAX_REQUEST_BYTES:
        raise ClientError(f"Request body exceeds the {MAX_REQUEST_BYTES}-byte limit")
    return body


def response_config(profile: dict[str, Any], redactor: SecretRedactor) -> dict[str, Any]:
    configured = profile.get("response", {})
    if not isinstance(configured, dict):
        raise ClientError("Config response must be a JSON object")
    result = dict(DEFAULT_RESPONSE)
    result.update(configured)
    for key in ("items_path", "base64_path", "url_path"):
        if result[key] is not None and not isinstance(result[key], str):
            raise ClientError(f"Config response.{key} must be a string or null")
        if isinstance(result[key], str):
            decode_pointer(result[key])
    headers = result.get("download_headers", {})
    if not isinstance(headers, dict):
        raise ClientError("Config response.download_headers must be a JSON object")
    clean_headers: dict[str, str] = {}
    for name, value in headers.items():
        if not isinstance(name, str) or not isinstance(value, str):
            raise ClientError("Download header names and values must be strings")
        validate_header(name, value)
        clean_headers[name] = value
        if name.lower() not in {"accept", "user-agent"}:
            redactor.add(value, name)
    result["download_headers"] = clean_headers
    raw_origins = result.get("allowed_download_origins", [])
    if not isinstance(raw_origins, list) or not all(isinstance(item, str) for item in raw_origins):
        raise ClientError("Config response.allowed_download_origins must be an array of origins")
    result["allowed_download_origins"] = {
        canonical_origin(item, origin_only=True) for item in raw_origins
    }
    allow_private_network = result.get("allow_private_network", False)
    if not isinstance(allow_private_network, bool):
        raise ClientError("Config response.allow_private_network must be true or false")
    result["allow_private_network"] = allow_private_network
    return result


def ensure_default_headers(headers: dict[str, str]) -> dict[str, str]:
    lower = {name.lower() for name in headers}
    result = dict(headers)
    if "content-type" not in lower:
        result["Content-Type"] = "application/json"
    if "accept" not in lower:
        result["Accept"] = "application/json, image/*"
    if "user-agent" not in lower:
        result["User-Agent"] = "Codex-third-party-imagegen/0.2"
    return result


def read_limited(response: Any, limit: int) -> bytes:
    length_header = response.headers.get("Content-Length")
    if length_header:
        try:
            if int(length_header) > limit:
                raise ClientError(f"Response exceeds the {limit}-byte limit", 4)
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = response.read(min(64 * 1024, limit - total + 1))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > limit:
            raise ClientError(f"Response exceeds the {limit}-byte limit", 4)
    return b"".join(chunks)


def error_detail(body: bytes, redactor: SecretRedactor) -> str:
    if not body:
        return ""
    text = body[:4096].decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            error = data.get("error")
            candidates = [
                error.get("message") if isinstance(error, dict) else error,
                data.get("message"),
                data.get("detail"),
            ]
            text = next((item for item in candidates if isinstance(item, str) and item), text)
    except json.JSONDecodeError:
        pass
    clean = redactor.scrub(text).replace("\r", " ").replace("\n", " ").strip()
    return clean[:500]


def http_request(
    url: str,
    method: str,
    headers: dict[str, str],
    data: bytes | None,
    timeout: float,
    limit: int,
    phase: str,
    redactor: SecretRedactor,
    validate_redirect: Callable[[str], None] | None = None,
) -> tuple[bytes, str]:
    validate_http_url(url)
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(SafeRedirectHandler(validate_redirect))
    try:
        with opener.open(request, timeout=timeout) as response:
            body = read_limited(response, limit)
            content_type = response.headers.get_content_type().lower()
            return body, content_type
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(4096)
        except OSError:
            body = b""
        detail = error_detail(body, redactor)
        suffix = f": {detail}" if detail else ""
        code = 3 if phase == "generation" else 5
        raise ClientError(f"{phase.capitalize()} HTTP {exc.code}{suffix}", code) from None
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        code = 3 if phase == "generation" else 5
        raise ClientError(f"{phase.capitalize()} request failed: {redactor.scrub(str(reason))}", code) from None


def flatten_strings(value: Any) -> list[str]:
    if value is MISSING or value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    raise ClientError("Configured response value must be a string or an array of strings", 4)


def classify_auto(value: str) -> str:
    if value.startswith("data:"):
        return "base64"
    try:
        parsed = urllib.parse.urlsplit(value)
    except ValueError:
        parsed = None
    if parsed and parsed.scheme.lower() in {"http", "https"} and parsed.hostname:
        return "url"
    return "base64"


def extract_candidates(data: Any, config: dict[str, Any], max_images: int) -> list[tuple[str, str]]:
    items_value = get_pointer(data, config["items_path"])
    if items_value is MISSING:
        raise ClientError(
            f"Response does not contain configured items_path {config['items_path']!r}", 4
        )
    items = items_value if isinstance(items_value, list) else [items_value]
    candidates: list[tuple[str, str]] = []
    for item in items:
        base_path = config["base64_path"]
        url_path = config["url_path"]
        if base_path is not None and base_path == url_path:
            for value in flatten_strings(get_pointer(item, base_path)):
                candidates.append((classify_auto(value), value))
            continue
        base_values = flatten_strings(get_pointer(item, base_path)) if base_path is not None else []
        url_values = flatten_strings(get_pointer(item, url_path)) if url_path is not None else []
        if base_values:
            candidates.extend(("base64", value) for value in base_values)
        elif url_values:
            candidates.extend(("url", value) for value in url_values)
    if not candidates:
        raise ClientError("Response contained no image data at the configured paths", 4)
    if len(candidates) > max_images:
        raise ClientError(
            f"Response returned {len(candidates)} images, above the configured limit of {max_images}",
            4,
        )
    return candidates


def decode_base64_image(value: str, max_bytes: int) -> bytes:
    payload = value
    if value.startswith("data:"):
        match = re.fullmatch(r"data:[^;,]+(?:;[^;,]+)*;base64,(.*)", value, re.DOTALL)
        if not match:
            raise ClientError("Invalid base64 data URI in image response", 4)
        payload = match.group(1)
    compact = re.sub(r"\s+", "", payload)
    if len(compact) > (max_bytes * 4 // 3) + 16:
        raise ClientError(f"Base64 image exceeds the {max_bytes}-byte limit", 4)
    padded = compact + ("=" * (-len(compact) % 4))
    try:
        return base64.b64decode(padded, validate=True)
    except (binascii.Error, ValueError):
        if not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", padded):
            raise ClientError("Invalid base64 image data", 4) from None
        try:
            return base64.urlsafe_b64decode(padded)
        except (binascii.Error, ValueError):
            raise ClientError("Invalid base64 image data", 4) from None


def jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    index = 2
    sof_markers = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    while index + 9 < len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        while index < len(data) and data[index] == 0xFF:
            index += 1
        if index >= len(data):
            break
        marker = data[index]
        index += 1
        if marker in {0xD8, 0xD9} or 0xD0 <= marker <= 0xD7:
            continue
        if index + 2 > len(data):
            break
        segment_length = struct.unpack(">H", data[index:index + 2])[0]
        if marker in sof_markers and index + 7 <= len(data):
            height, width = struct.unpack(">HH", data[index + 3:index + 7])
            return width, height
        if segment_length < 2:
            break
        index += segment_length
    return None


def validate_png_structure(data: bytes) -> None:
    offset = 8
    seen_ihdr = False
    seen_idat = False
    seen_iend = False
    while offset < len(data):
        if offset + 12 > len(data):
            raise ClientError("Provider returned a corrupt or unsafe PNG image", 4)
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        chunk_type = data[offset + 4:offset + 8]
        payload_start = offset + 8
        payload_end = payload_start + length
        chunk_end = payload_end + 4
        if payload_end < payload_start or chunk_end > len(data):
            raise ClientError("Provider returned a corrupt or unsafe PNG image", 4)
        expected_crc = struct.unpack(">I", data[payload_end:chunk_end])[0]
        actual_crc = zlib.crc32(chunk_type)
        actual_crc = zlib.crc32(data[payload_start:payload_end], actual_crc) & 0xFFFFFFFF
        if expected_crc != actual_crc:
            raise ClientError("Provider returned a corrupt or unsafe PNG image", 4)
        if not seen_ihdr:
            if chunk_type != b"IHDR" or length != 13:
                raise ClientError("Provider returned a corrupt or unsafe PNG image", 4)
            seen_ihdr = True
        elif chunk_type == b"IHDR":
            raise ClientError("Provider returned a corrupt or unsafe PNG image", 4)
        if chunk_type == b"IDAT":
            seen_idat = True
        if chunk_type == b"IEND":
            if length != 0 or chunk_end != len(data):
                raise ClientError("Provider returned a corrupt or unsafe PNG image", 4)
            seen_iend = True
            break
        offset = chunk_end
    if not (seen_ihdr and seen_idat and seen_iend):
        raise ClientError("Provider returned a corrupt or unsafe PNG image", 4)


def validate_jpeg_structure(data: bytes) -> None:
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        raise ClientError("Provider returned a corrupt or unsafe JPEG image", 4)
    sof_markers = {
        0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
        0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
    }
    offset = 2
    in_scan = False
    seen_sof = False
    seen_sos = False
    while offset < len(data):
        if data[offset] != 0xFF:
            if not in_scan:
                raise ClientError("Provider returned a corrupt or unsafe JPEG image", 4)
            offset += 1
            continue
        while offset < len(data) and data[offset] == 0xFF:
            offset += 1
        if offset >= len(data):
            break
        marker = data[offset]
        offset += 1
        if in_scan and marker == 0x00:
            continue
        if 0xD0 <= marker <= 0xD7:
            if not in_scan:
                raise ClientError("Provider returned a corrupt or unsafe JPEG image", 4)
            continue
        if marker == 0xD9:
            if seen_sof and seen_sos and offset == len(data):
                return
            raise ClientError("Provider returned a corrupt or unsafe JPEG image", 4)
        if marker in {0xD8, 0x01}:
            continue
        if offset + 2 > len(data):
            break
        segment_length = struct.unpack(">H", data[offset:offset + 2])[0]
        if segment_length < 2 or offset + segment_length > len(data):
            break
        if marker in sof_markers:
            if segment_length < 8:
                break
            height, width = struct.unpack(">HH", data[offset + 3:offset + 7])
            if width <= 0 or height <= 0:
                break
            seen_sof = True
        if marker == 0xDA:
            if not seen_sof or segment_length < 6:
                break
            seen_sos = True
            in_scan = True
        else:
            in_scan = False
        offset += segment_length
    raise ClientError("Provider returned a corrupt or unsafe JPEG image", 4)


def read_gif_sub_blocks(data: bytes, offset: int) -> tuple[int, int]:
    total = 0
    while offset < len(data):
        block_size = data[offset]
        offset += 1
        if block_size == 0:
            return offset, total
        if offset + block_size > len(data):
            break
        total += block_size
        offset += block_size
    raise ClientError("Provider returned a corrupt or unsafe GIF image", 4)


def validate_gif_structure(data: bytes) -> None:
    if len(data) < 14 or data[:6] not in {b"GIF87a", b"GIF89a"}:
        raise ClientError("Provider returned a corrupt or unsafe GIF image", 4)
    offset = 13
    screen_packed = data[10]
    if screen_packed & 0x80:
        offset += 3 * (2 ** ((screen_packed & 0x07) + 1))
    if offset >= len(data):
        raise ClientError("Provider returned a corrupt or unsafe GIF image", 4)
    seen_image = False
    while offset < len(data):
        marker = data[offset]
        if marker == 0x3B:
            if seen_image and offset + 1 == len(data):
                return
            break
        if marker == 0x21:
            if offset + 2 > len(data):
                break
            offset, _ = read_gif_sub_blocks(data, offset + 2)
            continue
        if marker == 0x2C:
            if offset + 10 > len(data):
                break
            image_packed = data[offset + 9]
            offset += 10
            if image_packed & 0x80:
                offset += 3 * (2 ** ((image_packed & 0x07) + 1))
            if offset >= len(data):
                break
            lzw_minimum_code_size = data[offset]
            if not 2 <= lzw_minimum_code_size <= 8:
                break
            offset, image_bytes = read_gif_sub_blocks(data, offset + 1)
            if image_bytes <= 0:
                break
            seen_image = True
            continue
        break
    raise ClientError("Provider returned a corrupt or unsafe GIF image", 4)


def validate_basic_structure(data: bytes, mime: str) -> None:
    if mime == "image/png":
        validate_png_structure(data)
    elif mime == "image/jpeg":
        validate_jpeg_structure(data)
    elif mime == "image/gif":
        validate_gif_structure(data)
    elif mime == "image/bmp":
        declared_size = struct.unpack("<I", data[2:6])[0]
        pixel_offset = struct.unpack("<I", data[10:14])[0]
        if declared_size not in {0, len(data)} or pixel_offset >= len(data):
            raise ClientError("Provider returned a corrupt or unsafe BMP image", 4)


def detect_image(data: bytes) -> tuple[str, str, tuple[int, int] | None]:
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        width, height = struct.unpack(">II", data[16:24])
        return ".png", "image/png", (width, height)
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg", "image/jpeg", jpeg_dimensions(data)
    if data[:6] in {b"GIF87a", b"GIF89a"} and len(data) >= 10:
        width, height = struct.unpack("<HH", data[6:10])
        return ".gif", "image/gif", (width, height)
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp", "image/webp", None
    if len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in {b"avif", b"avis"}:
        return ".avif", "image/avif", None
    if data.startswith(b"BM") and len(data) >= 26:
        width, height = struct.unpack("<ii", data[18:26])
        return ".bmp", "image/bmp", (abs(width), abs(height))
    raise ClientError("Provider returned bytes that are not a supported raster image", 4)


def decoder_dimensions(data: bytes, mime: str) -> tuple[int, int] | None:
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError:
        if mime in {"image/webp", "image/avif"}:
            raise ClientError(
                "Pillow is required to validate WebP or AVIF image responses safely",
                4,
            )
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as image:
                image.verify()
            with Image.open(BytesIO(data)) as image:
                image.load()
                return image.size
    except UnidentifiedImageError:
        raise ClientError("Provider returned an image that cannot be decoded", 4) from None
    except (OSError, SyntaxError, ValueError, Warning, Image.DecompressionBombError) as exc:
        raise ClientError(f"Provider returned a corrupt or unsafe image: {exc}", 4) from None


def validate_image(data: bytes, max_bytes: int) -> tuple[str, str, tuple[int, int] | None]:
    if not data:
        raise ClientError("Provider returned an empty image", 4)
    if len(data) > max_bytes:
        raise ClientError(f"Image exceeds the {max_bytes}-byte limit", 4)
    extension, mime, dimensions = detect_image(data)
    validate_basic_structure(data, mime)
    decoded_dimensions = decoder_dimensions(data, mime)
    if decoded_dimensions is not None:
        dimensions = decoded_dimensions
    if dimensions is not None and (dimensions[0] <= 0 or dimensions[1] <= 0):
        raise ClientError("Provider returned an image with invalid dimensions", 4)
    if dimensions is not None and dimensions[0] * dimensions[1] > MAX_IMAGE_PIXELS:
        raise ClientError(
            f"Provider returned an image above the {MAX_IMAGE_PIXELS}-pixel safety limit",
            4,
        )
    return extension, mime, dimensions


def output_stem(name: str | None) -> str:
    if name is None:
        return f"image-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}"
    if not NAME_PATTERN.fullmatch(name) or name in {".", ".."}:
        raise ClientError("--name must be 1-80 ASCII letters, digits, hyphens, or underscores")
    return name


def output_candidate(
    out_dir: Path,
    stem: str,
    extension: str,
    index: int,
    total: int,
    version: int | None = None,
) -> Path:
    numbered = f"{stem}-{index:02d}" if total > 1 else stem
    suffix = "" if version is None else f"-v{version}"
    return out_dir / f"{numbered}{suffix}{extension}"


def publish_without_overwrite(
    temp_path: Path,
    out_dir: Path,
    stem: str,
    extension: str,
    index: int,
    total: int,
) -> Path:
    candidate = output_candidate(out_dir, stem, extension, index, total)
    version = 2
    while True:
        try:
            os.link(temp_path, candidate)
        except FileExistsError:
            candidate = output_candidate(
                out_dir,
                stem,
                extension,
                index,
                total,
                version,
            )
            version += 1
            continue
        except OSError as exc:
            raise ClientError(f"Cannot publish output image atomically: {exc}", 5) from None
        return candidate


def save_image(
    data: bytes,
    out_dir: Path,
    stem: str,
    index: int,
    total: int,
    overwrite: bool,
    max_bytes: int,
) -> dict[str, Any]:
    extension, mime, dimensions = validate_image(data, max_bytes)
    out_dir.mkdir(parents=True, exist_ok=True)
    destination: Path | None = None
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=out_dir,
            prefix=f".{stem}.",
            suffix=".part",
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if overwrite:
            destination = output_candidate(out_dir, stem, extension, index, total)
            os.replace(temp_path, destination)
        else:
            destination = publish_without_overwrite(
                temp_path,
                out_dir,
                stem,
                extension,
                index,
                total,
            )
            temp_path.unlink()
        temp_path = None
    except OSError as exc:
        raise ClientError(f"Cannot write output image: {exc}", 5) from None
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass

    if destination is None:
        raise ClientError("Cannot determine output image path", 5)
    result: dict[str, Any] = {
        "path": str(destination.resolve()),
        "bytes": len(data),
        "mime": mime,
    }
    if dimensions is not None:
        result["width"], result["height"] = dimensions
    return result


def json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def provider_name(profile: dict[str, Any], path: Path | None) -> str:
    name = profile.get("name")
    if name is not None and not isinstance(name, str):
        raise ClientError("Config name must be a string")
    if name:
        return name
    if path is not None:
        return path.stem
    return "environment"


def run(argv: list[str] | None = None) -> int:
    redactor = SecretRedactor()
    try:
        args = parse_args(argv)
        raw_profile, config_path = load_profile(args.config, redactor)
        url, url_source = resolve_url(args, raw_profile, redactor)
        if url_source in {"cli", "environment"}:
            guard_endpoint_override(raw_profile, url, url_source, redactor)
        profile = expand_profile_for_url_source(raw_profile, url_source, redactor)
        limits = resolve_limits(args, profile)
        variables = resolve_variables(args, profile, redactor)
        count = variables.get("count", 1)
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            raise ClientError("Image count must be a positive integer")
        if count > limits["max_images"]:
            raise ClientError(
                f"Image count {count} exceeds the configured limit of {limits['max_images']}"
            )

        configured_headers = profile_headers(profile, redactor)
        env_key = os.environ.get("THIRD_PARTY_IMAGEGEN_API_KEY")
        if env_key:
            redactor.add(env_key, "THIRD_PARTY_IMAGEGEN_API_KEY")
            configured_headers = merge_headers(
                configured_headers,
                {"Authorization": f"Bearer {env_key}"},
            )
        command_headers = parse_headers(args.header, redactor)
        validate_generation_transport(
            url,
            merge_headers(configured_headers, command_headers),
            profile,
        )
        headers = ensure_default_headers(
            merge_headers(configured_headers, command_headers)
        )
        body = build_request_body(profile, variables)
        response_map = response_config(profile, redactor)
        out_dir = Path(args.out_dir).expanduser().resolve()
        stem = output_stem(args.name)
        profile_name = redactor.scrub(provider_name(profile, config_path))

        if args.dry_run:
            result = {
                "ok": True,
                "dry_run": True,
                "provider": profile_name,
                "request": {
                    "url": redactor.display_url(url),
                    "headers": redactor.redact_value(headers),
                    "body": redactor.redact_value(body),
                },
                "output_dir": str(out_dir),
                "name": stem,
            }
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        request_body = json_bytes(body)
        response_body, content_type = http_request(
            url=url,
            method="POST",
            headers=headers,
            data=request_body,
            timeout=float(limits["timeout_seconds"]),
            limit=int(limits["max_response_bytes"]),
            phase="generation",
            redactor=redactor,
        )

        images: list[bytes] = []
        try:
            detect_image(response_body)
            images.append(response_body)
        except ClientError:
            if content_type.startswith("image/"):
                raise ClientError("Generation response declared an image but had invalid image bytes", 4)
            try:
                response_json = json.loads(response_body.decode("utf-8-sig"))
            except (UnicodeError, json.JSONDecodeError):
                raise ClientError("Generation response was neither a supported image nor valid JSON", 4) from None
            candidates = extract_candidates(response_json, response_map, int(limits["max_images"]))
            configured_download_headers = response_map["download_headers"]
            allowed_download_origins = response_map["allowed_download_origins"]
            allow_private_network = response_map["allow_private_network"]
            allow_insecure_http = bool(profile.get("allow_insecure_http", False))
            for kind, value in candidates:
                if kind == "base64":
                    images.append(decode_base64_image(value, int(limits["max_image_bytes"])))
                else:
                    approved_origin = download_origin_is_approved(
                        value,
                        url,
                        allowed_download_origins,
                    )
                    if configured_download_headers and not approved_origin:
                        raise ClientError(
                            "Refusing to send response.download_headers to an unapproved image "
                            "origin; add its exact origin to response.allowed_download_origins",
                            5,
                        )
                    validate_download_url(
                        value,
                        url,
                        allowed_download_origins,
                        allow_private_network,
                        allow_insecure_http,
                    )
                    for _, query_value in urllib.parse.parse_qsl(
                        urllib.parse.urlsplit(value).query, keep_blank_values=True
                    ):
                        redactor.add(query_value, "IMAGE_URL_QUERY")
                    download_headers = (
                        dict(configured_download_headers) if approved_origin else {}
                    )
                    validate_generation_transport(
                        value,
                        download_headers,
                        profile,
                        error_code=5,
                    )
                    if not any(name.lower() == "user-agent" for name in download_headers):
                        download_headers["User-Agent"] = "Codex-third-party-imagegen/0.2"
                    image_body, _ = http_request(
                        url=value,
                        method="GET",
                        headers=download_headers,
                        data=None,
                        timeout=float(limits["timeout_seconds"]),
                        limit=int(limits["max_image_bytes"]),
                        phase="image download",
                        redactor=redactor,
                        validate_redirect=lambda redirect_url: validate_download_url(
                            redirect_url,
                            url,
                            allowed_download_origins,
                            allow_private_network,
                            allow_insecure_http,
                        ),
                    )
                    images.append(image_body)

        if len(images) > int(limits["max_images"]):
            raise ClientError("Provider returned more images than the configured limit", 4)
        for image in images:
            validate_image(image, int(limits["max_image_bytes"]))
        files = [
            save_image(
                data=image,
                out_dir=out_dir,
                stem=stem,
                index=index,
                total=len(images),
                overwrite=args.overwrite,
                max_bytes=int(limits["max_image_bytes"]),
            )
            for index, image in enumerate(images, start=1)
        ]
        result = {"ok": True, "provider": profile_name, "files": files}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except ClientError as exc:
        error = {"ok": False, "error": redactor.scrub(str(exc)), "code": exc.code}
        print(json.dumps(error, ensure_ascii=False), file=sys.stderr)
        return exc.code
    except KeyboardInterrupt:
        print(json.dumps({"ok": False, "error": "Cancelled", "code": 130}), file=sys.stderr)
        return 130
    except Exception as exc:
        message = redactor.scrub(f"Unexpected {type(exc).__name__}: {exc}")
        print(json.dumps({"ok": False, "error": message, "code": 1}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(run())
