import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SCRIPTS_DIR = Path(__file__).resolve().parent.parent
GENERATE_SLIDE_PATH = SCRIPTS_DIR / "generate-slide.py"
VALIDATOR_PATH = SCRIPTS_DIR / "html-token-validator.py"
STARTER_TOKENS_PATH = SCRIPTS_DIR.parent / "templates" / "design-tokens-starter.json"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GenerateSlideTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gen = _load_module("generate_slide_under_test", GENERATE_SLIDE_PATH)
        cls.validator = _load_module("html_token_validator_under_test", VALIDATOR_PATH)

    def _run_cli(self, script_path: Path, args, cwd: Path, env_overrides=None):
        env = dict(os.environ)
        env.pop("DESIGN_SYSTEM_PROJECT_ROOT", None)
        if env_overrides:
            for key, val in env_overrides.items():
                if val is None:
                    env.pop(key, None)
                else:
                    env[key] = val
        return subprocess.run(
            [sys.executable, str(script_path), *args],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )

    def _write_tokens(self, project_dir: Path, payload: dict):
        assets_dir = project_dir / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        (assets_dir / "design-tokens.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _extract_css_href(self, html: str) -> str:
        match = re.search(r'<link\s+rel="stylesheet"\s+href="([^"]+)"', html)
        self.assertIsNotNone(match, "Expected stylesheet link in generated HTML")
        return match.group(1)

    def test_project_root_cli_flag_beats_env_and_cwd_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cli_proj = root / "cli_proj"
            env_proj = root / "env_proj"
            cwd_proj = root / "cwd_proj"
            self._write_tokens(cli_proj, {"font": {"heading": {"$value": "Sora"}, "body": {"$value": "Manrope"}}})
            self._write_tokens(env_proj, {"font": {"heading": {"$value": "Rubik"}, "body": {"$value": "Work Sans"}}})
            self._write_tokens(cwd_proj, {"font": {"heading": {"$value": "Lato"}, "body": {"$value": "Nunito"}}})

            result = self._run_cli(
                GENERATE_SLIDE_PATH,
                ["--demo", "--project-root", str(cli_proj)],
                cwd=cwd_proj,
                env_overrides={"DESIGN_SYSTEM_PROJECT_ROOT": str(env_proj)},
            )
            self.assertEqual(result.returncode, 0, result.stderr)

            outputs = list((cli_proj / "assets" / "designs" / "slides").glob("demo-pitch-*.html"))
            self.assertEqual(len(outputs), 1, f"Expected 1 demo output in {cli_proj}, got {outputs}")
            self.assertFalse((env_proj / "assets" / "designs" / "slides").exists())
            self.assertFalse((cwd_proj / "assets" / "designs" / "slides").exists())

            html = outputs[0].read_text(encoding="utf-8")
            self.assertIn("family=Sora:", html)
            self.assertNotIn("family=Rubik:", html)
            self.assertNotIn("family=Lato:", html)

    def test_env_var_beats_cwd_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_proj = root / "env_proj"
            cwd_proj = root / "cwd_proj"
            self._write_tokens(env_proj, {"font": {"heading": {"$value": "Rubik"}, "body": {"$value": "Work Sans"}}})
            self._write_tokens(cwd_proj, {"font": {"heading": {"$value": "Lato"}, "body": {"$value": "Nunito"}}})

            result = self._run_cli(
                GENERATE_SLIDE_PATH,
                ["--demo"],
                cwd=cwd_proj,
                env_overrides={"DESIGN_SYSTEM_PROJECT_ROOT": str(env_proj)},
            )
            self.assertEqual(result.returncode, 0, result.stderr)

            outputs = list((env_proj / "assets" / "designs" / "slides").glob("demo-pitch-*.html"))
            self.assertEqual(len(outputs), 1)
            self.assertFalse((cwd_proj / "assets" / "designs" / "slides").exists())
            html = outputs[0].read_text(encoding="utf-8")
            self.assertIn("family=Rubik:", html)

    def test_marker_walk_finds_ancestor_root_from_nested_subdir(self):
        markers = [
            ("assets", "design-tokens.json", "{}"),
            ("assets", "design-tokens.css", ":root {}"),
            (None, "package.json", "{}"),
            (".git", None, None),
        ]
        for subdir_name, file_name, content in markers:
            with self.subTest(marker=(subdir_name, file_name)):
                with tempfile.TemporaryDirectory() as tmp:
                    proj = Path(tmp) / "proj"
                    nested = proj / "src" / "pages" / "nested"
                    nested.mkdir(parents=True, exist_ok=True)
                    if subdir_name == ".git":
                        (proj / ".git").mkdir(parents=True, exist_ok=True)
                    elif subdir_name:
                        (proj / subdir_name).mkdir(parents=True, exist_ok=True)
                        (proj / subdir_name / file_name).write_text(content, encoding="utf-8")
                    else:
                        (proj / file_name).write_text(content, encoding="utf-8")

                    orig_cwd = Path.cwd()
                    try:
                        os.chdir(nested)
                        with mock.patch.dict(os.environ, {}, clear=False):
                            os.environ.pop("DESIGN_SYSTEM_PROJECT_ROOT", None)
                            resolved = self.gen._find_project_root()
                    finally:
                        os.chdir(orig_cwd)
                    self.assertEqual(resolved, proj.resolve())

    def test_no_markers_falls_back_to_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            bare_dir = Path(tmp) / "bare"
            bare_dir.mkdir(parents=True, exist_ok=True)
            orig_cwd = Path.cwd()
            try:
                os.chdir(bare_dir)
                with mock.patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("DESIGN_SYSTEM_PROJECT_ROOT", None)
                    with mock.patch.object(Path, "exists", return_value=False):
                        resolved = self.gen._find_project_root()
            finally:
                os.chdir(orig_cwd)
            self.assertEqual(resolved, bare_dir.resolve())

    def test_copied_script_outside_repo_demo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ext_script = root / "ext_install" / "scripts" / "generate-slide.py"
            ext_script.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(GENERATE_SLIDE_PATH, ext_script)

            proj = root / "user_project"
            self._write_tokens(proj, {"typography": {"font": {"heading": {"$value": "Outfit"}, "body": {"$value": "Inter"}}}})
            neutral = root / "neutral"
            neutral.mkdir(parents=True, exist_ok=True)

            # 1. Marker walk from project directory
            res_cwd = self._run_cli(ext_script, ["--demo"], cwd=proj)
            self.assertEqual(res_cwd.returncode, 0, res_cwd.stderr)
            self.assertEqual(len(list((proj / "assets" / "designs" / "slides").glob("demo-pitch-*.html"))), 1)

            # 2. --project-root from neutral cwd
            custom_out = root / "out_cli" / "deck.html"
            res_flag = self._run_cli(
                ext_script,
                ["--demo", "--project-root", str(proj), "--output", str(custom_out)],
                cwd=neutral,
            )
            self.assertEqual(res_flag.returncode, 0, res_flag.stderr)
            self.assertTrue(custom_out.exists())
            self.assertIn("family=Outfit:", custom_out.read_text(encoding="utf-8"))

            # 3. DESIGN_SYSTEM_PROJECT_ROOT from neutral cwd
            custom_env_out = root / "out_env" / "deck.html"
            res_env = self._run_cli(
                ext_script,
                ["--demo", "--output", str(custom_env_out)],
                cwd=neutral,
                env_overrides={"DESIGN_SYSTEM_PROJECT_ROOT": str(proj)},
            )
            self.assertEqual(res_env.returncode, 0, res_env.stderr)
            self.assertTrue(custom_env_out.exists())
            self.assertIn("family=Outfit:", custom_env_out.read_text(encoding="utf-8"))

    def test_copied_script_outside_repo_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ext_script = root / "ext_install" / "generate-slide.py"
            ext_script.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(GENERATE_SLIDE_PATH, ext_script)

            proj = root / "proj"
            self._write_tokens(proj, {"font": {"heading": {"$value": "Fraunces"}, "body": {"$value": "Plus Jakarta Sans"}}})

            deck_json = root / "deck.json"
            deck_json.write_text(
                json.dumps({"title": "External Deck", "slides": [{"type": "title", "title": "Hello"}]}),
                encoding="utf-8",
            )
            out_html = proj / "dist" / "custom.html"

            res = self._run_cli(
                ext_script,
                ["--json", str(deck_json), "--output", str(out_html), "--project-root", str(proj)],
                cwd=root,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            html = out_html.read_text(encoding="utf-8")
            self.assertIn("External Deck", html)
            self.assertIn("family=Fraunces:", html)
            self.assertEqual(self._extract_css_href(html), "../assets/design-tokens.css")

    def test_tokens_rel_path_for_default_and_custom_output_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            self._write_tokens(proj, {})
            deck_json = Path(tmp) / "deck.json"
            deck_json.write_text(
                json.dumps({"title": "Rel Paths", "slides": [{"type": "title", "title": "Hi"}]}),
                encoding="utf-8",
            )

            # Default --demo path -> proj/assets/designs/slides/*.html
            res_demo = self._run_cli(
                GENERATE_SLIDE_PATH,
                ["--demo", "--project-root", str(proj)],
                cwd=proj,
            )
            self.assertEqual(res_demo.returncode, 0, res_demo.stderr)
            demo_file = next((proj / "assets" / "designs" / "slides").glob("demo-pitch-*.html"))
            self.assertEqual(self._extract_css_href(demo_file.read_text(encoding="utf-8")), "../../design-tokens.css")

            cases = [
                (proj / "index.html", "assets/design-tokens.css"),
                (proj / "dist" / "decks" / "q1.html", "../../assets/design-tokens.css"),
                (proj / "assets" / "preview.html", "design-tokens.css"),
            ]
            for out_path, expected_href in cases:
                with self.subTest(out_path=out_path):
                    res = self._run_cli(
                        GENERATE_SLIDE_PATH,
                        ["--json", str(deck_json), "--output", str(out_path), "--project-root", str(proj)],
                        cwd=proj,
                    )
                    self.assertEqual(res.returncode, 0, res.stderr)
                    href = self._extract_css_href(out_path.read_text(encoding="utf-8"))
                    self.assertNotIn("\\", href)
                    self.assertEqual(href, expected_href)

    def test_tokens_rel_path_cross_drive_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            self._write_tokens(proj, {})
            out_path = Path(tmp) / "other_drive" / "deck.html"
            with mock.patch("os.path.relpath", side_effect=ValueError("path is on mount 'C:', start on mount 'D:'")):
                html = self.gen.generate_deck(
                    [{"type": "title", "title": "Cross Drive"}],
                    title="Cross Drive",
                    output_path=out_path,
                    project_root=proj,
                )
            href = self._extract_css_href(html)
            self.assertTrue(href.startswith("file://"))
            self.assertIn("design-tokens.css", href)
            val = self.validator.validate_html(html, out_path)
            self.assertTrue(val.passed, val.errors)
            self.assertEqual(val.errors, [])

    def test_font_schemas_supported(self):
        schemas = [
            (
                "semantic.typography.font",
                {"semantic": {"typography": {"font": {"heading": {"$value": "Outfit"}, "body": {"$value": "Plus Jakarta Sans"}, "mono": {"$value": "Fira Code"}}}}},
                ["family=Outfit:wght@500;600;700", "family=Plus+Jakarta+Sans:wght@400;500;600", "family=Fira+Code:wght@400"],
            ),
            (
                "typography.font",
                {"typography": {"font": {"heading": {"$value": "Outfit"}, "body": {"$value": "Plus Jakarta Sans"}, "mono": {"$value": "Fira Code"}}}},
                ["family=Outfit:wght@500;600;700", "family=Plus+Jakarta+Sans:wght@400;500;600", "family=Fira+Code:wght@400"],
            ),
            (
                "primitive.fontFamily",
                {"primitive": {"fontFamily": {"heading": {"$value": "Syne"}, "body": {"$value": "DM Sans"}, "mono": {"$value": "IBM Plex Mono"}}}},
                ["family=Syne:wght@500;600;700", "family=DM+Sans:wght@400;500;600", "family=IBM+Plex+Mono:wght@400"],
            ),
            (
                "primitive.font",
                {"primitive": {"font": {"heading": {"$value": "Bricolage Grotesque"}, "body": {"$value": "Manrope"}}}},
                ["family=Bricolage+Grotesque:wght@500;600;700", "family=Manrope:wght@400;500;600"],
            ),
            (
                "font_with_css_stack",
                {"font": {"heading": {"$value": '"Playfair Display", serif'}, "body": {"$value": '"Source Sans 3", sans-serif'}}},
                ["family=Playfair+Display:wght@500;600;700", "family=Source+Sans+3:wght@400;500;600"],
            ),
            (
                "dtcg_reference_alias",
                {
                    "primitive": {"fontFamily": {"display": {"$value": "Fraunces"}, "sans": {"$value": "Work Sans"}}},
                    "semantic": {"font": {"heading": {"$value": "{primitive.fontFamily.display}"}, "body": {"$value": "{primitive.fontFamily.sans}"}}},
                },
                ["family=Fraunces:wght@500;600;700", "family=Work+Sans:wght@400;500;600"],
            ),
            (
                "chained_dtcg_reference",
                {
                    "primitive": {"fontFamily": {"heading": {"$value": "Cormorant Garamond"}}},
                    "font": {"heading": {"$value": "{primitive.fontFamily.heading}"}, "body": {"$value": "Inter"}},
                    "semantic": {"font": {"heading": {"$value": "{font.heading}"}}},
                },
                ["family=Cormorant+Garamond:wght@500;600;700", "family=Inter:wght@400;500;600"],
            ),
        ]
        for label, tokens_payload, expected_params in schemas:
            with self.subTest(schema=label):
                with tempfile.TemporaryDirectory() as tmp:
                    proj = Path(tmp) / "proj"
                    self._write_tokens(proj, tokens_payload)
                    html = self.gen.generate_deck(
                        [{"type": "title", "title": "Fonts"}],
                        title="Fonts",
                        project_root=proj,
                    )
                    for param in expected_params:
                        self.assertIn(param, html)
                    self.assertNotIn("family=sans-serif", html)
                    self.assertNotIn("family=serif", html)
                    self.assertNotIn("family=monospace", html)
                    self.assertNotIn("Space+Grotesk", html)

    def test_font_list_deduplication_and_generic_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            self._write_tokens(
                proj,
                {
                    "typography": {
                        "font": {
                            "heading": {"$value": ["Sora", "sans-serif"]},
                            "body": {"$value": "Sora, sans-serif"},
                        }
                    }
                },
            )
            html = self.gen.generate_deck([{"type": "title", "title": "Dedup"}], project_root=proj)
            self.assertEqual(html.count("family=Sora:"), 1)
            self.assertIn("family=Sora:wght@400;500;600;700", html)

            # Generic CSS families only -> Google Fonts link omitted
            self._write_tokens(
                proj,
                {
                    "typography": {
                        "font": {
                            "heading": {"$value": "system-ui, -apple-system, sans-serif"},
                            "body": {"$value": "ui-sans-serif, sans-serif"},
                        }
                    }
                },
            )
            html_generic = self.gen.generate_deck([{"type": "title", "title": "Generic"}], project_root=proj)
            self.assertNotIn("fonts.googleapis.com", html_generic)
            self.assertIn("system-ui, -apple-system, sans-serif", html_generic)
            self.assertIn("ui-sans-serif, sans-serif", html_generic)

    def test_circular_font_ref_cycle_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            self._write_tokens(
                proj,
                {
                    "semantic": {"font": {"heading": {"$value": "{font.heading}"}}},
                    "font": {"heading": {"$value": "{semantic.font.heading}"}},
                },
            )
            html = self.gen.generate_deck([{"type": "title", "title": "Cycle"}], project_root=proj)
            self.assertIn("Space+Grotesk", html)
            self.assertIn("Inter", html)

    def test_starter_template_without_fonts_uses_default_fonts(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            (proj / "assets").mkdir(parents=True, exist_ok=True)
            shutil.copy2(STARTER_TOKENS_PATH, proj / "assets" / "design-tokens.json")

            res = self._run_cli(GENERATE_SLIDE_PATH, ["--demo", "--project-root", str(proj)], cwd=proj)
            self.assertEqual(res.returncode, 0, res.stderr)
            out_file = next((proj / "assets" / "designs" / "slides").glob("demo-pitch-*.html"))
            html = out_file.read_text(encoding="utf-8")
            self.assertIn("Space+Grotesk:wght@500;600;700", html)
            self.assertIn("Inter:wght@400;500;600", html)
            self.assertIn("JetBrains+Mono:wght@400", html)

    def test_missing_or_malformed_tokens_json_falls_back_safely(self):
        bad_contents = [
            None,  # missing file
            "{not valid json",
            "[]",
            json.dumps({"typography": None}),
            json.dumps({"font": {"heading": {"$value": 123}, "body": ""}}),
            json.dumps({"semantic": {"font": {"heading": {"$value": "{does.not.exist}"}}}}),
            json.dumps({"font": {"heading": {"$value": "Inter; }</style><script>alert(1)</script>"}}}),
        ]
        for idx, payload in enumerate(bad_contents):
            with self.subTest(case=idx):
                with tempfile.TemporaryDirectory() as tmp:
                    proj = Path(tmp) / "proj"
                    (proj / "assets").mkdir(parents=True, exist_ok=True)
                    if payload is not None:
                        (proj / "assets" / "design-tokens.json").write_text(payload, encoding="utf-8")

                    html = self.gen.generate_deck([{"type": "title", "title": "Fallback"}], project_root=proj)
                    self.assertIn("Space+Grotesk:wght@500;600;700", html)
                    self.assertIn("Inter:wght@400;500;600", html)
                    self.assertIn("JetBrains+Mono:wght@400", html)
                    self.assertNotIn("<script>alert(1)</script>", html)

    def test_generated_slides_pass_html_token_validator(self):
        with tempfile.TemporaryDirectory() as tmp:
            deck_json = Path(tmp) / "deck.json"
            deck_json.write_text(
                json.dumps(
                    {
                        "title": "Validated Deck",
                        "slides": [
                            {"type": "title", "title": "Hero"},
                            {"type": "problem", "headline": "Problem"},
                            {"type": "metrics", "headline": "Metrics"},
                            {"type": "chart", "headline": "Chart"},
                            {"type": "testimonial", "quote": "Great"},
                            {"type": "cta", "headline": "CTA"},
                        ],
                    }
                ),
                encoding="utf-8",
            )

            # 1. Custom token fonts (--json + --demo)
            proj_custom = Path(tmp) / "custom"
            self._write_tokens(
                proj_custom,
                {"font": {"heading": {"$value": '"Plus Jakarta Sans", sans-serif'}, "body": {"$value": "Inter, sans-serif"}}},
            )
            out_custom_json = proj_custom / "assets" / "designs" / "slides" / "deck.html"
            res_json = self._run_cli(
                GENERATE_SLIDE_PATH,
                ["--json", str(deck_json), "--output", str(out_custom_json), "--project-root", str(proj_custom)],
                cwd=proj_custom,
            )
            self.assertEqual(res_json.returncode, 0, res_json.stderr)
            val_custom = self.validator.validate_html(out_custom_json.read_text(encoding="utf-8"), out_custom_json)
            self.assertTrue(val_custom.passed, val_custom.errors)
            self.assertEqual(val_custom.errors, [])

            res_demo = self._run_cli(GENERATE_SLIDE_PATH, ["--demo", "--project-root", str(proj_custom)], cwd=proj_custom)
            self.assertEqual(res_demo.returncode, 0, res_demo.stderr)
            out_demo = next((proj_custom / "assets" / "designs" / "slides").glob("demo-pitch-*.html"))
            val_demo = self.validator.validate_html(out_demo.read_text(encoding="utf-8"), out_demo)
            self.assertFalse(any("font" in e.lower() or "design-tokens.css" in e for e in val_demo.errors), val_demo.errors)

            # 2. Starter template fallback (--json)
            proj_starter = Path(tmp) / "starter"
            (proj_starter / "assets").mkdir(parents=True, exist_ok=True)
            shutil.copy2(STARTER_TOKENS_PATH, proj_starter / "assets" / "design-tokens.json")
            out_starter = proj_starter / "assets" / "designs" / "slides" / "starter.html"
            res2 = self._run_cli(
                GENERATE_SLIDE_PATH,
                ["--json", str(deck_json), "--output", str(out_starter), "--project-root", str(proj_starter)],
                cwd=proj_starter,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            val_starter = self.validator.validate_html(out_starter.read_text(encoding="utf-8"), out_starter)
            self.assertTrue(val_starter.passed, val_starter.errors)
            self.assertEqual(val_starter.errors, [])

    def test_utf8_tokens_json_and_slide_json_under_non_utf8_locale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "proj"
            self._write_tokens(
                proj,
                {
                    "$description": "Café — 日本語 tokens ā",
                    "font": {"heading": {"$value": "Outfit"}, "body": {"$value": "Inter"}},
                },
            )
            deck_json = root / "deck.json"
            deck_json.write_text(
                json.dumps(
                    {
                        "title": "Café — ā 你好",
                        "slides": [{"type": "title", "title": "Café — ā 你好"}],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            out_html = proj / "out.html"

            res = self._run_cli(
                GENERATE_SLIDE_PATH,
                ["--json", str(deck_json), "--output", str(out_html), "--project-root", str(proj)],
                cwd=root,
                env_overrides={
                    "PYTHONIOENCODING": None,
                    "PYTHONUTF8": "0",
                    "LC_ALL": "C",
                    "PYTHONCOERCECLOCALE": "0",
                },
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertNotIn("Traceback", res.stderr)
            html = out_html.read_text(encoding="utf-8")
            self.assertIn("Café — ā 你好", html)
            self.assertNotIn("Ã", html)
            self.assertIn("family=Outfit:", html)

    def test_hostile_font_payloads_rejected_and_fall_back_safely(self):
        hostile_payloads = [
            "Foo' ) /*",
            "Foo')))) url(https://evil.example/leak",
            "Foo\\",
            "Foo'bar",
        ]
        for payload in hostile_payloads:
            with self.subTest(payload=payload):
                with tempfile.TemporaryDirectory() as tmp:
                    proj = Path(tmp) / "proj"
                    self._write_tokens(
                        proj,
                        {"font": {"heading": {"$value": payload}, "body": {"$value": "Inter"}}},
                    )
                    out_path = proj / "assets" / "designs" / "slides" / "deck.html"
                    html = self.gen.generate_deck(
                        [{"type": "title", "title": "Safe Fonts"}],
                        title="Safe Fonts",
                        output_path=out_path,
                        project_root=proj,
                    )
                    style_match = re.search(r"<style>(.*?)</style>", html, re.DOTALL)
                    self.assertIsNotNone(style_match, "Expected <style> block in generated HTML")
                    style_block = style_match.group(1)

                    self.assertIn("'Space Grotesk', sans-serif", style_block)
                    self.assertIn("family=Space+Grotesk:", html)
                    self.assertIn("family=Inter:", html)
                    self.assertNotRegex(style_block, r"\bFoo\b")
                    self.assertNotRegex(html, r"\bFoo\b")
                    self.assertNotIn("evil.example", style_block)
                    self.assertNotIn("evil.example", html)
                    self.assertNotIn("'Foo\\", style_block)

                    val = self.validator.validate_html(html, out_path)
                    self.assertTrue(val.passed, val.errors)
                    self.assertEqual(val.errors, [])

    def test_partial_role_font_configs_include_fallback_webfont_links(self):
        cases = [
            (
                "body_only",
                {"font": {"body": {"$value": "Lato"}}},
                ["family=Space+Grotesk:", "family=Lato:"],
                [],
                "'Space Grotesk', sans-serif",
                "'Lato', sans-serif",
            ),
            (
                "heading_only",
                {"font": {"heading": {"$value": "Bitter"}}},
                ["family=Bitter:", "family=Inter:"],
                [],
                "'Bitter', sans-serif",
                "'Inter', sans-serif",
            ),
            (
                "circular_heading_with_valid_body",
                {
                    "a": {"$value": "{b}"},
                    "b": {"$value": "{a}"},
                    "font": {"heading": {"$value": "{a}"}, "body": {"$value": "Inter"}},
                },
                ["family=Space+Grotesk:", "family=Inter:"],
                [],
                "'Space Grotesk', sans-serif",
                "'Inter', sans-serif",
            ),
            (
                "generic_heading_with_valid_body",
                {"font": {"heading": {"$value": "system-ui, sans-serif"}, "body": {"$value": "Inter"}}},
                ["family=Inter:"],
                ["Space+Grotesk"],
                "system-ui, sans-serif",
                "'Inter', sans-serif",
            ),
        ]
        for label, tokens_payload, expected_in_link, forbidden_in_html, heading_stack, body_stack in cases:
            with self.subTest(case=label):
                with tempfile.TemporaryDirectory() as tmp:
                    proj = Path(tmp) / "proj"
                    self._write_tokens(proj, tokens_payload)
                    html = self.gen.generate_deck(
                        [{"type": "title", "title": "Partial Roles"}],
                        title="Partial Roles",
                        project_root=proj,
                    )
                    link_match = re.search(r'<link\s+href="(https://fonts\.googleapis\.com/[^"]+)"', html)
                    self.assertIsNotNone(link_match, "Expected Google Fonts <link>")
                    font_href = link_match.group(1)
                    for token in expected_in_link:
                        self.assertIn(token, font_href)
                    for token in forbidden_in_html:
                        self.assertNotIn(token, html)

                    style_match = re.search(r"<style>(.*?)</style>", html, re.DOTALL)
                    self.assertIsNotNone(style_match)
                    style_block = style_match.group(1)
                    self.assertIn(heading_stack, style_block)
                    self.assertIn(body_stack, style_block)

    def test_whitespace_only_project_root_falls_back_to_env_and_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_proj = root / "env_proj"
            cwd_proj = root / "cwd_proj"
            self._write_tokens(env_proj, {"font": {"heading": {"$value": "Rubik"}, "body": {"$value": "Work Sans"}}})
            self._write_tokens(cwd_proj, {"font": {"heading": {"$value": "Lato"}, "body": {"$value": "Nunito"}}})

            # 1. In-process _find_project_root with whitespace-only override falls back to env, then cwd
            orig_cwd = Path.cwd()
            try:
                os.chdir(cwd_proj)
                with mock.patch.dict(os.environ, {"DESIGN_SYSTEM_PROJECT_ROOT": str(env_proj)}, clear=False):
                    self.assertEqual(self.gen._find_project_root("   "), env_proj.resolve())
                with mock.patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("DESIGN_SYSTEM_PROJECT_ROOT", None)
                    self.assertEqual(self.gen._find_project_root("   "), cwd_proj.resolve())
            finally:
                os.chdir(orig_cwd)

            # 2. CLI --project-root "   " falls back to DESIGN_SYSTEM_PROJECT_ROOT
            res_env = self._run_cli(
                GENERATE_SLIDE_PATH,
                ["--demo", "--project-root", "   "],
                cwd=cwd_proj,
                env_overrides={"DESIGN_SYSTEM_PROJECT_ROOT": str(env_proj)},
            )
            self.assertEqual(res_env.returncode, 0, res_env.stderr)
            self.assertEqual(len(list((env_proj / "assets" / "designs" / "slides").glob("demo-pitch-*.html"))), 1)
            self.assertFalse((cwd_proj / "assets" / "designs" / "slides").exists())
            self.assertNotIn("   ", os.listdir(cwd_proj))

            # 3. CLI --project-root "   " without env falls back to cwd markers
            res_cwd = self._run_cli(
                GENERATE_SLIDE_PATH,
                ["--demo", "--project-root", "   "],
                cwd=cwd_proj,
            )
            self.assertEqual(res_cwd.returncode, 0, res_cwd.stderr)
            self.assertEqual(len(list((cwd_proj / "assets" / "designs" / "slides").glob("demo-pitch-*.html"))), 1)
            self.assertNotIn("   ", os.listdir(cwd_proj))

    def test_generate_deck_two_arg_signature_preserved(self):
        html = self.gen.generate_deck([{"type": "title", "title": "Hello"}], "Deck Title")
        self.assertIn("<title>Deck Title</title>", html)
        self.assertIn("Hello", html)
        self.assertIn("design-tokens.css", html)


if __name__ == "__main__":
    unittest.main()
