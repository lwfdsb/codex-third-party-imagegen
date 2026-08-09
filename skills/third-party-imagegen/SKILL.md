---
name: third-party-imagegen
description: Generate images through a user-provided or configured third-party HTTP image API and save the results locally. Use when the user explicitly mentions a third-party image API, custom image endpoint, custom API URL or Base URL, OpenAI-compatible image endpoint, external image provider, or asks to generate an image through their own provider. Do not trigger for generic image-generation requests that do not specify an external API.
---

# Third-party Image Generation

Use `scripts/imagegen.py` as the deterministic client. Keep API credentials out of prompts, command arguments, config files, logs, and final responses.

## Workflow

1. Determine whether the provider exposes an exact synchronous generation endpoint or only a Base URL. Ask for the exact endpoint when it cannot be derived from provider documentation.
2. Use the environment-only quick path for an OpenAI-compatible endpoint. Read custom-schema details from `references/configuration.md` only when the provider differs from that shape.
3. Store secrets only in environment variables. Never ask the user to paste a complete key into chat. Never print a secret-bearing environment variable, header, request, response, or signed URL.
4. Run `--dry-run` before the first paid request for a new configuration. Confirm the redacted URL, request body, and output directory without making a network call.
5. Generate into an absolute path under the current workspace, normally `<workspace>/output/imagegen`. Pass a short ASCII `--name` that describes the asset.
6. Parse the script's JSON result. Confirm every returned path exists. Do not treat a remote URL as the final deliverable.
7. Render each finished image with its absolute local path and report the provider profile plus the prompt used. Do not include raw API responses or base64 data.

## OpenAI-compatible Quick Path

Use these environment variables:

- `THIRD_PARTY_IMAGEGEN_URL`: exact generation endpoint, such as a provider's `/v1/images/generations` URL; it overrides `endpoint_url` in the provider config
- `THIRD_PARTY_IMAGEGEN_API_KEY`: optional bearer token
- `THIRD_PARTY_IMAGEGEN_MODEL`: optional default model
- `THIRD_PARTY_IMAGEGEN_CONFIG`: optional absolute path to a provider config file

Invoke the script from the user's working directory and pass an absolute output directory:

```powershell
python "<skill-dir>\scripts\imagegen.py" `
  --endpoint-url "https://provider.example/v1/images/generations" `
  --prompt "A precise description of the requested image" `
  --size 1024x1024 `
  --out-dir "<workspace>\output\imagegen" `
  --name "descriptive-asset-name" `
  --dry-run
```

Remove `--dry-run` only after the redacted request is correct. Add `--model`, `--quality`, or `--count` only when the provider supports them.

On Windows, put Chinese, non-ASCII, or multiline prompts in a UTF-8 file and use `--prompt-file <path>` instead of `--prompt`. This avoids terminal code-page corruption. Keep the prompt file in the workspace and remove it after delivery when it is only temporary.

## Prompt Handling

Keep a concrete user prompt intact when it is already specific. Otherwise organize it in this order: scene or backdrop, subject, key details, constraints, and output use. Quote required visible text verbatim. Use one job per distinct asset; use `--count` only for variants of the same prompt.

## Failures

- Do not blindly retry a failed generation POST because the provider may have accepted and billed it before the connection failed.
- Treat `4xx` responses as configuration or request errors. Correct the request before another call.
- For `429` or `5xx`, report the provider status and let the user decide whether to retry unless their request already authorizes persistence.
- If the provider returns a task ID instead of an image, stop and read its API documentation. This version supports synchronous JSON or direct-image responses; add a provider-specific polling adapter rather than guessing.
- If the provider needs multipart upload or image editing, add a provider-specific adapter. Do not embed input images into an undocumented JSON field.
- Never forward generation authentication headers to a returned image URL unless `response.download_headers` explicitly configures them.
- Send configured download headers only to the generation origin or an exact `response.allowed_download_origins` entry. Do not weaken private-network or plain-HTTP download checks without an explicit trusted origin.

## Output Rules

- Keep final files in the user's workspace, not in this plugin directory or a temporary directory.
- Do not silently overwrite output. Let the script choose a `-v2` name, or use `--overwrite` only when the user explicitly requested replacement.
- Use the returned MIME type and detected file format, not the provider URL suffix.
- Install Pillow before accepting WebP or AVIF responses; PNG, JPEG, GIF, and BMP use built-in structural validation when Pillow is unavailable.
- In Codex Desktop, display each result as `![Generated image](ABSOLUTE_PATH)`.

Read `references/configuration.md` for custom request fields, response paths, environment interpolation, limits, and CLI examples.
