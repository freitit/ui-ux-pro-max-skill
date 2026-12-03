"""Tests for shared image generation providers, SSRF protection, OpenAI, and --dry-run."""

import base64
import importlib.util
import io
import json
import os
import subprocess
import sys
import types as pytypes
from pathlib import Path
from unittest import mock
from urllib.request import Request

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import providers  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\npng-bytes"
JPEG = b"\xff\xd8\xff\xe0jpeg-bytes"
WEBP = b"RIFF1234WEBPbytes"


class _FakeConfig:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


def _image_response(mime_type, data):
    part = pytypes.SimpleNamespace(
        inline_data=pytypes.SimpleNamespace(mime_type=mime_type, data=data)
    )
    return pytypes.SimpleNamespace(
        candidates=[pytypes.SimpleNamespace(content=pytypes.SimpleNamespace(parts=[part]))]
    )


def _fake_genai_modules(client, *, include_safety_setting=True):
    types = pytypes.ModuleType("google.genai.types")
    types.GenerateContentConfig = _FakeConfig
    types.ImageConfig = _FakeConfig
    if include_safety_setting:
        types.SafetySetting = _FakeConfig
    genai = pytypes.ModuleType("google.genai")
    genai.Client = mock.MagicMock(return_value=client)
    genai.types = types
    google = pytypes.ModuleType("google")
    google.genai = genai
    return {"google": google, "google.genai": genai, "google.genai.types": types}


class TestLoadEnv:
    def test_reads_utf8_env_respects_priority_and_preserves_existing_empty_vars(
        self, tmp_path, monkeypatch
    ):
        design_env = tmp_path / "design" / ".env"
        skills_env = tmp_path / "home" / ".claude" / "skills" / ".env"
        claude_env = tmp_path / "home" / ".claude" / ".env"
        design_env.parent.mkdir(parents=True)
        skills_env.parent.mkdir(parents=True)

        # Non-cp1252 UTF-8 bytes in comments plus quoted values and priority overrides
        design_env.write_bytes(
            b"# \xe2\x80\x9d \xc4\x8d \xe5\x83\x8f\n"
            b"INVALID_LINE_NO_EQUALS\n"
            b'TEST_PRIORITY="from-design"\n'
            b"TEST_PRESERVE_EMPTY='from-design'\n"
        )
        skills_env.write_text(
            "TEST_PRIORITY=from-skills\nTEST_SKILLS_ONLY='skills-val'\n",
            encoding="utf-8",
        )
        claude_env.write_text(
            "TEST_PRIORITY=from-claude\nTEST_SKILLS_ONLY=from-claude\nTEST_CLAUDE_ONLY=claude-val\n",
            encoding="utf-8",
        )

        monkeypatch.setattr(providers.Path, "home", staticmethod(lambda: tmp_path / "home"))
        fake_providers_file = tmp_path / "design" / "scripts" / "providers.py"
        fake_providers_file.parent.mkdir(parents=True)
        monkeypatch.setattr(providers, "__file__", str(fake_providers_file))

        monkeypatch.delenv("TEST_PRIORITY", raising=False)
        monkeypatch.delenv("TEST_SKILLS_ONLY", raising=False)
        monkeypatch.delenv("TEST_CLAUDE_ONLY", raising=False)
        monkeypatch.setenv("TEST_PRESERVE_EMPTY", "")

        providers.load_env()

        assert os.environ["TEST_PRIORITY"] == "from-design"
        assert os.environ["TEST_SKILLS_ONLY"] == "skills-val"
        assert os.environ["TEST_CLAUDE_ONLY"] == "claude-val"
        assert os.environ["TEST_PRESERVE_EMPTY"] == ""


class TestSSRFProtection:
    @pytest.mark.parametrize(
        "url",
        [
            "http://cdn.example.com/logo.png",
            "file:///etc/passwd",
            "ftp://cdn.example.com/logo.png",
            "https:///logo.png",
            "https://user:pass@cdn.example.com/logo.png",
            "https://user@cdn.example.com/logo.png",
            "https://:@cdn.example.com/logo.png",
            "https://localhost/logo.png",
            "https://localhost./logo.png",
            "https://api.localhost/logo.png",
            "https://assets.local/logo.png",
            "https://metadata.internal/logo.png",
            "https://127.0.0.1/logo.png",
            "https://10.0.0.1/logo.png",
            "https://172.16.0.1/logo.png",
            "https://192.168.1.1/logo.png",
            "https://169.254.169.254/latest/meta-data",
            "https://0.0.0.0/logo.png",
            "https://224.0.0.1/logo.png",
            "https://[::1]/logo.png",
            "https://[::]/logo.png",
            "https://[fc00::1]/logo.png",
            "https://[fe80::1]/logo.png",
            "https://[fe80::1%eth0]/logo.png",
            "https://[ff02::1]/logo.png",
            "https://[::ffff:127.0.0.1]/logo.png",
            "https://[::ffff:169.254.169.254]/logo.png",
        ],
    )
    def test_rejects_unsafe_urls(self, url):
        with pytest.raises(ValueError):
            providers._validate_public_https_url(url)

    @pytest.mark.parametrize(
        "url",
        [
            "https://cdn.example.com/logo.png",
            "https://93.184.216.34/logo.png",
            "https://[2606:2800:220:1:248:1893:25c8:1946]/logo.png",
        ],
    )
    def test_allows_public_https_urls_without_dns(self, url):
        providers._validate_public_https_url(url)

    @pytest.mark.parametrize(
        "bad_target",
        [
            "http://cdn.example.com/logo.png",
            "https://127.0.0.1/secret",
            "https://169.254.169.254/latest/meta-data",
            "https://localhost/admin",
            "https://printer.local/image.png",
        ],
    )
    def test_safe_redirect_handler_blocks_unsafe_redirect(self, bad_target):
        handler = providers._SafeRedirectHandler()
        req = Request("https://api.example.com/start")
        with pytest.raises(ValueError):
            handler.redirect_request(req, io.BytesIO(), 302, "Found", {}, bad_target)

    def test_safe_redirect_handler_strips_auth_headers_on_cross_host_redirect(self):
        handler = providers._SafeRedirectHandler()
        req = Request(
            "https://api.example.com/start",
            headers={"Authorization": "Bearer secret", "X-Api-Key": "k", "Accept": "application/json"},
        )
        new_req = handler.redirect_request(
            req, io.BytesIO(), 302, "Found", {}, "https://cdn.other.com/file.png"
        )
        assert new_req is not None
        lowered = {k.lower(): v for k, v in new_req.header_items()}
        assert "authorization" not in lowered
        assert "x-api-key" not in lowered

    def test_safe_redirect_handler_keeps_headers_on_same_host_redirect(self):
        handler = providers._SafeRedirectHandler()
        req = Request(
            "https://api.example.com/v1/start",
            headers={"Authorization": "Bearer secret", "Accept": "application/json"},
        )
        new_req = handler.redirect_request(
            req, io.BytesIO(), 302, "Found", {}, "https://api.example.com/v2/start"
        )
        assert new_req is not None
        lowered = {k.lower(): v for k, v in new_req.header_items()}
        assert lowered["authorization"] == "Bearer secret"

    def test_download_image_rejects_non_image_and_empty_and_normalizes_extension(
        self, tmp_path
    ):
        class _Resp:
            def __init__(self, content_type, body):
                self.headers = mock.Mock()
                self.headers.get_content_type.return_value = content_type
                self._body = body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def read(self):
                return self._body

        # Non-image rejected
        opener_html = mock.Mock()
        opener_html.open.return_value = _Resp("text/html", b"<html>nope</html>")
        with pytest.raises(RuntimeError, match="not an image"):
            providers._download_image(
                "https://cdn.example.com/a.png",
                tmp_path / "nested" / "logo.png",
                "OpenAI",
                opener_factory=lambda *_: opener_html,
            )

        # Empty body rejected
        opener_empty = mock.Mock()
        opener_empty.open.return_value = _Resp("image/png", b"")
        with pytest.raises(RuntimeError, match="empty image"):
            providers._download_image(
                "https://cdn.example.com/a.png",
                tmp_path / "nested" / "logo.png",
                "OpenAI",
                opener_factory=lambda *_: opener_empty,
            )

        # JPEG content-type normalizes .png -> .jpg and creates parent dir
        opener_jpg = mock.Mock()
        opener_jpg.open.return_value = _Resp("image/jpeg", JPEG)
        saved = providers._download_image(
            "https://cdn.example.com/a.jpg",
            tmp_path / "nested" / "logo.png",
            "OpenAI",
            opener_factory=lambda *_: opener_jpg,
        )
        assert saved == str(tmp_path / "nested" / "logo.jpg")
        assert Path(saved).read_bytes() == JPEG
        req = opener_jpg.open.call_args.args[0]
        headers = {k.lower(): v for k, v in req.header_items()}
        assert "authorization" not in headers
        assert "x-api-key" not in headers


class TestImageTypes:
    @pytest.mark.parametrize(
        "data, expected",
        [
            (PNG, "image/png"),
            (JPEG, "image/jpeg"),
            (WEBP, "image/webp"),
            (b"<html>", None),
            (b"", None),
        ],
    )
    def test_image_type_from_bytes(self, data, expected):
        assert providers._image_type_from_bytes(data) == expected

    @pytest.mark.parametrize(
        "requested, mime, expected",
        [
            ("logo.png", "image/jpeg", "logo.jpg"),
            ("logo.png", "image/webp; charset=binary", "logo.webp"),
            ("logo.jpeg", "image/jpeg", "logo.jpeg"),
            ("logo.JPG", "image/jpeg", "logo.JPG"),
            ("logo.png", "image/png", "logo.png"),
            ("logo.png", "image/heic", "logo.png"),
        ],
    )
    def test_path_for_image_type(self, requested, mime, expected):
        assert providers._path_for_image_type(requested, mime) == expected


class TestProviders:
    def test_gemini_text_and_image_editing_and_optional_safety_settings(
        self, tmp_path, monkeypatch
    ):
        client = mock.Mock()
        client.models.generate_content.return_value = _image_response("image/jpeg", JPEG)
        monkeypatch.setenv("GOOGLE_API_KEY", "google-fallback-key")
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)

        with mock.patch.dict(
            sys.modules, _fake_genai_modules(client, include_safety_setting=False)
        ):
            saved = providers.generate_with_gemini(
                "a prompt",
                tmp_path / "out.png",
                "16:9",
                contents=["a prompt", "fake-pil-img"],
                response_modalities=["IMAGE"],
                safety_settings=providers.DEFAULT_GEMINI_SAFETY_SETTINGS,
            )

        assert saved == str(tmp_path / "out.jpg")
        assert Path(saved).read_bytes() == JPEG
        kwargs = client.models.generate_content.call_args.kwargs
        assert kwargs["contents"] == ["a prompt", "fake-pil-img"]
        assert kwargs["config"].response_modalities == ["IMAGE"]
        assert not hasattr(kwargs["config"], "safety_settings")

        # Explicit empty api_key="" must NOT fall back to os.environ
        with pytest.raises(RuntimeError, match="GEMINI_API_KEY not set"):
            providers.generate_with_gemini("p", tmp_path / "x.png", api_key="")

    def test_gemini_builds_safety_settings_when_supported(self, tmp_path, monkeypatch):
        client = mock.Mock()
        client.models.generate_content.return_value = _image_response("image/png", PNG)
        monkeypatch.setenv("GEMINI_API_KEY", "gem-key")

        with mock.patch.dict(
            sys.modules, _fake_genai_modules(client, include_safety_setting=True)
        ):
            saved = providers.generate_with_gemini(
                "a prompt",
                tmp_path / "out.png",
                safety_settings=providers.DEFAULT_GEMINI_SAFETY_SETTINGS,
            )

        assert saved == str(tmp_path / "out.png")
        cfg = client.models.generate_content.call_args.kwargs["config"]
        assert len(cfg.safety_settings) == 4

    def test_atlas_polls_and_downloads(self, tmp_path):
        requests = mock.Mock(
            side_effect=[
                {"code": 200, "data": {"id": "p1", "status": "processing"}},
                {
                    "code": 200,
                    "data": {
                        "id": "p1",
                        "status": "completed",
                        "outputs": ["https://cdn.example.com/a.png"],
                    },
                },
            ]
        )
        download = mock.Mock(return_value=str(tmp_path / "out.png"))
        sleeps = mock.Mock()

        saved = providers.generate_with_atlas(
            "logo",
            str(tmp_path / "out.png"),
            "1:1",
            "atlas-key",
            request_fn=requests,
            download_fn=download,
            sleep_fn=sleeps,
        )
        assert saved == str(tmp_path / "out.png")
        sleeps.assert_called_once_with(providers.ATLAS_POLL_INTERVAL)
        download.assert_called_once_with(
            "https://cdn.example.com/a.png", str(tmp_path / "out.png")
        )

    def test_muapi_validates_result_url_and_downloads(self, tmp_path):
        bad_requests = mock.Mock(
            return_value={
                "request_id": "r1",
                "output": {"urls": {"get": "https://127.0.0.1/results/r1"}},
            }
        )
        with pytest.raises(RuntimeError, match="valid HTTPS result URL"):
            providers.generate_with_muapi(
                "logo", str(tmp_path / "out.png"), "1:1", "mu-key", request_fn=bad_requests
            )

        good_requests = mock.Mock(
            side_effect=[
                {
                    "request_id": "r1",
                    "status": "created",
                    "output": {"urls": {"get": "https://api.muapi.ai/api/v1/results/r1"}},
                },
                {
                    "request_id": "r1",
                    "status": "completed",
                    "output": {"outputs": ["https://cdn.example.com/out.png"]},
                },
            ]
        )
        download = mock.Mock(return_value=str(tmp_path / "out.png"))
        saved = providers.generate_with_muapi(
            "logo",
            str(tmp_path / "out.png"),
            "1:1",
            "mu-key",
            request_fn=good_requests,
            download_fn=download,
            sleep_fn=mock.Mock(),
        )
        assert saved == str(tmp_path / "out.png")

    def test_uberllm_decodes_b64_and_normalizes_extension(self, tmp_path):
        requests = mock.Mock(
            return_value={"data": [{"b64_json": base64.b64encode(WEBP).decode("ascii")}]}
        )
        saved = providers.generate_with_uberllm(
            "logo",
            str(tmp_path / "out.png"),
            "1:1",
            "ub-key",
            request_fn=requests,
        )
        assert saved == str(tmp_path / "out.webp")
        assert Path(saved).read_bytes() == WEBP

    def test_openai_requires_key(self, tmp_path, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        with pytest.raises(RuntimeError, match="OPENAI_API_KEY not set"):
            providers.generate_with_openai("logo", str(tmp_path / "out.png"))

    def test_openai_b64_json_custom_base_url_and_model_payloads(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        monkeypatch.setenv("OPENAI_BASE_URL", "https://proxy.example.com/v1/")
        requests = mock.Mock(
            return_value={"data": [{"b64_json": base64.b64encode(JPEG).decode("ascii")}]}
        )

        saved = providers.generate_with_openai(
            "minimalist mark",
            str(tmp_path / "logo.png"),
            aspect_ratio="16:9",
            model="gpt-image-1",
            request_fn=requests,
        )

        assert saved == str(tmp_path / "logo.jpg")
        assert Path(saved).read_bytes() == JPEG
        requests.assert_called_once_with(
            "https://proxy.example.com/v1/images/generations",
            "sk-test",
            method="POST",
            payload={
                "model": "gpt-image-1",
                "prompt": "minimalist mark",
                "n": 1,
                "size": "1536x1024",
            },
        )

        # dall-e-3 uses 1792x1024 for 16:9 and requests b64_json
        requests.reset_mock()
        requests.return_value = {
            "data": [{"b64_json": base64.b64encode(PNG).decode("ascii")}]
        }
        saved_dalle = providers.generate_with_openai(
            "minimalist mark",
            str(tmp_path / "dalle.png"),
            aspect_ratio="16:9",
            model="dall-e-3",
            base_url="https://api.openai.com/v1",
            request_fn=requests,
        )
        assert saved_dalle == str(tmp_path / "dalle.png")
        assert requests.call_args.kwargs["payload"]["size"] == "1792x1024"
        assert requests.call_args.kwargs["payload"]["response_format"] == "b64_json"

    def test_openai_url_response_uses_ssrf_checked_download(self, tmp_path):
        requests = mock.Mock(
            return_value={"data": [{"url": "https://127.0.0.1/private.png"}]}
        )
        with pytest.raises(ValueError, match="non-public address"):
            providers.generate_with_openai(
                "logo",
                str(tmp_path / "logo.png"),
                api_key="sk-test",
                request_fn=requests,
            )

        requests_ok = mock.Mock(
            return_value={"data": [{"url": "https://cdn.example.com/logo.png"}]}
        )
        download = mock.Mock(return_value=str(tmp_path / "logo.png"))
        saved = providers.generate_with_openai(
            "logo",
            str(tmp_path / "logo.png"),
            api_key="sk-test",
            request_fn=requests_ok,
            download_fn=download,
        )
        assert saved == str(tmp_path / "logo.png")
        download.assert_called_once_with(
            "https://cdn.example.com/logo.png", str(tmp_path / "logo.png")
        )


class TestDryRunAndCliIntegration:
    @pytest.mark.parametrize("provider", providers.PROVIDERS)
    def test_providers_dry_run_makes_zero_network_or_sdk_calls(
        self, provider, tmp_path, monkeypatch, capsys
    ):
        for key in (
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "ATLASCLOUD_API_KEY",
            "MUAPI_API_KEY",
            "UBERLLM_API_KEY",
            "OPENAI_API_KEY",
        ):
            monkeypatch.delenv(key, raising=False)

        def _forbid(*args, **kwargs):
            raise AssertionError("network/SDK calls are forbidden during --dry-run")

        monkeypatch.setattr(providers, "build_opener", _forbid)
        out_dir = tmp_path / "never_created"

        with mock.patch.dict(sys.modules, {"google": None, "google.genai": None}):
            info = providers.generate_image(
                "Test dry run prompt",
                out_dir / "logo.png",
                provider=provider,
                dry_run=True,
            )

        captured = capsys.readouterr().out
        assert info["dry_run"] is True
        assert info["provider"] == provider
        assert "[DRY RUN]" in captured
        assert "Test dry run prompt" in captured
        assert not out_dir.exists()

    def test_logo_cli_dry_run_exits_0_with_no_keys_and_no_files(self, tmp_path):
        env = dict(os.environ)
        for key in (
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "ATLASCLOUD_API_KEY",
            "MUAPI_API_KEY",
            "UBERLLM_API_KEY",
            "OPENAI_API_KEY",
        ):
            env[key] = ""
        env.update({"HOME": str(tmp_path), "USERPROFILE": str(tmp_path)})
        out_file = tmp_path / "out" / "logo.png"

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "logo" / "generate.py"),
                "--brand",
                "Acme",
                "--provider",
                "openai",
                "--openai-model",
                "gpt-image-1",
                "--output",
                str(out_file),
                "--dry-run",
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            env=env,
            cwd=tmp_path,
            encoding="utf-8",
            errors="replace",
        )
        assert result.returncode == 0, result.stderr
        assert "[DRY RUN] Provider: openai" in result.stdout
        assert "gpt-image-1" in result.stdout
        assert not out_file.parent.exists()

    def test_logo_batch_dry_run_creates_no_dirs(self, tmp_path):
        env = dict(os.environ)
        for key in (
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "ATLASCLOUD_API_KEY",
            "MUAPI_API_KEY",
            "UBERLLM_API_KEY",
            "OPENAI_API_KEY",
        ):
            env[key] = ""
        env.update({"HOME": str(tmp_path), "USERPROFILE": str(tmp_path)})
        batch_dir = tmp_path / "batch_never_created"

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "logo" / "generate.py"),
                "--brand",
                "Acme",
                "--batch",
                "2",
                "--provider",
                "openai",
                "--output-dir",
                str(batch_dir),
                "--dry-run",
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            env=env,
            cwd=tmp_path,
            encoding="utf-8",
            errors="replace",
        )
        assert result.returncode == 0, result.stderr
        assert "BATCH COMPLETE: 2/2 logos generated" in result.stdout
        assert not batch_dir.exists()

    def test_logo_and_cip_non_gemini_openai_execution_mocked(self, tmp_path, monkeypatch):
        spec_logo = importlib.util.spec_from_file_location(
            "logo_gen_test_mod", SCRIPTS_DIR / "logo" / "generate.py"
        )
        logo_mod = importlib.util.module_from_spec(spec_logo)
        spec_logo.loader.exec_module(logo_mod)

        monkeypatch.setattr(logo_mod, "OPENAI_API_KEY", "sk-logo")
        monkeypatch.setattr(
            logo_mod,
            "_json_request",
            mock.Mock(return_value={"data": [{"b64_json": base64.b64encode(JPEG).decode("ascii")}]}),
        )
        saved_logo = logo_mod.generate_logo(
            "clean mark",
            output_path=str(tmp_path / "logo.png"),
            provider="openai",
            openai_model="gpt-image-1",
        )
        assert saved_logo == str(tmp_path / "logo.jpg")
        assert Path(saved_logo).read_bytes() == JPEG

        # Verify cip/generate.py loads its own cip/core.py cleanly and runs non-Gemini openai
        monkeypatch.setattr(sys, "path", list(sys.path))
        sys.modules.pop("core", None)
        spec_cip = importlib.util.spec_from_file_location(
            "cip_gen_test_mod", SCRIPTS_DIR / "cip" / "generate.py"
        )
        cip_mod = importlib.util.module_from_spec(spec_cip)
        spec_cip.loader.exec_module(cip_mod)
        assert Path(sys.modules["core"].__file__).parent.name == "cip"

        monkeypatch.setenv("OPENAI_API_KEY", "sk-cip")
        with mock.patch.object(
            providers,
            "_json_request",
            return_value={"data": [{"b64_json": base64.b64encode(PNG).decode("ascii")}]},
        ):
            prompt_data = cip_mod.build_cip_prompt("business card", "Acme")
            saved_cip = cip_mod.generate_with_nano_banana(
                prompt_data,
                output_dir=tmp_path / "cip_gen",
                provider="openai",
                openai_model="gpt-image-1",
            )
        assert saved_cip is not None
        assert Path(saved_cip).read_bytes() == PNG

    def test_cip_cli_dry_run_json_and_non_gemini_logo_fallback(self, tmp_path):
        env = dict(os.environ)
        for key in (
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "ATLASCLOUD_API_KEY",
            "MUAPI_API_KEY",
            "UBERLLM_API_KEY",
            "OPENAI_API_KEY",
        ):
            env[key] = ""
        env.update({"HOME": str(tmp_path), "USERPROFILE": str(tmp_path)})
        out_dir = tmp_path / "cip_out"

        # Single deliverable --dry-run --json
        res_single = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "cip" / "generate.py"),
                "--brand",
                "Acme",
                "--deliverable",
                "business card",
                "--provider",
                "openai",
                "--openai-model",
                "gpt-image-1",
                "--output",
                str(out_dir),
                "--dry-run",
                "--json",
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            env=env,
            cwd=tmp_path,
            encoding="utf-8",
            errors="replace",
        )
        assert res_single.returncode == 0, res_single.stderr
        parsed = json.loads(res_single.stdout)
        assert parsed["filepath"] is None
        assert parsed["dry_run"]["provider"] == "openai"
        assert parsed["dry_run"]["model"] == "gpt-image-1"
        assert not out_dir.exists()

        # Multiple deliverables --dry-run --json
        res_set = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "cip" / "generate.py"),
                "--brand",
                "Acme",
                "--deliverables",
                "business card,letterhead",
                "--provider",
                "openai",
                "--output",
                str(out_dir),
                "--dry-run",
                "--json",
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            env=env,
            cwd=tmp_path,
            encoding="utf-8",
            errors="replace",
        )
        assert res_set.returncode == 0, res_set.stderr
        parsed_set = json.loads(res_set.stdout)
        assert len(parsed_set) == 2
        assert all(item["filepath"] is None for item in parsed_set)
        assert not out_dir.exists()

        # --model pro with non-gemini provider fails argument parsing
        res_pro = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "cip" / "generate.py"),
                "--brand",
                "Acme",
                "--provider",
                "atlas",
                "--model",
                "pro",
                "--dry-run",
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            env=env,
            cwd=tmp_path,
            encoding="utf-8",
            errors="replace",
        )
        assert res_pro.returncode == 2

        # --logo with non-gemini provider warns and falls back to text-to-image
        fake_logo = tmp_path / "logo.png"
        fake_logo.write_bytes(PNG)
        res_logo = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "cip" / "generate.py"),
                "--brand",
                "Acme",
                "--logo",
                str(fake_logo),
                "--provider",
                "openai",
                "--dry-run",
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            env=env,
            cwd=tmp_path,
            encoding="utf-8",
            errors="replace",
        )
        assert res_logo.returncode == 0, res_logo.stderr
        assert "only supported with --provider gemini" in res_logo.stdout
        assert "[DRY RUN] Provider: openai" in res_logo.stdout
