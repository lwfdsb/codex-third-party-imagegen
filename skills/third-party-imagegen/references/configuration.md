# Configuration

Use a JSON provider profile when the endpoint is not OpenAI-compatible. The default profile path is `~/.codex/third-party-imagegen.json`. Override it with `--config` or `THIRD_PARTY_IMAGEGEN_CONFIG`.

## Complete Shape

```json
{
  "name": "provider-name",
  "endpoint_url": "${PROVIDER_IMAGE_URL}",
  "allow_insecure_http": false,
  "headers": {
    "Authorization": "Bearer ${PROVIDER_IMAGE_API_KEY}"
  },
  "defaults": {
    "model": "provider-model",
    "size": "1024x1024",
    "count": 1
  },
  "request": {
    "template": {},
    "fields": {
      "prompt": "/prompt",
      "model": "/model",
      "size": "/size",
      "count": "/n",
      "quality": "/quality"
    }
  },
  "response": {
    "items_path": "/data",
    "base64_path": "/b64_json",
    "url_path": "/url",
    "download_headers": {},
    "allowed_download_origins": [],
    "allow_private_network": false
  },
  "limits": {
    "timeout_seconds": 300,
    "max_images": 16,
    "max_image_bytes": 52428800,
    "max_response_bytes": 67108864
  }
}
```

Do not store literal keys or tokens in this file. `${ENV_NAME}` interpolation works in string values anywhere in the profile and fails closed when the named variable is missing.

## Request Mapping

`request.template` is the JSON body base. `request.fields` maps runtime variables to RFC 6901 JSON Pointers. A configured `fields` object replaces the OpenAI-compatible defaults completely, so unsupported fields are not sent accidentally.

The built-in runtime variables are `prompt`, `model`, `size`, `count`, `quality`, and `negative_prompt`. Add provider-specific variables with `--var NAME=TEXT` or typed values with `--var-json NAME=JSON`.

Example for a nested provider request:

```json
{
  "name": "nested-provider",
  "endpoint_url": "${NESTED_IMAGE_URL}",
  "headers": {
    "X-API-Key": "${NESTED_IMAGE_KEY}"
  },
  "defaults": {
    "model": "illustration-v2",
    "count": 1,
    "seed": 1234
  },
  "request": {
    "template": {
      "input": {},
      "parameters": {}
    },
    "fields": {
      "prompt": "/input/text",
      "negative_prompt": "/input/negative",
      "model": "/parameters/model",
      "count": "/parameters/samples",
      "seed": "/parameters/seed"
    }
  },
  "response": {
    "items_path": "/result/images",
    "base64_path": "",
    "url_path": null
  }
}
```

JSON Pointer escapes `/` as `~1` and `~` as `~0`. Use an empty pointer `""` for the current value. When a pointer traverses an array, use a numeric token such as `/outputs/0/url`; establish array containers in `request.template` before writing into them.

## Response Mapping

- OpenAI base64 or URL: keep the defaults.
- Top-level object: set `items_path` to `""` and point `base64_path` or `url_path` at the field.
- Array of URLs: set `items_path` to the array pointer, `url_path` to `""`, and `base64_path` to `null`.
- Array of base64 strings: set `items_path` to the array pointer, `base64_path` to `""`, and `url_path` to `null`.
- Direct `image/*` response: no response mapping is required.

Returned URLs are downloaded without generation headers. Put only the minimum required headers in `response.download_headers`; use environment placeholders for any secret value.

`response.download_headers` are sent only when the image URL is on the generation endpoint's origin or an exact origin listed in `response.allowed_download_origins`. Cross-origin redirects keep only `Accept` and `User-Agent` headers.

Every cross-origin image download must match an exact origin in `allowed_download_origins`, including public HTTPS CDNs. Redirect targets are checked with the same policy. Loopback, private, link-local, and other non-public cross-origin targets also require `response.allow_private_network: true`. For example, a trusted local image service needs both `"allowed_download_origins": ["http://127.0.0.1:8080"]` and `"allow_private_network": true`.

Generation endpoints may use plain HTTP without credentials. Credentialed plain HTTP is allowed for loopback development endpoints only. Set top-level `allow_insecure_http` to `true` only for a trusted non-loopback development service; production providers should use HTTPS.

PNG, JPEG, GIF, and BMP responses receive standard-library structural validation. WebP and AVIF require Pillow so the client can decode and verify them before writing; install it with `python -m pip install Pillow` when a provider returns those formats.

## CLI

```text
imagegen.py (--prompt TEXT | --prompt-file UTF8_FILE)
            [--config FILE] [--endpoint-url URL]
            [--model MODEL] [--size SIZE] [--count N] [--quality VALUE]
            [--negative-prompt TEXT] [--var NAME=TEXT]
            [--var-json NAME=JSON] [--header NAME=VALUE]
            [--out-dir DIR] [--name STEM] [--timeout SECONDS]
            [--dry-run] [--overwrite]
```

Command-line values override environment variables, which override profile values. The endpoint order is `--endpoint-url`, `THIRD_PARTY_IMAGEGEN_URL`, `config.endpoint_url`, then legacy `config.url`. `--url` remains an alias for older commands. When either CLI or environment override changes the origin of a profile containing origin-bound headers, the client stops instead of sending those headers to the new origin; use a matching profile. `--header` accepts non-secret static metadata only and rejects credential-like header names. Put authentication headers in the profile and interpolate their values from environment variables. `THIRD_PARTY_IMAGEGEN_API_KEY` overrides a profile `Authorization` header when both are set.

The client intentionally supports synchronous JSON and direct-image endpoints only. Async task polling, multipart uploads, masks, and provider-specific editing protocols require a provider adapter based on that provider's documentation.
