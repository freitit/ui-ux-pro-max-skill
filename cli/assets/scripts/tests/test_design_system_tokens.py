#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tests for --tokens dtcg|css export from the design-system generator.

Stdlib-only (unittest, not pytest) to match test_core.py -- this project ships
with zero external dependencies. The generate-tokens.cjs round-trip is skipped
when Node is missing; CI has Node.

Run with:
    python -m unittest discover -s scripts/tests -v
or directly:
    python scripts/tests/test_design_system_tokens.py
"""

import csv
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS_DIR))

from design_system import (  # noqa: E402
    SEMANTIC_COLOR_ENTRIES,
    _contrast_ratio,
    _generate_color_scale,
    _HEX6,
    _parse_color_rgb,
    _relative_luminance,
    _resolve_token_reference,
    build_design_tokens,
    build_enterprise_tokens,
    format_tokens_css,
    format_tokens_dtcg,
    generate_design_system,
)

ON_COLOR_PAIRS = (
    ("on_primary", "primary"),
    ("on_secondary", "secondary"),
    ("on_accent", "accent"),
    ("foreground", "background"),
    ("card_foreground", "card"),
    ("muted_foreground", "muted"),
    ("on_destructive", "destructive"),
)

SEARCH = SCRIPTS_DIR / "search.py"
REPO = next(
    parent for parent in Path(__file__).resolve().parents
    if (parent / "cli" / "assets" / "skills" / "design-system" / "scripts"
        / "generate-tokens.cjs").is_file()
)
GENERATE_TOKENS = (
    REPO / "cli" / "assets" / "skills" / "design-system" / "scripts"
    / "generate-tokens.cjs"
)
HEX_TOKEN = re.compile(r"^#[0-9A-Fa-f]{6}$")
CSS_VAR = re.compile(r"^\s+(--[a-z0-9-]+):\s*(.+);\s*$", re.MULTILINE)


def _node_available():
    return shutil.which("node") is not None


def _parse_css_vars(css: str) -> dict:
    return {name: value for name, value in CSS_VAR.findall(css)}


class TokenExportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = generate_design_system(
            "fintech dashboard", "Ledgerly", token_format="dtcg"
        )
        cls.ds = cls.result["design_system"]
        cls.tokens = cls.result["tokens"]

    def test_color_mode_is_recorded(self):
        self.assertIn(self.ds["color_mode"], ("light", "dark"))

    def test_dtcg_shape_matches_starter_conventions(self):
        tokens = self.tokens
        self.assertEqual(tokens["$schema"], "https://design-tokens.org/schema.json")
        self.assertIn("$description", tokens)
        self.assertIn(self.ds["color_mode"], tokens["$description"])
        self.assertIn("color", tokens)
        self.assertIn("font", tokens)
        self.assertIn("semantic", tokens)
        semantic_color = tokens["semantic"]["color"]
        for name in (
            "primary", "on-primary", "background", "foreground",
            "card", "muted", "border", "ring", "destructive",
        ):
            self.assertIn(name, semantic_color)
            self.assertEqual(semantic_color[name]["$type"], "color")
            self.assertEqual(semantic_color[name]["$value"], "{color.%s}" % name)
            self.assertEqual(tokens["color"][name]["$type"], "color")
            self.assertRegex(tokens["color"][name]["$value"], HEX_TOKEN)
        for role in ("heading", "body"):
            self.assertEqual(tokens["font"][role]["$type"], "fontFamily")
            self.assertTrue(tokens["font"][role]["$value"])
            self.assertEqual(
                tokens["semantic"]["font"][role]["$value"], "{font.%s}" % role
            )

    def test_every_exported_color_is_six_digit_hex(self):
        for name, token in self.tokens["color"].items():
            with self.subTest(color=name):
                self.assertEqual(token["$type"], "color")
                self.assertRegex(token["$value"], HEX_TOKEN)
                self.assertTrue(_HEX6.match(token["$value"]))

    def test_on_color_pairs_reuse_generator_contrast(self):
        colors = self.ds["colors"]
        for foreground, background in ON_COLOR_PAIRS:
            with self.subTest(pair=foreground):
                self.assertGreaterEqual(
                    _contrast_ratio(colors[foreground], colors[background]), 4.5
                )

    def test_css_uses_generate_tokens_variable_names(self):
        css = format_tokens_css(self.tokens)
        variables = _parse_css_vars(css)
        for _label, key, css_var in SEMANTIC_COLOR_ENTRIES:
            hex_val = self.ds["colors"].get(key)
            if not hex_val:
                continue
            self.assertEqual(variables[css_var], hex_val)
        self.assertIn("--font-heading", variables)
        self.assertIn("--font-body", variables)
        self.assertTrue(css.strip().startswith("/* Design Tokens"))
        self.assertIn(":root {", css)

    def test_dtcg_text_is_the_token_document(self):
        parsed = json.loads(self.result["text"])
        self.assertEqual(parsed["semantic"]["color"]["primary"]["$type"], "color")
        self.assertNotIn("TARGET:", self.result["text"])

    def test_css_token_format_prints_css(self):
        result = generate_design_system(
            "fintech dashboard", "Ledgerly", token_format="css"
        )
        self.assertIn("--color-primary:", result["text"])
        self.assertEqual(result["tokens"]["color"]["primary"]["$value"],
                         _parse_css_vars(result["text"])["--color-primary"])

    def test_spacing_tokens_only_when_density_is_set(self):
        plain = build_design_tokens(
            generate_design_system("fintech dashboard", "Ledgerly")["design_system"]
        )
        dense = build_design_tokens(
            generate_design_system(
                "fintech dashboard", "Ledgerly", density=9
            )["design_system"]
        )
        self.assertNotIn("space", plain)
        self.assertIn("space", dense)
        self.assertIn("xs", dense["semantic"]["space"])
        css_vars = _parse_css_vars(format_tokens_css(dense))
        self.assertIn("--space-xs", css_vars)


class DarkModeTokenTest(unittest.TestCase):
    def test_dark_query_marks_mode_and_emits_dark_surfaces(self):
        result = generate_design_system(
            "dark mode developer tool", "Nightshift", token_format="dtcg"
        )
        ds = result["design_system"]
        tokens = result["tokens"]
        self.assertEqual(ds["color_mode"], "dark")
        self.assertIn("dark", tokens["$description"].lower())
        background = tokens["color"]["background"]["$value"]
        foreground = tokens["color"]["foreground"]["$value"]
        self.assertRegex(background, HEX_TOKEN)
        self.assertGreater(
            _contrast_ratio(foreground, background), 4.5
        )
        css = format_tokens_css(tokens)
        self.assertEqual(_parse_css_vars(css)["--color-background"], background)


class PersistTokenTest(unittest.TestCase):
    def test_persist_dtcg_writes_tokens_json_beside_master(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = generate_design_system(
                "fintech dashboard", "Ledgerly", persist=True, output_dir=tmp,
                token_format="dtcg",
            )
            folder = Path(tmp) / "design-system" / "ledgerly"
            master = folder / "MASTER.md"
            tokens_json = folder / "tokens.json"
            self.assertTrue(master.exists())
            self.assertTrue(tokens_json.exists())
            self.assertFalse((folder / "tokens.css").exists())
            self.assertIn(str(tokens_json), result["persistence"]["created_files"])
            master_text = master.read_text(encoding="utf-8")
            self.assertIn("tokens.json", master_text)
            self.assertIn("master-level only", master_text)
            parsed = json.loads(tokens_json.read_text(encoding="utf-8"))
            self.assertEqual(parsed["semantic"]["color"]["primary"]["$type"], "color")

    def test_persist_css_writes_json_and_css(self):
        with tempfile.TemporaryDirectory() as tmp:
            generate_design_system(
                "fintech dashboard", "Ledgerly", persist=True, output_dir=tmp,
                token_format="css",
            )
            folder = Path(tmp) / "design-system" / "ledgerly"
            css_text = (folder / "tokens.css").read_text(encoding="utf-8")
            self.assertIn("--color-primary:", css_text)
            master = (folder / "MASTER.md").read_text(encoding="utf-8")
            self.assertIn("tokens.css", master)

    def test_page_overrides_do_not_write_page_tokens(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = generate_design_system(
                "fintech dashboard", "Ledgerly", persist=True, page="dashboard",
                output_dir=tmp, token_format="dtcg",
            )
            folder = Path(tmp) / "design-system" / "ledgerly"
            page = folder / "pages" / "dashboard.md"
            self.assertTrue(page.exists())
            self.assertTrue((folder / "tokens.json").exists())
            self.assertFalse((folder / "pages" / "tokens.json").exists())
            created = result["persistence"]["created_files"]
            self.assertTrue(any(path.endswith("tokens.json") for path in created))
            self.assertTrue(any(path.endswith("dashboard.md") for path in created))

    def test_skip_if_exists_then_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = generate_design_system(
                "fintech dashboard", "Ledgerly", persist=True, output_dir=tmp,
                token_format="dtcg",
            )
            tokens_json = Path(first["persistence"]["design_system_dir"]) / "tokens.json"
            original = tokens_json.read_text(encoding="utf-8")
            skipped = generate_design_system(
                "beauty spa", "Ledgerly", persist=True, output_dir=tmp,
                token_format="dtcg",
            )
            self.assertEqual(skipped["persistence"]["status"], "skipped_exists")
            self.assertEqual(tokens_json.read_text(encoding="utf-8"), original)
            forced = generate_design_system(
                "beauty spa", "Ledgerly", persist=True, output_dir=tmp,
                token_format="dtcg", force=True,
            )
            self.assertEqual(forced["persistence"]["status"], "success")
            self.assertNotEqual(tokens_json.read_text(encoding="utf-8"), original)


class TokenCliTest(unittest.TestCase):
    def run_search(self, *args):
        return subprocess.run(
            [sys.executable, str(SEARCH), *map(str, args)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    def test_tokens_without_design_system_is_an_argparse_error(self):
        proc = self.run_search("fintech dashboard", "--tokens", "dtcg")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--tokens", proc.stderr)
        self.assertIn("--design-system", proc.stderr)

    def test_cli_dtcg_stdout_is_json(self):
        proc = self.run_search(
            "fintech dashboard", "--design-system", "--tokens", "dtcg",
            "-p", "Ledgerly",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["semantic"]["color"]["primary"]["$type"], "color")

    def test_cli_css_stdout_has_root_variables(self):
        proc = self.run_search(
            "fintech dashboard", "--design-system", "--tokens", "css",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(":root {", proc.stdout)
        self.assertIn("--color-primary:", proc.stdout)

    def test_json_payload_includes_tokens(self):
        proc = self.run_search(
            "fintech dashboard", "--design-system", "--tokens", "dtcg", "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertIn("design_system", payload)
        self.assertIn("tokens", payload)
        self.assertIn("primary", payload["tokens"]["color"])


@unittest.skipUnless(_node_available(), "Node.js is required to round-trip tokens through generate-tokens.cjs")
class GenerateTokensRoundTripTest(unittest.TestCase):
    def test_cjs_css_matches_tokens_css_output(self):
        result = generate_design_system(
            "fintech dashboard", "Ledgerly", token_format="css"
        )
        python_css = format_tokens_css(result["tokens"])
        self.assertEqual(python_css, result["text"])
        with tempfile.TemporaryDirectory() as tmp:
            json_path = Path(tmp) / "tokens.json"
            cjs_css_path = Path(tmp) / "from-cjs.css"
            json_path.write_text(format_tokens_dtcg(result["tokens"]), encoding="utf-8")
            proc = subprocess.run(
                ["node", str(GENERATE_TOKENS), "--config", str(json_path),
                 "-o", str(cjs_css_path)],
                capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            cjs_css = cjs_css_path.read_text(encoding="utf-8")
            self.assertEqual(cjs_css, python_css)
            self.assertEqual(_parse_css_vars(cjs_css), _parse_css_vars(python_css))


ENTERPRISE_TEXT_PAIRS = (
    ("foreground", "background"),
    ("card-foreground", "card"),
    ("popover-foreground", "popover"),
    ("muted-foreground", "muted"),
    ("muted-foreground", "background"),
    ("muted-foreground", "card"),
    ("primary-foreground", "primary"),
    ("primary-foreground", "primary-hover"),
    ("primary-foreground", "primary-active"),
    ("secondary-foreground", "secondary"),
    ("secondary-foreground", "secondary-hover"),
    ("accent-foreground", "accent"),
    ("accent-foreground", "accent-hover"),
    ("destructive-foreground", "destructive"),
    ("destructive-foreground", "destructive-hover"),
    ("success-foreground", "success"),
    ("warning-foreground", "warning"),
    ("info-foreground", "info"),
    ("destructive", "background"),
    ("destructive", "card"),
)

ENTERPRISE_UI_PAIRS = (
    ("ring", "background"),
    ("ring", "card"),
    ("input", "background"),
    ("input", "card"),
    ("primary", "background"),
    ("primary", "card"),
)


def _iter_dtcg_leaves(node, prefix=()):
    if not isinstance(node, dict):
        return
    if "$value" in node:
        yield ".".join(prefix), node["$value"]
        return
    for key, val in node.items():
        if key.startswith("$"):
            continue
        yield from _iter_dtcg_leaves(val, (*prefix, key))


class EnterpriseTokenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.light_result = generate_design_system(
            "fintech dashboard", "Ledgerly", token_format="enterprise"
        )
        cls.light_tokens = cls.light_result["tokens"]
        cls.dark_result = generate_design_system(
            "dark mode developer tool", "Nightshift", token_format="enterprise"
        )
        cls.dark_tokens = cls.dark_result["tokens"]

    def _assert_all_references_resolve(self, tokens: dict):
        for section in ("semantic", "component", "themes"):
            for path, raw_value in _iter_dtcg_leaves(tokens[section], (section,)):
                with self.subTest(token=path):
                    self.assertIsInstance(raw_value, str)
                    self.assertTrue(raw_value.startswith("{") and raw_value.endswith("}"))
                    resolved = _resolve_token_reference(raw_value, tokens)
                    self.assertFalse(
                        isinstance(resolved, str) and ("{" in resolved or "}" in resolved),
                        f"Unresolved reference for {path}: {raw_value} -> {resolved}",
                    )

    def _assert_theme_wcag(self, tokens: dict):
        for theme_name in ("light", "dark", "high-contrast"):
            min_text = 7.0 if theme_name == "high-contrast" else 4.5
            min_ui = 4.5 if theme_name == "high-contrast" else 3.0
            theme_colors = tokens["themes"][theme_name]["semantic"]["color"]
            resolved = {
                role: _resolve_token_reference(entry["$value"], tokens)
                for role, entry in theme_colors.items()
            }
            for fg, bg in ENTERPRISE_TEXT_PAIRS:
                with self.subTest(theme=theme_name, pair=f"{fg}/{bg}"):
                    cr = _contrast_ratio(resolved[fg], resolved[bg])
                    self.assertIsNotNone(cr)
                    self.assertGreaterEqual(
                        cr, min_text,
                        f"{theme_name} {fg}({resolved[fg]}) on {bg}({resolved[bg]}) = {cr:.2f} < {min_text}",
                    )
            ui_pairs = list(ENTERPRISE_UI_PAIRS)
            if theme_name == "high-contrast":
                ui_pairs.extend([("border", "background"), ("border", "card")])
            for fg, bg in ui_pairs:
                with self.subTest(theme=theme_name, ui_pair=f"{fg}/{bg}"):
                    cr = _contrast_ratio(resolved[fg], resolved[bg])
                    self.assertIsNotNone(cr)
                    self.assertGreaterEqual(
                        cr, min_ui,
                        f"{theme_name} {fg}({resolved[fg]}) on {bg}({resolved[bg]}) = {cr:.2f} < {min_ui}",
                    )

    def test_three_layer_structure_and_extensions_metadata(self):
        tokens = self.light_tokens
        for key in ("$schema", "$description", "$extensions", "primitive", "semantic", "component", "themes"):
            self.assertIn(key, tokens)
        self.assertEqual(tokens["$schema"], "https://design-tokens.org/schema.json")
        uupm = tokens["$extensions"]["uupm"]
        self.assertEqual(uupm["format"], "enterprise")
        self.assertEqual(uupm["layers"], ["primitive", "semantic", "component"])
        self.assertEqual(uupm["query"], "fintech dashboard")
        self.assertEqual(uupm["project"], "Ledgerly")
        self.assertIn(uupm["colorMode"], ("light", "dark"))
        self.assertIn("wcag", uupm)
        for theme_name in ("light", "dark", "high-contrast"):
            self.assertIn(theme_name, tokens["themes"])
            self.assertIn(theme_name, uupm["wcag"])

    def test_primitive_completeness_and_monotonic_color_scales(self):
        prim = self.light_tokens["primitive"]
        for group in ("color", "spacing", "fontSize", "fontFamily", "radius", "shadow", "duration", "zIndex", "breakpoint"):
            self.assertIn(group, prim)

        expected_stops = ("50", "100", "200", "300", "400", "500", "600", "700", "800", "900", "950")
        for family in ("primary", "secondary", "accent", "neutral", "destructive", "success", "warning", "info"):
            scale = prim["color"][family]
            self.assertEqual(tuple(scale.keys()), expected_stops)
            luminances = []
            for stop in expected_stops:
                hex_val = scale[stop]["$value"]
                self.assertEqual(scale[stop]["$type"], "color")
                self.assertRegex(hex_val, HEX_TOKEN)
                luminances.append(_relative_luminance(hex_val))
            for idx in range(1, len(luminances)):
                self.assertLess(
                    luminances[idx], luminances[idx - 1],
                    f"{family} luminance not strictly decreasing at stop {expected_stops[idx]}",
                )
        self.assertEqual(prim["color"]["white"]["$value"], "#FFFFFF")
        self.assertEqual(prim["color"]["black"]["$value"], "#000000")
        self.assertEqual(prim["spacing"]["0"]["$value"], "0")
        self.assertTrue(prim["fontFamily"]["heading"]["$value"])
        self.assertTrue(prim["fontFamily"]["body"]["$value"])
        self.assertTrue(prim["fontFamily"]["mono"]["$value"])

    def test_density_dial_updates_primitive_spacing(self):
        spacious = build_enterprise_tokens(
            generate_design_system("fintech dashboard", "Ledgerly", density=2)["design_system"]
        )
        standard = build_enterprise_tokens(
            generate_design_system("fintech dashboard", "Ledgerly")["design_system"]
        )
        dense = build_enterprise_tokens(
            generate_design_system("fintech dashboard", "Ledgerly", density=9)["design_system"]
        )
        self.assertEqual(spacious["primitive"]["spacing"]["md"]["$value"], "24px")
        self.assertEqual(spacious["primitive"]["spacing"]["3xl"]["$value"], "96px")
        self.assertEqual(standard["primitive"]["spacing"]["md"]["$value"], "16px")
        self.assertEqual(standard["primitive"]["spacing"]["3xl"]["$value"], "64px")
        self.assertEqual(dense["primitive"]["spacing"]["xs"]["$value"], "2px")
        self.assertEqual(dense["primitive"]["spacing"]["md"]["$value"], "8px")
        self.assertEqual(dense["primitive"]["spacing"]["3xl"]["$value"], "32px")
        self.assertEqual(
            _resolve_token_reference(dense["component"]["card"]["padding"]["$value"], dense),
            "12px",
        )

    def test_component_coverage_and_recursive_references(self):
        self.assertEqual(
            set(self.light_tokens["component"].keys()),
            {"button", "input", "card", "badge", "modal"},
        )
        self._assert_all_references_resolve(self.light_tokens)
        self._assert_all_references_resolve(self.dark_tokens)

    def test_multi_theme_wcag_compliance_light_and_dark_queries(self):
        self._assert_theme_wcag(self.light_tokens)
        self._assert_theme_wcag(self.dark_tokens)

    def test_color_parsing_and_adversarial_palettes(self):
        self.assertEqual(_parse_color_rgb("#abc"), (170, 187, 204))
        self.assertEqual(_parse_color_rgb("#2563eb"), (37, 99, 235))
        self.assertIsNotNone(_parse_color_rgb("#abcd"))
        self.assertIsNotNone(_parse_color_rgb("#2563EB80"))
        self.assertIsNotNone(_parse_color_rgb("rgba(255,255,255,0.08)"))
        self.assertEqual(_parse_color_rgb("rgb(10, 20, 30)"), (10, 20, 30))
        self.assertIsNone(_parse_color_rgb("not-a-color"))

        # Adversarial scales (pure white, pure black, neon yellow, rgba, malformed)
        for seed in ("#FFFFFF", "#000000", "#FFFF00", "rgba(255,255,255,0.08)", "bad-input"):
            scale = _generate_color_scale(seed)
            lums = [_relative_luminance(scale[s]) for s in ("50", "100", "200", "300", "400", "500", "600", "700", "800", "900", "950")]
            for i in range(1, len(lums)):
                self.assertLess(lums[i], lums[i - 1], f"Scale for {seed} collapsed at index {i}")

        # Row 89 edge case (#FFFFFF primary on #888888 background) + rgba border + missing typography
        adversarial_ds = {
            "project_name": "Spatial OS",
            "category": "Spatial Computing",
            "color_mode": "light",
            "colors": {
                "primary": "#FFFFFF",
                "secondary": "#E5E5E5",
                "accent": "#FFFFFF",
                "background": "#888888",
                "foreground": "#000000",
                "border": "rgba(255,255,255,0.08)",
                "destructive": "#FF3B30",
                "ring": "#000000",
            },
            "typography": {"heading": "", "body": ""},
            "style": {"id": "spatial", "name": "Spatial"},
            "dials": {},
            "source_identities": {},
            "source_derivations": {},
        }
        adv_tokens = build_enterprise_tokens(adversarial_ds, query="spatial os")
        self._assert_all_references_resolve(adv_tokens)
        self._assert_theme_wcag(adv_tokens)

    def test_all_colors_csv_rows_pass_enterprise_wcag_and_references(self):
        colors_csv = REPO / "src" / "ui-ux-pro-max" / "data" / "colors.csv"
        with colors_csv.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertGreater(len(rows), 100)
        for idx, row in enumerate(rows, 1):
            bg_lum = _relative_luminance(row.get("Background", ""))
            mode = "dark" if (bg_lum is not None and bg_lum < 0.18) else "light"
            ds = {
                "project_name": row.get("Product Type") or f"Row{idx}",
                "category": row.get("Product Type") or "General",
                "color_mode": mode,
                "colors": {
                    "primary": row.get("Primary", ""),
                    "secondary": row.get("Secondary", ""),
                    "accent": row.get("Accent", ""),
                    "background": row.get("Background", ""),
                    "foreground": row.get("Foreground", ""),
                    "border": row.get("Border", ""),
                    "destructive": row.get("Destructive", ""),
                    "ring": row.get("Ring", ""),
                },
                "typography": {"heading": "Inter", "body": "Inter"},
                "style": {"id": "test", "name": "Test"},
                "dials": {},
                "source_identities": {"color": row.get("Product Type")},
                "source_derivations": {},
            }
            tokens = build_enterprise_tokens(ds)
            self._assert_theme_wcag(tokens)


class EnterpriseTokenCliTest(unittest.TestCase):
    def run_search(self, *args):
        return subprocess.run(
            [sys.executable, str(SEARCH), *map(str, args)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    def test_tokens_enterprise_without_design_system_fails(self):
        proc = self.run_search("fintech dashboard", "--tokens", "enterprise")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--tokens", proc.stderr)
        self.assertIn("--design-system", proc.stderr)

    def test_cli_enterprise_stdout_and_json_and_persist(self):
        proc = self.run_search(
            "fintech dashboard", "--design-system", "--tokens", "enterprise",
            "--density", "8", "-p", "Ledgerly",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["$extensions"]["uupm"]["format"], "enterprise")
        self.assertIn("primitive", payload)
        self.assertIn("semantic", payload)
        self.assertIn("component", payload)
        self.assertIn("themes", payload)
        self.assertEqual(payload["primitive"]["spacing"]["xs"]["$value"], "2px")

        json_proc = self.run_search(
            "fintech dashboard", "--design-system", "--tokens", "enterprise", "--json",
        )
        self.assertEqual(json_proc.returncode, 0, json_proc.stderr)
        json_payload = json.loads(json_proc.stdout)
        self.assertIn("design_system", json_payload)
        self.assertIn("tokens", json_payload)
        self.assertEqual(json_payload["tokens"]["$extensions"]["uupm"]["format"], "enterprise")

        with tempfile.TemporaryDirectory() as tmp:
            persist_proc = self.run_search(
                "fintech dashboard", "--design-system", "--tokens", "enterprise",
                "--persist", "-p", "Ledgerly", "--output-dir", tmp,
            )
            self.assertEqual(persist_proc.returncode, 0, persist_proc.stderr)
            tokens_json = Path(tmp) / "design-system" / "ledgerly" / "tokens.json"
            master_md = Path(tmp) / "design-system" / "ledgerly" / "MASTER.md"
            self.assertTrue(tokens_json.exists())
            self.assertTrue(master_md.exists())
            persisted = json.loads(tokens_json.read_text(encoding="utf-8"))
            self.assertEqual(persisted["$extensions"]["uupm"]["format"], "enterprise")
            self.assertIn("high-contrast", persisted["themes"])

    @unittest.skipUnless(_node_available(), "Node.js is required to test generate-tokens.cjs interop")
    def test_enterprise_tokens_json_works_with_generate_tokens_cjs(self):
        result = generate_design_system(
            "fintech dashboard", "Ledgerly", token_format="enterprise"
        )
        with tempfile.TemporaryDirectory() as tmp:
            json_path = Path(tmp) / "tokens.json"
            css_path = Path(tmp) / "tokens.css"
            json_path.write_text(format_tokens_dtcg(result["tokens"]), encoding="utf-8")
            proc = subprocess.run(
                ["node", str(GENERATE_TOKENS), "--config", str(json_path), "-o", str(css_path)],
                capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            css = css_path.read_text(encoding="utf-8")
            self.assertIn("--button-bg:", css)
            self.assertNotRegex(css, r"\{[a-zA-Z]")


if __name__ == "__main__":
    unittest.main(verbosity=2)
