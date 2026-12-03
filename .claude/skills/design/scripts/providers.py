#!/usr/bin/env python3
"""Shared AI image generation providers, environment loader, and SSRF-safe HTTP helpers.

Supports five image generation providers:
- ``gemini``: Google Gemini (lazy ``google-genai`` import)
- ``atlas``: Atlas Cloud asynchronous image generation API
- ``muapi``: MuAPI asynchronous image generation API
- ``uberllm``: UberLLM OpenAI-compatible ``b64_json`` image generation API
- ``openai``: OpenAI Images API using Python stdlib ``urllib.request`` only
"""

import base64
import binascii
import ipaddress
import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

PROVIDERS = ("gemini", "atlas", "muapi", "uberllm", "openai")

IMAGE_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}

ASPECT_RATIOS = ["1:1", "16:9", "9:16", "4:3", "3:4"]
DEFAULT_ASPECT_RATIO = "1:1"

DEFAULT_GEMINI_FLASH = "gemini-2.5-flash-image"
DEFAULT_GEMINI_PRO = "gemini-3-pro-image"
GEMINI_FLASH_DEFAULT = DEFAULT_GEMINI_FLASH
GEMINI_PRO_DEFAULT = DEFAULT_GEMINI_PRO

ATLAS_MODEL = "google/nano-banana-2-lite/text-to-image"
ATLAS_API_BASE = "https://api.atlascloud.ai/api/v1"
ATLAS_POLL_INTERVAL = 2
ATLAS_MAX_POLLS = 90

MUAPI_MODEL = "nano-banana"
MUAPI_MODELS = ("nano-banana", "nano-banana-pro")
MUAPI_API_BASE = "https://api.muapi.ai/api/v1"
MUAPI_POLL_INTERVAL = 2
MUAPI_MAX_POLLS = 90

UBERLLM_MODEL = "google/venice-nano-banana-2-lite"
UBERLLM_API_BASE = "https://api.uberllm.dev/v1"

OPENAI_MODEL = "gpt-image-1"
OPENAI_API_BASE = "https://api.openai.com/v1"

HTTP_USER_AGENT = "ui-ux-pro-max/2.5 (design generation)"

DEFAULT_GEMINI_SAFETY_SETTINGS = (
    ("HARM_CATEGORY_HATE_SPEECH", "BLOCK_LOW_AND_ABOVE"),
    ("HARM_CATEGORY_DANGEROUS_CONTENT", "BLOCK_LOW_AND_ABOVE"),
    ("HARM_CATEGORY_SEXUALLY_EXPLICIT", "BLOCK_LOW_AND_ABOVE"),
    ("HARM_CATEGORY_HARASSMENT", "BLOCK_LOW_AND_ABOVE"),
)

_OPENAI_GPT_IMAGE_SIZES = {
    "1:1": "1024x1024",
    "16:9": "1536x1024",
    "4:3": "1536x1024",
    "9:16": "1024x1536",
    "3:4": "1024x1536",
}

_OPENAI_DALLE3_SIZES = {
    "1:1": "1024x1024",
    "16:9": "1792x1024",
    "4:3": "1792x1024",
    "9:16": "1024x1792",
    "3:4": "1024x1792",
}

_SENSITIVE_REDIRECT_HEADERS = {"authorization", "x-api-key"}


def configure_utf8_stdio():
    """Ensure stdout/stderr use UTF-8 on non-UTF-8 console pipes (e.g. Windows cp1252)."""
    for stream in (sys.stdout, sys.stderr):
        encoding = getattr(stream, "encoding", None)
        if (
            encoding
            and encoding.lower().replace("-", "") != "utf8"
            and hasattr(stream, "reconfigure")
        ):
            stream.reconfigure(encoding="utf-8", errors=stream.errors)


def load_env():
    """Load .env files in priority order without overwriting existing environment variables."""
    env_paths = [
        Path(__file__).resolve().parent.parent / ".env",
        Path.home() / ".claude" / "skills" / ".env",
        Path.home() / ".claude" / ".env",
    ]
    for env_path in env_paths:
        if env_path.exists():
            with open(env_path, encoding="utf-8", errors="replace") as handle:
                for raw_line in handle:
                    line = raw_line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        key, value = line.split("=", 1)
                        key = key.strip()
                        if key and key not in os.environ:
                            os.environ[key] = value.strip().strip("\"'")


configure_utf8_stdio()
load_env()


def get_gemini_flash_model():
    """Return configured Gemini Flash image model ID."""
    return os.environ.get("GEMINI_FLASH_IMAGE_MODEL") or DEFAULT_GEMINI_FLASH


def get_gemini_pro_model():
    """Return configured Gemini Pro image model ID."""
    return os.environ.get("GEMINI_PRO_IMAGE_MODEL") or DEFAULT_GEMINI_PRO


def _is_public_ip(addr):
    return addr.is_global and not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def _validate_public_https_url(url):
    """Validate that url is an HTTPS URL without credentials, local hostnames, or non-public IPs."""
    if not isinstance(url, str):
        raise ValueError("Provider returned an invalid media URL")

    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("Provider returned an invalid media URL")

    hostname = parsed.hostname.lower().rstrip(".")
    if hostname == "localhost" or hostname.endswith(
        (".localhost", ".local", ".internal")
    ):
        raise ValueError("Provider media URL used a local hostname")

    if "%" in hostname:
        raise ValueError("Provider media URL used a non-public address")

    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        return

    if not _is_public_ip(ip):
        raise ValueError("Provider media URL used a non-public address")
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        if not _is_public_ip(ip.ipv4_mapped):
            raise ValueError("Provider media URL used a non-public address")


class _SafeRedirectHandler(HTTPRedirectHandler):
    """Reject redirects to non-public/non-HTTPS destinations and strip auth on host change."""

    def __init__(self, validate_url=None):
        super().__init__()
        self._validate_url = validate_url

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validator = self._validate_url or _validate_public_https_url
        validator(newurl)
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            orig_host = (urlparse(req.full_url).hostname or "").lower().rstrip(".")
            next_host = (urlparse(newurl).hostname or "").lower().rstrip(".")
            if orig_host != next_host:
                for header_map in (new_req.headers, new_req.unredirected_hdrs):
                    for key in list(header_map.keys()):
                        if key.lower() in _SENSITIVE_REDIRECT_HEADERS:
                            del header_map[key]
        return new_req


def _json_request(
    url,
    api_key,
    method="GET",
    payload=None,
    api_key_header="Authorization",
    *,
    opener_factory=None,
    user_agent=HTTP_USER_AGENT,
):
    """Send a JSON HTTP request with SSRF-safe redirect handling."""
    if api_key_header == "Authorization":
        auth_value = f"Bearer {api_key}"
    elif api_key_header == "x-api-key":
        auth_value = api_key
    else:
        raise ValueError("Unsupported API key header")

    opener = opener_factory or build_opener
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request(
        url,
        data=body,
        method=method,
        headers={
            api_key_header: auth_value,
            "Accept": "application/json",
            "User-Agent": user_agent,
            **({"Content-Type": "application/json"} if body is not None else {}),
        },
    )
    try:
        with opener(_SafeRedirectHandler()).open(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"Provider request failed ({exc.code}): {detail[:300]}"
        ) from exc
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Provider request failed: {exc}") from exc


def _image_type_from_bytes(data):
    """Return the MIME type of PNG, JPEG or WebP bytes, or None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _path_for_image_type(output_path, mime_type):
    """Return output_path with the extension matching mime_type (unknown keeps requested path)."""
    normalized_mime = (mime_type or "").split(";")[0].strip().lower()
    extension = IMAGE_EXTENSIONS.get(normalized_mime)
    path = Path(output_path)
    suffix = path.suffix.lower()
    if (
        extension is None
        or suffix == extension
        or (suffix, extension) == (".jpeg", ".jpg")
    ):
        return str(output_path) if isinstance(output_path, Path) else output_path
    return str(path.with_suffix(extension))


def _download_image(
    url,
    output_path,
    provider_name,
    *,
    validate_url=None,
    opener_factory=None,
    user_agent=HTTP_USER_AGENT,
    path_for_image_type_fn=None,
):
    """Download an image from a validated public HTTPS URL without forwarding API keys."""
    validator = validate_url or _validate_public_https_url
    opener = opener_factory or build_opener
    path_fn = path_for_image_type_fn or _path_for_image_type
    validator(url)
    request = Request(
        url,
        headers={"Accept": "image/*", "User-Agent": user_agent},
    )
    try:
        with opener(_SafeRedirectHandler(validate_url=validator)).open(
            request, timeout=120
        ) as response:
            content_type = (response.headers.get_content_type() or "").lower()
            if not content_type.startswith("image/"):
                raise RuntimeError(
                    f"{provider_name} output is not an image ({content_type})"
                )
            image_data = response.read()
    except (HTTPError, URLError, TimeoutError) as exc:
        raise RuntimeError(f"Unable to download {provider_name} image: {exc}") from exc

    if not image_data:
        raise RuntimeError(f"{provider_name} returned an empty image")

    saved_path = path_fn(output_path, content_type)
    Path(saved_path).parent.mkdir(parents=True, exist_ok=True)
    with open(saved_path, "wb") as output_file:
        output_file.write(image_data)
    return str(saved_path)


def _atlas_prediction_data(response):
    if not isinstance(response, dict):
        raise TypeError("Atlas Cloud returned an invalid response")
    if response.get("code") not in (None, 0, 200):
        raise RuntimeError(response.get("message") or "Atlas Cloud request failed")
    data = response.get("data")
    if not isinstance(data, dict):
        raise TypeError("Atlas Cloud response did not include prediction data")
    return data


def generate_with_atlas(
    prompt,
    output_path,
    aspect_ratio="1:1",
    api_key=None,
    model=ATLAS_MODEL,
    *,
    request_fn=None,
    download_fn=None,
    sleep_fn=None,
    path_for_image_type_fn=None,
    api_base=ATLAS_API_BASE,
):
    """Generate an image via Atlas Cloud's async prediction API and return saved path."""
    resolved_key = os.environ.get("ATLASCLOUD_API_KEY") if api_key is None else api_key
    if not resolved_key:
        raise RuntimeError("ATLASCLOUD_API_KEY not set")

    model = model or ATLAS_MODEL
    resolved_base = (api_base or ATLAS_API_BASE).rstrip("/")
    req_fn = request_fn or _json_request
    path_fn = path_for_image_type_fn or _path_for_image_type
    sleeper = sleep_fn or time.sleep
    downloader = download_fn or (
        lambda url, dest: _download_image(
            url,
            dest,
            "image provider",
            path_for_image_type_fn=path_fn,
        )
    )

    payload = {
        "model": model,
        "prompt": prompt,
        "aspect_ratio": aspect_ratio,
    }
    response = req_fn(
        f"{resolved_base}/model/generateImage",
        resolved_key,
        method="POST",
        payload=payload,
    )
    data = _atlas_prediction_data(response)
    prediction_id = data.get("id")
    if not prediction_id:
        raise RuntimeError("Atlas Cloud did not return a prediction ID")

    for poll_number in range(ATLAS_MAX_POLLS + 1):
        status = str(data.get("status", "")).lower()
        if status == "completed":
            outputs = data.get("outputs")
            if (
                not isinstance(outputs, list)
                or not outputs
                or not isinstance(outputs[0], str)
            ):
                raise RuntimeError("Atlas Cloud completed without an image URL")
            saved = downloader(outputs[0], output_path)
            return str(saved) if isinstance(saved, (str, Path)) else str(output_path)
        if status in {"failed", "timeout", "canceled", "cancelled"}:
            raise RuntimeError(data.get("error") or f"Atlas Cloud prediction {status}")
        if poll_number == ATLAS_MAX_POLLS:
            break
        sleeper(ATLAS_POLL_INTERVAL)
        data = _atlas_prediction_data(
            req_fn(
                f"{resolved_base}/model/prediction/{prediction_id}",
                resolved_key,
            )
        )

    raise RuntimeError("Atlas Cloud prediction timed out while polling")


def _muapi_response_objects(response):
    if not isinstance(response, dict):
        raise TypeError("MuAPI returned an invalid response")
    objects = [response]
    for key in ("data", "output", "result"):
        value = response.get(key)
        if isinstance(value, dict) and value not in objects:
            objects.append(value)
    return objects


def _muapi_response_value(response, keys):
    for item in _muapi_response_objects(response):
        for key in keys:
            value = item.get(key)
            if value not in (None, ""):
                return value
    return None


def _muapi_error(response):
    value = _muapi_response_value(response, ("error", "message", "detail"))
    if isinstance(value, str):
        return value[:300]
    return "MuAPI request failed"


def _muapi_result_url(response, validate_url=None):
    validator = validate_url or _validate_public_https_url
    for item in _muapi_response_objects(response):
        urls = item.get("urls")
        if not isinstance(urls, dict) or "get" not in urls:
            continue
        result_url = urls.get("get")
        if not isinstance(result_url, str) or not result_url:
            raise RuntimeError(
                "MuAPI creation response did not include a valid HTTPS result URL"
            )
        try:
            validator(result_url)
        except ValueError as exc:
            raise RuntimeError(
                "MuAPI creation response did not include a valid HTTPS result URL"
            ) from exc
        return result_url

    raise RuntimeError(
        "MuAPI creation response did not include a valid HTTPS result URL"
    )


def _muapi_output_url(response):
    for item in _muapi_response_objects(response):
        outputs = item.get("outputs")
        if isinstance(outputs, list):
            for output in outputs:
                if isinstance(output, str) and output.startswith("https://"):
                    return output
                if isinstance(output, dict):
                    for key in ("url", "image_url"):
                        value = output.get(key)
                        if isinstance(value, str) and value.startswith("https://"):
                            return value
    raise RuntimeError("MuAPI completed without an HTTPS image URL")


def generate_with_muapi(
    prompt,
    output_path,
    aspect_ratio="1:1",
    api_key=None,
    model=MUAPI_MODEL,
    *,
    request_fn=None,
    download_fn=None,
    sleep_fn=None,
    validate_url=None,
    path_for_image_type_fn=None,
    api_base=MUAPI_API_BASE,
    allowed_models=MUAPI_MODELS,
):
    """Generate an image via MuAPI's async prediction API and return saved path."""
    resolved_key = os.environ.get("MUAPI_API_KEY") if api_key is None else api_key
    if not resolved_key:
        raise RuntimeError("MUAPI_API_KEY not set")
    model = model or MUAPI_MODEL
    if model not in allowed_models:
        raise RuntimeError(
            f"Unsupported MuAPI logo model: {model}. "
            f"Choose one of: {', '.join(allowed_models)}"
        )

    resolved_base = (api_base or MUAPI_API_BASE).rstrip("/")
    req_fn = request_fn or _json_request
    validator = validate_url or _validate_public_https_url
    path_fn = path_for_image_type_fn or _path_for_image_type
    sleeper = sleep_fn or time.sleep
    downloader = download_fn or (
        lambda url, dest: _download_image(
            url,
            dest,
            "MuAPI",
            validate_url=validator,
            path_for_image_type_fn=path_fn,
        )
    )

    payload = {
        "prompt": prompt,
        "aspect_ratio": aspect_ratio,
    }
    response = req_fn(
        f"{resolved_base}/{model}",
        resolved_key,
        method="POST",
        payload=payload,
        api_key_header="x-api-key",
    )
    request_id = _muapi_response_value(response, ("request_id", "id"))
    if not isinstance(request_id, str) or not request_id:
        raise RuntimeError("MuAPI did not return a request ID")
    result_url = _muapi_result_url(response, validate_url=validator)

    data = response
    for poll_number in range(MUAPI_MAX_POLLS + 1):
        status = _muapi_response_value(data, ("status",))
        normalized_status = str(status or "").lower()
        if normalized_status in {"completed", "succeeded", "success"}:
            saved = downloader(_muapi_output_url(data), output_path)
            return str(saved) if isinstance(saved, (str, Path)) else str(output_path)
        if normalized_status in {
            "failed",
            "error",
            "timeout",
            "canceled",
            "cancelled",
        }:
            raise RuntimeError(
                f"MuAPI generation {normalized_status}: {_muapi_error(data)}"
            )
        if poll_number == MUAPI_MAX_POLLS:
            break

        sleeper(MUAPI_POLL_INTERVAL)
        data = req_fn(
            result_url,
            resolved_key,
            api_key_header="x-api-key",
        )

    raise RuntimeError("MuAPI prediction timed out while polling")


def _save_base64_image(encoded, output_path, provider_name, path_for_image_type_fn):
    try:
        image_data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise RuntimeError(f"{provider_name} returned invalid image data") from exc

    mime_type = _image_type_from_bytes(image_data)
    if mime_type is None:
        raise RuntimeError(
            f"{provider_name} output is not a PNG, JPEG or WebP image"
        )
    saved_path = path_for_image_type_fn(output_path, mime_type)
    if str(saved_path) != str(output_path):
        print(
            f"{provider_name} returned {mime_type}, "
            f"so saving as {saved_path} instead of {output_path}"
        )
    Path(saved_path).parent.mkdir(parents=True, exist_ok=True)
    with open(saved_path, "wb") as output_file:
        output_file.write(image_data)
    return str(saved_path)


def generate_with_uberllm(
    prompt,
    output_path,
    aspect_ratio="1:1",
    api_key=None,
    model=UBERLLM_MODEL,
    *,
    request_fn=None,
    path_for_image_type_fn=None,
    api_base=UBERLLM_API_BASE,
):
    """Generate an image via UberLLM (b64_json) and return the saved path."""
    resolved_key = os.environ.get("UBERLLM_API_KEY") if api_key is None else api_key
    if not resolved_key:
        raise RuntimeError("UBERLLM_API_KEY not set")

    model = model or UBERLLM_MODEL
    resolved_base = (api_base or UBERLLM_API_BASE).rstrip("/")
    req_fn = request_fn or _json_request
    path_fn = path_for_image_type_fn or _path_for_image_type
    response = req_fn(
        f"{resolved_base}/images/generations",
        resolved_key,
        method="POST",
        payload={
            "model": model,
            "prompt": prompt,
            "n": 1,
            "aspect_ratio": aspect_ratio,
            "response_format": "b64_json",
        },
    )
    data = response.get("data") if isinstance(response, dict) else None
    first = data[0] if isinstance(data, list) and data else None
    encoded = first.get("b64_json") if isinstance(first, dict) else None
    if not isinstance(encoded, str) or not encoded:
        raise RuntimeError("UberLLM did not return an image")

    return _save_base64_image(encoded, output_path, "UberLLM", path_fn)


def _openai_size_for_aspect_ratio(aspect_ratio, model):
    if model.startswith("dall-e-3"):
        return _OPENAI_DALLE3_SIZES.get(aspect_ratio, "1024x1024")
    if model.startswith("dall-e-2"):
        return "1024x1024"
    return _OPENAI_GPT_IMAGE_SIZES.get(aspect_ratio, "1024x1024")


def _build_openai_payload(prompt, aspect_ratio, model):
    payload = {
        "model": model,
        "prompt": prompt,
        "n": 1,
        "size": _openai_size_for_aspect_ratio(aspect_ratio, model),
    }
    if model.startswith("dall-e-"):
        payload["response_format"] = "b64_json"
    return payload


def generate_with_openai(
    prompt,
    output_path,
    aspect_ratio="1:1",
    api_key=None,
    model=OPENAI_MODEL,
    *,
    base_url=None,
    request_fn=None,
    download_fn=None,
    path_for_image_type_fn=None,
):
    """Generate an image via OpenAI Images API (stdlib urllib only) and return saved path."""
    resolved_key = os.environ.get("OPENAI_API_KEY") if api_key is None else api_key
    if not resolved_key:
        raise RuntimeError("OPENAI_API_KEY not set")

    model = model or OPENAI_MODEL
    resolved_base = (
        base_url
        if base_url
        else (os.environ.get("OPENAI_BASE_URL") or OPENAI_API_BASE)
    ).rstrip("/")
    req_fn = request_fn or _json_request
    path_fn = path_for_image_type_fn or _path_for_image_type

    payload = _build_openai_payload(prompt, aspect_ratio, model)
    response = req_fn(
        f"{resolved_base}/images/generations",
        resolved_key,
        method="POST",
        payload=payload,
    )

    data = response.get("data") if isinstance(response, dict) else None
    first = data[0] if isinstance(data, list) and data else None
    if not isinstance(first, dict):
        raise RuntimeError("OpenAI did not return an image")

    encoded = first.get("b64_json")
    if isinstance(encoded, str) and encoded:
        return _save_base64_image(encoded, output_path, "OpenAI", path_fn)

    image_url = first.get("url")
    if isinstance(image_url, str) and image_url:
        downloader = download_fn or (
            lambda url, dest: _download_image(
                url,
                dest,
                "OpenAI",
                path_for_image_type_fn=path_fn,
            )
        )
        saved = downloader(image_url, output_path)
        return str(saved) if isinstance(saved, (str, Path)) else str(output_path)

    raise RuntimeError("OpenAI did not return an image")


def generate_with_gemini(
    prompt,
    output_path,
    aspect_ratio="1:1",
    *,
    api_key=None,
    model=None,
    use_pro=False,
    contents=None,
    client=None,
    response_modalities=None,
    safety_settings=None,
    path_for_image_type_fn=None,
):
    """Generate an image via Google Gemini (lazy google-genai import) and return saved path."""
    resolved_key = (
        (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
        if api_key is None
        else api_key
    )
    if not resolved_key and (client is None or api_key is not None):
        raise RuntimeError("GEMINI_API_KEY not set")

    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise RuntimeError(
            "google-genai package not installed; run: pip install google-genai"
        ) from exc

    path_fn = path_for_image_type_fn or _path_for_image_type
    active_client = client if client is not None else genai.Client(api_key=resolved_key)
    resolved_model = model or (
        get_gemini_pro_model() if use_pro else get_gemini_flash_model()
    )

    config_kwargs = {
        "response_modalities": list(response_modalities or ["IMAGE", "TEXT"]),
        "image_config": types.ImageConfig(aspect_ratio=aspect_ratio),
    }
    if safety_settings and hasattr(types, "SafetySetting"):
        config_kwargs["safety_settings"] = [
            types.SafetySetting(category=category, threshold=threshold)
            for category, threshold in safety_settings
        ]

    response = active_client.models.generate_content(
        model=resolved_model,
        contents=contents if contents is not None else prompt,
        config=types.GenerateContentConfig(**config_kwargs),
    )

    candidates = getattr(response, "candidates", None) or []
    parts = (
        getattr(getattr(candidates[0], "content", None), "parts", None)
        if candidates
        else None
    )
    for part in parts or []:
        inline_data = getattr(part, "inline_data", None)
        mime_type = getattr(inline_data, "mime_type", None) or ""
        if inline_data and mime_type.startswith("image/"):
            saved_path = path_fn(output_path, mime_type)
            if str(saved_path) != str(output_path):
                print(
                    f"Gemini returned {mime_type}, "
                    f"so saving as {saved_path} instead of {output_path}"
                )
            Path(saved_path).parent.mkdir(parents=True, exist_ok=True)
            with open(saved_path, "wb") as output_file:
                output_file.write(inline_data.data)
            return str(saved_path)

    raise RuntimeError("Gemini did not return an image")


def build_dry_run_info(
    provider,
    prompt,
    aspect_ratio=DEFAULT_ASPECT_RATIO,
    *,
    model=None,
    use_pro=False,
    output_path=None,
    base_url=None,
    response_modalities=None,
    logo_image=None,
    has_logo_image=False,
):
    """Build sanitized provider request metadata for --dry-run without API keys or I/O."""
    if provider not in PROVIDERS:
        raise ValueError(
            f"Unsupported provider '{provider}'. Choose one of: {', '.join(PROVIDERS)}"
        )

    if provider == "gemini":
        resolved_model = model or (
            get_gemini_pro_model() if use_pro else get_gemini_flash_model()
        )
        endpoint = "google.genai.Client.models.generate_content"
        if logo_image is not None:
            size = getattr(logo_image, "size", None)
            image_desc = (
                f"<logo_image {size[0]}x{size[1]}>" if size else "<logo_image>"
            )
            serialized_contents = [prompt, image_desc]
        elif has_logo_image:
            serialized_contents = [prompt, "<logo_image>"]
        else:
            serialized_contents = prompt
        payload = {
            "model": resolved_model,
            "contents": serialized_contents,
            "config": {
                "response_modalities": list(response_modalities or ["IMAGE", "TEXT"]),
                "image_config": {"aspect_ratio": aspect_ratio},
            },
        }
    elif provider == "atlas":
        resolved_model = model or ATLAS_MODEL
        resolved_base = (base_url or ATLAS_API_BASE).rstrip("/")
        endpoint = f"{resolved_base}/model/generateImage"
        payload = {
            "model": resolved_model,
            "prompt": prompt,
            "aspect_ratio": aspect_ratio,
        }
    elif provider == "muapi":
        resolved_model = model or MUAPI_MODEL
        if resolved_model not in MUAPI_MODELS:
            raise RuntimeError(
                f"Unsupported MuAPI logo model: {resolved_model}. "
                f"Choose one of: {', '.join(MUAPI_MODELS)}"
            )
        resolved_base = (base_url or MUAPI_API_BASE).rstrip("/")
        endpoint = f"{resolved_base}/{resolved_model}"
        payload = {
            "prompt": prompt,
            "aspect_ratio": aspect_ratio,
        }
    elif provider == "uberllm":
        resolved_model = model or UBERLLM_MODEL
        resolved_base = (base_url or UBERLLM_API_BASE).rstrip("/")
        endpoint = f"{resolved_base}/images/generations"
        payload = {
            "model": resolved_model,
            "prompt": prompt,
            "n": 1,
            "aspect_ratio": aspect_ratio,
            "response_format": "b64_json",
        }
    else:  # openai
        resolved_model = model or OPENAI_MODEL
        resolved_base = (
            base_url
            if base_url
            else (os.environ.get("OPENAI_BASE_URL") or OPENAI_API_BASE)
        ).rstrip("/")
        endpoint = f"{resolved_base}/images/generations"
        payload = _build_openai_payload(prompt, aspect_ratio, resolved_model)

    info = {
        "dry_run": True,
        "provider": provider,
        "model": resolved_model,
        "endpoint": endpoint,
        "prompt": prompt,
        "payload": payload,
    }
    if output_path is not None:
        info["output_path"] = str(output_path)
    return info


def format_dry_run(info):
    """Format dry-run metadata for display."""
    lines = [
        f"[DRY RUN] Provider: {info['provider']}",
        f"Model: {info['model']}",
        f"Endpoint: {info['endpoint']}",
        f"Prompt: {info['prompt']}",
        "Payload:",
        json.dumps(info["payload"], indent=2),
    ]
    return "\n".join(lines)


def print_dry_run(info):
    """Print formatted dry-run metadata to stdout."""
    print(format_dry_run(info))


def generate_image(
    prompt,
    output_path=None,
    *,
    provider="gemini",
    aspect_ratio=DEFAULT_ASPECT_RATIO,
    api_key=None,
    model=None,
    use_pro=False,
    atlas_model=ATLAS_MODEL,
    muapi_model=MUAPI_MODEL,
    uberllm_model=UBERLLM_MODEL,
    openai_model=OPENAI_MODEL,
    base_url=None,
    logo_image=None,
    contents=None,
    client=None,
    response_modalities=None,
    safety_settings=None,
    dry_run=False,
    quiet=False,
    request_fn=None,
    download_fn=None,
    sleep_fn=None,
    path_for_image_type_fn=None,
):
    """Unified image generation dispatcher across all 5 providers with --dry-run support."""
    if provider not in PROVIDERS:
        raise ValueError(
            f"Unsupported provider '{provider}'. Choose one of: {', '.join(PROVIDERS)}"
        )

    if model is not None:
        selected_model = model
    elif provider == "atlas":
        selected_model = atlas_model
    elif provider == "muapi":
        selected_model = muapi_model
    elif provider == "uberllm":
        selected_model = uberllm_model
    elif provider == "openai":
        selected_model = openai_model
    else:
        selected_model = (
            get_gemini_pro_model() if use_pro else get_gemini_flash_model()
        )

    if dry_run:
        info = build_dry_run_info(
            provider,
            prompt,
            aspect_ratio=aspect_ratio,
            model=selected_model,
            use_pro=use_pro,
            output_path=output_path,
            base_url=base_url,
            response_modalities=response_modalities,
            logo_image=logo_image,
        )
        if not quiet:
            print_dry_run(info)
        return info

    if output_path is None:
        raise ValueError("output_path is required when dry_run is False")

    if provider == "atlas":
        return generate_with_atlas(
            prompt,
            output_path,
            aspect_ratio,
            api_key,
            selected_model,
            request_fn=request_fn,
            download_fn=download_fn,
            sleep_fn=sleep_fn,
            path_for_image_type_fn=path_for_image_type_fn,
            api_base=base_url or ATLAS_API_BASE,
        )
    if provider == "muapi":
        return generate_with_muapi(
            prompt,
            output_path,
            aspect_ratio,
            api_key,
            selected_model,
            request_fn=request_fn,
            download_fn=download_fn,
            sleep_fn=sleep_fn,
            path_for_image_type_fn=path_for_image_type_fn,
            api_base=base_url or MUAPI_API_BASE,
        )
    if provider == "uberllm":
        return generate_with_uberllm(
            prompt,
            output_path,
            aspect_ratio,
            api_key,
            selected_model,
            request_fn=request_fn,
            path_for_image_type_fn=path_for_image_type_fn,
            api_base=base_url or UBERLLM_API_BASE,
        )
    if provider == "openai":
        return generate_with_openai(
            prompt,
            output_path,
            aspect_ratio,
            api_key,
            selected_model,
            base_url=base_url,
            request_fn=request_fn,
            download_fn=download_fn,
            path_for_image_type_fn=path_for_image_type_fn,
        )

    effective_contents = (
        contents
        if contents is not None
        else ([prompt, logo_image] if logo_image is not None else prompt)
    )
    return generate_with_gemini(
        prompt,
        output_path,
        aspect_ratio,
        api_key=api_key,
        model=selected_model,
        use_pro=use_pro,
        contents=effective_contents,
        client=client,
        response_modalities=response_modalities,
        safety_settings=safety_settings,
        path_for_image_type_fn=path_for_image_type_fn,
    )
