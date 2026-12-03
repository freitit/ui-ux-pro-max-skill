#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Design System Generator - Aggregates search results and applies reasoning
to generate comprehensive design system recommendations.

Usage:
    from design_system import generate_design_system
    result = generate_design_system("SaaS dashboard", "My Project")
    print(result["text"])

    # With persistence (Master + Overrides pattern)
    result = generate_design_system("SaaS dashboard", "My Project", persist=True, output_dir="/path/to/project")
    result["persistence"]  # {"status": "success"|"skipped_exists", "created_files": [...], ...}
    result = generate_design_system("SaaS dashboard", "My Project", persist=True, page="dashboard", output_dir="/path/to/project")
"""

import colorsys
import csv
import json
import os
import re
import sys
import io
import tempfile
import unicodedata
from datetime import datetime
from pathlib import Path
from core import search, DATA_DIR
from reasoning_contract import apply_decision_rules, parse_decision_rules

# Force UTF-8 for stdout/stderr to handle emojis/box-drawing chars on Windows (cp1252 default)
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
if sys.stderr.encoding and sys.stderr.encoding.lower() != 'utf-8':
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')


# ============ CONFIGURATION ============
REASONING_FILE = "ui-reasoning.csv"

_RTL_LANGUAGES = {"ar", "fa", "he", "ps", "ur", "yi"}


def resolve_preview_locale(text: str, lang: str = None, direction: str = None) -> tuple:
    """Resolve preview language and direction; only letters count for inference."""
    if lang:
        default_direction = "rtl" if lang.split("-")[0].lower() in _RTL_LANGUAGES else "ltr"
        return lang, direction or default_direction

    for character in text:
        if not character.isalpha() or unicodedata.bidirectional(character) not in {"R", "AL"}:
            continue
        name = unicodedata.name(character, "")
        if name.startswith("ARABIC "):
            inferred_lang = "ar"
        elif name.startswith("HEBREW "):
            inferred_lang = "he"
        else:
            inferred_lang = "und"
        return inferred_lang, direction or "rtl"

    return "en", direction or "ltr"


SEARCH_CONFIG = {
    "product": {"max_results": 1},
    "style": {"max_results": 3},
    "color": {"max_results": 5},
    "landing": {"max_results": 2},
    "typography": {"max_results": 2}
}

SEMANTIC_COLOR_ENTRIES = (
    ("Primary", "primary", "--color-primary"),
    ("On Primary", "on_primary", "--color-on-primary"),
    ("Secondary", "secondary", "--color-secondary"),
    ("On Secondary", "on_secondary", "--color-on-secondary"),
    ("Accent/CTA", "accent", "--color-accent"),
    ("On Accent/CTA", "on_accent", "--color-on-accent"),
    ("Background", "background", "--color-background"),
    ("Foreground", "foreground", "--color-foreground"),
    ("Card", "card", "--color-card"),
    ("Card Foreground", "card_foreground", "--color-card-foreground"),
    ("Muted", "muted", "--color-muted"),
    ("Muted Foreground", "muted_foreground", "--color-muted-foreground"),
    ("Border", "border", "--color-border"),
    ("Destructive", "destructive", "--color-destructive"),
    ("On Destructive", "on_destructive", "--color-on-destructive"),
    ("Ring", "ring", "--color-ring"),
)

# ============ DESIGN DIALS (1-10) ============
# Inspired by taste-skill's DESIGN_VARIANCE / MOTION_INTENSITY / VISUAL_DENSITY
# knobs: three optional 1-10 sliders that bias the existing query-based search
# instead of replacing it. Each dial buckets into a low/mid/high tier.
DIAL_TIERS = {
    "variance": [
        (1, 3, {"label": "Centered / Minimal", "style_keywords": ["Minimalism", "Exaggerated Minimalism", "centered", "symmetric", "grid-based"]}),
        (4, 7, {"label": "Balanced / Modern", "style_keywords": ["modern", "structured", "balanced"]}),
        (8, 10, {"label": "Bold / Asymmetric", "style_keywords": ["Brutalism", "Bento Grids", "asymmetric", "experimental"]}),
    ],
    "motion": [
        (1, 3, {"label": "Subtle", "tier": "Subtle"}),
        (4, 7, {"label": "Standard", "tier": "Standard"}),
        (8, 10, {"label": "Complex", "tier": "Complex"}),
    ],
    "density": [
        (1, 3, {"label": "Spacious", "spacing": {"xs": "4px", "sm": "8px", "md": "24px", "lg": "32px", "xl": "48px", "2xl": "64px", "3xl": "96px"}}),
        (4, 7, {"label": "Standard", "spacing": {"xs": "4px", "sm": "8px", "md": "16px", "lg": "24px", "xl": "32px", "2xl": "48px", "3xl": "64px"}}),
        (8, 10, {"label": "Dense / Dashboard", "spacing": {"xs": "2px", "sm": "4px", "md": "8px", "lg": "12px", "xl": "16px", "2xl": "24px", "3xl": "32px"}}),
    ],
}


def _resolve_dial(dial_name: str, value) -> dict:
    """Bucket a 1-10 dial value into its tier config. Returns None if value is None."""
    if value is None:
        return None
    value = max(1, min(10, int(value)))
    for lo, hi, info in DIAL_TIERS[dial_name]:
        if lo <= value <= hi:
            return {**info, "value": value}
    return None


# ============ COLOR MODE RESOLUTION ============
# Style, palette and anti-patterns are resolved from separate CSVs. Without a
# shared notion of "which mode did we land on", a dark-primary style can be
# paired with a light palette and a "don't use dark mode" anti-pattern.

# Phrases in styles.csv "Light Mode ✓" / "Dark Mode ✓" that mark a style as
# dark-first rather than merely dark-capable ("✓ Full" means both work).
_DARK_PRIMARY_MARKERS = (
    "dark mode primary", "dark primary", "dark-only", "dark only",
    "dark preferred", "dark focused", "dark-first", "dark rich",
    "light mode only as exception",
)

# Query phrases that are an explicit request for a dark theme.
_DARK_QUERY_MARKERS = (
    "dark mode", "dark theme", "dark ui", "dark-mode", "darkmode",
    "night mode", "midnight", "oled", "amoled",
)

# Anti-pattern clauses that contradict a resolved dark mode.
_DARK_ANTI_PATTERN_MARKERS = ("dark mode", "dark modes", "dark theme")

# Relative luminance below which a Background hex counts as a dark surface.
# #1F2937 (the lightest dark background in colors.csv) sits at ~0.026 and
# #E8ECF1 (the darkest light background) at ~0.79, so the gap is wide.
_DARK_BACKGROUND_MAX_LUMINANCE = 0.18


def _relative_luminance(hex_color: str):
    """WCAG relative luminance of a #RRGGBB string, or None if unparseable."""
    if not hex_color:
        return None
    value = hex_color.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    if len(value) != 6:
        return None
    try:
        channels = [int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    except ValueError:
        return None
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
              for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _palette_is_dark(palette: dict) -> bool:
    """True when a colors.csv row's Background is a dark surface."""
    luminance = _relative_luminance((palette or {}).get("Background", ""))
    return luminance is not None and luminance < _DARK_BACKGROUND_MAX_LUMINANCE


def _contrast_ratio(first: str, second: str):
    """WCAG contrast ratio for two hex colors, or None if either is invalid."""
    first_luminance = _relative_luminance(first)
    second_luminance = _relative_luminance(second)
    if first_luminance is None or second_luminance is None:
        return None
    lighter = max(first_luminance, second_luminance)
    darker = min(first_luminance, second_luminance)
    return (lighter + 0.05) / (darker + 0.05)


def _style_is_dark_primary(style: dict) -> bool:
    """True when a styles.csv row describes itself as dark-first."""
    if not style:
        return False
    preferred_mode = style.get("Preferred Mode", "").strip().lower()
    if preferred_mode in {"dark", "light"}:
        return preferred_mode == "dark"
    if (style.get("Light Mode ✓") == "not-recommended"
            and style.get("Dark Mode ✓") == "supported"):
        return True
    declared = "{} {}".format(
        style.get("Light Mode ✓", ""), style.get("Dark Mode ✓", "")
    ).lower()
    return any(marker in declared for marker in _DARK_PRIMARY_MARKERS)


def _query_wants_dark(query: str) -> bool:
    """True when the query explicitly asks for a dark theme."""
    lowered = (query or "").lower()
    # Anchor at a word start so "homeschooled" or "water-cooled" is not "oled".
    return any(re.search(r"(?<!\w)" + re.escape(marker), lowered)
               for marker in _DARK_QUERY_MARKERS)


def _resolve_color_mode(query: str, style: dict) -> str:
    """Resolve the mode the rest of the output has to agree with."""
    if _query_wants_dark(query) or _style_is_dark_primary(style):
        return "dark"
    return "light"


def _derive_dark_palette(palette: dict) -> dict:
    """Keep product brand tokens while deriving accessible dark surfaces."""
    derived = dict(palette)
    background = "#0F172A"
    ring_candidates = (
        palette.get("Ring"), palette.get("Accent"), palette.get("Primary"),
        "#60A5FA",
    )
    ring = next(
        (candidate for candidate in ring_candidates
         if (_contrast_ratio(candidate, background) or 0) >= 3),
        "#60A5FA",
    )
    derived.update({
        "Background": background,
        "Foreground": "#F8FAFC",
        "Card": "#111827",
        "Card Foreground": "#F8FAFC",
        "Muted": "#1E293B",
        "Muted Foreground": "#CBD5E1",
        "Border": "#334155",
        "Ring": ring,
        "_mode_derivation": "derived-dark",
    })
    return derived


def _select_palette_for_mode(palettes: list, mode: str,
                             category: str = None) -> dict:
    """Pick the highest-ranked palette matching the resolved mode.

    Only the dark case filters. Light is left on the existing "top hit wins"
    behaviour so queries that never mention a mode keep their current palette.
    Falls back to the top hit when the data has no matching ramp.
    """
    if not palettes:
        return {}
    category_palette = next(
        (palette for palette in palettes
         if palette.get("Product Type") == category),
        None,
    )
    if category_palette:
        if mode == "dark" and not _palette_is_dark(category_palette):
            return _derive_dark_palette(category_palette)
        return category_palette
    if mode == "dark":
        for palette in palettes:
            if _palette_is_dark(palette):
                return palette
    return palettes[0]


def _filter_anti_patterns_for_mode(anti_patterns: str, mode: str) -> str:
    """Drop "avoid dark mode" advice once dark mode is the resolved answer."""
    if mode != "dark" or not anti_patterns:
        return anti_patterns
    kept = [
        clause for clause in anti_patterns.split("+")
        if not any(marker in clause.lower() for marker in _DARK_ANTI_PATTERN_MARKERS)
    ]
    return " + ".join(clause.strip() for clause in kept if clause.strip())


def _mode_support_labels(style: dict, anti_patterns: str):
    """Light/dark support labels that agree with the product's anti-patterns.

    A light result keeps its "avoid dark mode" clause, so a dark-capable style
    must not read as a plain "Dark supported" next to it.
    """
    light = style.get("light_mode", "")
    dark = style.get("dark_mode", "")
    avoids_dark = any(
        marker in (anti_patterns or "").lower() for marker in _DARK_ANTI_PATTERN_MARKERS
    )
    if dark and dark != "not-recommended" and avoids_dark:
        dark = f"{dark}, but avoid for this product"
    return light, dark


def _button_outline_text_color(colors: dict) -> str:
    """Primary for outline-button text when it is readable, else the foreground."""
    primary = colors.get("primary", "#2563EB")
    background = colors.get("background", "#FFFFFF")
    if (_contrast_ratio(primary, background) or 0) >= 4.5:
        return primary
    return colors.get("foreground") or primary


# ============ DESIGN SYSTEM GENERATOR ============
class DesignSystemGenerator:
    """Generates design system recommendations from aggregated searches."""

    def __init__(self):
        self.reasoning_data = self._load_reasoning()
        self.style_data = self._load_styles()
        self.style_lookup = self._build_style_lookup(self.style_data)
        self.landing_lookup = self._load_landing_patterns()

    def _load_reasoning(self) -> list:
        """Load reasoning rules from CSV."""
        filepath = DATA_DIR / REASONING_FILE
        if not filepath.exists():
            return []
        with open(filepath, 'r', encoding='utf-8') as f:
            return list(csv.DictReader(f))

    def _load_styles(self) -> list:
        filepath = DATA_DIR / "styles.csv"
        if not filepath.exists():
            return []
        with open(filepath, 'r', encoding='utf-8') as f:
            return list(csv.DictReader(f))

    def _load_landing_patterns(self) -> dict:
        filepath = DATA_DIR / "landing.csv"
        if not filepath.exists():
            return {}
        with open(filepath, 'r', encoding='utf-8') as f:
            lookup = {}
            for row in csv.DictReader(f):
                identities = [row.get("Pattern ID", ""), row.get("Pattern Name", "")]
                identities.extend(row.get("Aliases", "").split("|"))
                for identity in identities:
                    if identity.strip():
                        lookup[identity.strip().casefold()] = row
            return lookup

    @staticmethod
    def _build_style_lookup(styles: list) -> dict:
        lookup = {}
        for style in styles:
            keys = [style.get("Style ID", ""), style.get("Style Category", "")]
            keys.extend(style.get("Aliases", "").split("|"))
            for key in keys:
                if key.strip():
                    lookup[key.strip().casefold()] = style
        return lookup

    def _resolve_style(self, reference: str) -> dict:
        style = self.style_lookup.get(str(reference or "").strip().casefold(), {})
        seen = set()
        while style and style.get("Status", "active") == "deprecated":
            style_id = style.get("Style ID", "")
            parent_id = style.get("Parent Style ID", "")
            if not parent_id or style_id in seen:
                return {}
            seen.add(style_id)
            style = self.style_lookup.get(parent_id.casefold(), {})
        return style

    def _multi_domain_search(self, query: str, category: str,
                             reasoning: dict, style_priority: list = None) -> dict:
        """Execute searches across multiple domains."""
        results = {}
        constraints = " ".join(
            item.replace("-", " ")
            for item in reasoning.get("constraints", [])
        )
        resolved_query = " ".join(
            part for part in (query, category, constraints) if part
        )
        for domain, config in SEARCH_CONFIG.items():
            if domain == "style" and style_priority:
                priority_query = " ".join(style_priority[:2])
                results[domain] = search(
                    f"{resolved_query} {priority_query}", domain, config["max_results"])
            elif domain == "color":
                results[domain] = search(
                    f"{reasoning.get('color_mood', '')} {resolved_query}",
                    domain, config["max_results"])
            elif domain == "landing":
                # The reasoning pattern is the landing query contract. Mixing the
                # product prompt into it can push token coverage below the
                # abstention threshold even when the pattern names an exact row.
                pattern = reasoning.get("pattern", "")
                landing_query = pattern if pattern.casefold() in self.landing_lookup else (
                    f"{pattern} {resolved_query}"
                )
                results[domain] = search(
                    landing_query or query, domain, config["max_results"])
            elif domain == "typography":
                results[domain] = search(
                    f"{reasoning.get('typography_mood', '')} {resolved_query}",
                    domain, config["max_results"])
            else:
                results[domain] = search(query, domain, config["max_results"])
        return results

    def _find_reasoning_rule(self, category: str) -> dict:
        """Find matching reasoning rule for a category."""
        category_lower = category.strip().casefold()
        for rule in self.reasoning_data:
            if rule.get("UI_Category", "").strip().casefold() == category_lower:
                return rule
        return {}

    def _apply_reasoning(self, category: str, query: str) -> dict:
        """Apply reasoning rules to search results."""
        rule = self._find_reasoning_rule(category)

        if not rule:
            return {
                "pattern": "Hero + Features + CTA",
                "style_priority": ["Minimalism", "Flat Design"],
                "color_mood": "Professional",
                "typography_mood": "Clean",
                "key_effects": "Subtle hover transitions",
                "anti_patterns": "",
                "decision_rules": {},
                "activated_rules": [],
                "constraints": [],
                "preferred_mode": None,
                "is_default": True,
                "severity": "MEDIUM"
            }

        decision_rules = parse_decision_rules(rule.get("Decision_Rules", "{}"))
        applied = apply_decision_rules(decision_rules, query)
        style_priority = [s.strip() for s in rule.get("Style_Priority", "").split("+")]
        applied_style_names = [
            self._resolve_style(style_id).get("Style Category", style_id)
            for style_id in applied["style_ids"]
        ]

        return {
            "pattern": applied["pattern"] or rule.get("Recommended_Pattern", ""),
            "style_priority": applied_style_names + style_priority,
            "color_mood": rule.get("Color_Mood", ""),
            "typography_mood": rule.get("Typography_Mood", ""),
            "key_effects": rule.get("Key_Effects", ""),
            "anti_patterns": rule.get("Anti_Patterns", ""),
            "decision_rules": decision_rules,
            "activated_rules": applied["activated"],
            "constraints": applied["constraints"],
            "preferred_mode": applied["mode"],
            "is_default": False,
            "severity": rule.get("Severity", "MEDIUM")
        }

    def _select_best_match(self, results: list, priority_keywords: list) -> dict:
        """Select best matching result based on priority keywords."""
        if not results:
            return {}

        if not priority_keywords:
            return results[0]

        # Canonical reasoning has authority over lexical candidates. Returning
        # the resolved row directly prevents a platform variant in BM25 top-3
        # from displacing the explicit family recommendation.
        for priority in priority_keywords:
            resolved = self._resolve_style(priority)
            if resolved and resolved.get("Status", "active") != "deprecated":
                return dict(resolved)

        # Second: score by keyword match in all fields
        scored = []
        for result in results:
            result_str = str(result).lower()
            score = 0
            for kw in priority_keywords:
                kw_tokens = set(re.findall(r"[a-z0-9]+", kw.lower()))
                name_tokens = set(re.findall(
                    r"[a-z0-9]+", result.get("Style Category", "").lower()))
                if kw_tokens and kw_tokens <= name_tokens:
                    score += 10
                elif kw_tokens & set(re.findall(
                        r"[a-z0-9]+", result.get("Keywords", "").lower())):
                    score += 3
                elif any(token in result_str for token in kw_tokens):
                    score += 1
            scored.append((score, result))

        scored.sort(key=lambda x: x[0], reverse=True)
        return scored[0][1] if scored and scored[0][0] > 0 else results[0]

    def _extract_results(self, search_result: dict) -> list:
        """Extract results list from search result dict."""
        return search_result.get("results", [])

    def generate(self, query: str, project_name: str = None,
                 variance: int = None, motion: int = None, density: int = None,
                 lang: str = None, direction: str = None) -> dict:
        """Generate complete design system recommendation.

        variance/motion/density are optional 1-10 dials (see DIAL_TIERS) that bias
        style selection, pull in a matching motion.csv snippet, and override the
        spacing scale, without changing behavior when left unset.
        """
        variance_info = _resolve_dial("variance", variance)
        motion_info = _resolve_dial("motion", motion)
        density_info = _resolve_dial("density", density)

        # Step 1: First search product to get category
        product_result = search(query, "product", 1)
        product_results = product_result.get("results", [])
        category = "General"
        if product_results:
            category = product_results[0].get("Product Type", "General")

        # Step 2: Get reasoning rules for this category
        reasoning = self._apply_reasoning(category, query)
        style_priority = reasoning.get("style_priority", [])

        # DESIGN_VARIANCE dial: bias style retrieval/selection toward
        # centered-minimal (low) or bold-asymmetric (high) keywords.
        effective_style_priority = style_priority
        if variance_info:
            effective_style_priority = variance_info["style_keywords"] + style_priority

        # Step 3: Multi-domain search with style priority hints
        search_results = self._multi_domain_search(
            query, category, reasoning, effective_style_priority)
        search_results["product"] = product_result  # Reuse product search

        # Step 4: Select best matches from each domain using priority
        style_results = self._extract_results(search_results.get("style", {}))
        color_results = self._extract_results(search_results.get("color", {}))
        typography_results = self._extract_results(search_results.get("typography", {}))
        landing_results = self._extract_results(search_results.get("landing", {}))

        best_style = self._select_best_match(style_results, effective_style_priority)
        # Resolve the mode from the style + query first, then pick a palette that
        # agrees with it. Ranking colors independently is what let a dark-primary
        # style ship with a light background.
        color_mode = reasoning.get("preferred_mode") or _resolve_color_mode(query, best_style)
        best_color = _select_palette_for_mode(color_results, color_mode, category)
        best_typography = typography_results[0] if typography_results else {}
        best_landing = next(
            (row for row in landing_results
             if row.get("Pattern Name") == reasoning.get("pattern")),
            landing_results[0] if landing_results else {},
        )

        # MOTION_INTENSITY dial: pull a matching GSAP skeleton from motion.csv
        # (domain key is "gsap", not "motion" - PR #296 already owns the "motion"
        # domain for Emil Kowalski's motion-design principles, motion-principles.csv).
        motion_snippet = {}
        if motion_info:
            motion_result = search(f"{query} {motion_info['tier']}", "gsap", 5)
            motion_matches = motion_result.get("results", [])
            tiered = [m for m in motion_matches if m.get("Intensity Tier") == motion_info["tier"]]
            if tiered:
                motion_snippet = tiered[0]
            elif motion_matches:
                motion_snippet = motion_matches[0]

        # Step 5: Build final recommendation
        # Combine effects from both reasoning and style search
        style_effects = best_style.get("Effects & Animation", "")
        reasoning_effects = reasoning.get("key_effects", "")
        combined_effects = style_effects if style_effects else reasoning_effects

        preview_lang, preview_direction = resolve_preview_locale(query, lang=lang)
        if not lang and preview_direction == "ltr" and project_name:
            preview_lang, preview_direction = resolve_preview_locale(project_name)

        return {
            "project_name": project_name or query.upper(),
            "lang": preview_lang,
            "direction": direction or preview_direction,
            "category": category,
            "pattern": {
                "name": best_landing.get("Pattern Name", reasoning.get("pattern", "Hero + Features + CTA")),
                "sections": best_landing.get("Section Order", "Hero > Features > CTA"),
                "cta_placement": best_landing.get("Primary CTA Placement", "Above fold"),
                "color_strategy": best_landing.get("Color Strategy", ""),
                "conversion": best_landing.get("Conversion Optimization", "")
            },
            "style": {
                "id": best_style.get("Style ID", "minimalism-and-swiss-style"),
                "name": best_style.get("Style Category", "Minimalism"),
                "type": best_style.get("Type", "General"),
                "effects": style_effects,
                "keywords": best_style.get("Keywords", ""),
                "best_for": best_style.get("Best For", ""),
                "performance": best_style.get("Performance", ""),
                "accessibility": best_style.get("Accessibility", ""),
                "light_mode": best_style.get("Light Mode ✓", ""),
                "dark_mode": best_style.get("Dark Mode ✓", ""),
            },
            "colors": {
                "primary": best_color.get("Primary", "#2563EB"),
                "on_primary": best_color.get("On Primary", ""),
                "secondary": best_color.get("Secondary", "#3B82F6"),
                "on_secondary": best_color.get("On Secondary", ""),
                "accent": best_color.get("Accent", "#F97316"),
                "on_accent": best_color.get("On Accent", ""),
                "background": best_color.get("Background", "#F8FAFC"),
                "foreground": best_color.get("Foreground", "#1E293B"),
                "card": best_color.get("Card", ""),
                "card_foreground": best_color.get("Card Foreground", ""),
                "muted": best_color.get("Muted", ""),
                "muted_foreground": best_color.get("Muted Foreground", ""),
                "border": best_color.get("Border", ""),
                "destructive": best_color.get("Destructive", ""),
                "on_destructive": best_color.get("On Destructive", ""),
                "ring": best_color.get("Ring", ""),
                "notes": best_color.get("Notes", ""),
                # Keep legacy keys for backward compat in MASTER.md
                "cta": best_color.get("Accent", "#F97316"),
                "text": best_color.get("Foreground", "#1E293B"),
                "on_cta": best_color.get("On Accent", ""),
            },
            "typography": {
                "heading": best_typography.get("Heading Font", "Inter"),
                "body": best_typography.get("Body Font", "Inter"),
                "mood": best_typography.get("Mood/Style Keywords", reasoning.get("typography_mood", "")),
                "best_for": best_typography.get("Best For", ""),
                "google_fonts_url": best_typography.get("Google Fonts URL", ""),
                "css_import": best_typography.get("CSS Import", ""),
                "tailwind_config": best_typography.get("Tailwind Config", ""),
                "category": best_typography.get("Category", ""),
            },
            "key_effects": combined_effects,
            "anti_patterns": _filter_anti_patterns_for_mode(
                reasoning.get("anti_patterns", ""), color_mode
            ),
            "decision_rules": reasoning.get("decision_rules", {}),
            "activated_rules": reasoning.get("activated_rules", []),
            "constraints": reasoning.get("constraints", []),
            "reasoning_default": reasoning.get("is_default", False),
            "source_identities": {
                "product": category if product_results else None,
                "reasoning": category if not reasoning.get("is_default") else None,
                "style": best_style.get("Style ID") or best_style.get("Style Category"),
                "color": best_color.get("Product Type"),
                "typography": best_typography.get("Font Pairing Name"),
                "landing": best_landing.get("Pattern Name"),
            },
            "color_mode": color_mode,
            "source_derivations": {
                "color_mode": best_color.get("_mode_derivation"),
            },
            "severity": reasoning.get("severity", "MEDIUM"),
            "dials": {
                "variance": variance_info["value"] if variance_info else None,
                "variance_label": variance_info["label"] if variance_info else None,
                "motion": motion_info["value"] if motion_info else None,
                "motion_label": motion_info["label"] if motion_info else None,
                "density": density_info["value"] if density_info else None,
                "density_label": density_info["label"] if density_info else None,
            },
            "motion_snippet": motion_snippet,
            "spacing_scale": density_info["spacing"] if density_info else None,
        }


# ============ OUTPUT FORMATTERS ============
BOX_WIDTH = 90  # Wider box for more content


def hex_to_ansi(hex_color: str) -> str:
    """Convert hex color to ANSI True Color swatch (██) with fallback."""
    if not hex_color or not hex_color.startswith('#'):
        return ""
    colorterm = os.environ.get('COLORTERM', '')
    if colorterm not in ('truecolor', '24bit'):
        return ""
    hex_color = hex_color.lstrip('#')
    if len(hex_color) != 6:
        return ""
    try:
        r, g, b = int(hex_color[0:2], 16), int(hex_color[2:4], 16), int(hex_color[4:6], 16)
    except ValueError:
        return ""
    return f"\033[38;2;{r};{g};{b}m██\033[0m "


_ANSI_ESCAPE_RE = re.compile(r"\033\[[0-9;]*[A-Za-z]")


def _char_display_width(ch: str) -> int:
    """Return terminal display column width for a single Unicode character."""
    if unicodedata.category(ch) in ("Mn", "Me", "Cf", "Cc"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def display_width(text: str) -> int:
    """Measure terminal display columns, ignoring ANSI escapes and combining marks."""
    return sum(_char_display_width(ch) for ch in _ANSI_ESCAPE_RE.sub("", text))


def ansi_ljust(s: str, width: int) -> str:
    """Pad string with spaces to terminal display width, ignoring ANSI escapes."""
    pad = width - display_width(s)
    return s + (" " * max(0, pad))


def section_header(name: str, width: int) -> str:
    """Create a Unicode section separator: ├─── NAME ───...┤"""
    label = f"─── {name} "
    fill = "─" * max(0, width - display_width(label) - 1)
    return f"├{label}{fill}┤"


def _split_word_to_width(word: str, max_width: int) -> list:
    """Split a long word into display-width-bounded chunks without breaking combining marks."""
    if max_width <= 0:
        return [word]
    chunks = []
    chunk = []
    chunk_width = 0
    for ch in word:
        ch_width = _char_display_width(ch)
        if chunk and chunk_width + ch_width > max_width:
            chunks.append("".join(chunk))
            chunk = [ch]
            chunk_width = ch_width
        else:
            chunk.append(ch)
            chunk_width += ch_width
    if chunk:
        chunks.append("".join(chunk))
    return chunks


def format_ascii_box(design_system: dict) -> str:
    """Format design system as Unicode box with ANSI color swatches."""
    project = design_system.get("project_name", "PROJECT")
    pattern = design_system.get("pattern", {})
    style = design_system.get("style", {})
    colors = design_system.get("colors", {})
    typography = design_system.get("typography", {})
    effects = design_system.get("key_effects", "")
    anti_patterns = design_system.get("anti_patterns", "")
    dials = design_system.get("dials", {})
    motion_snippet = design_system.get("motion_snippet", {})

    def wrap_text(text: str, prefix: str, width: int) -> list:
        """Wrap long text into multiple lines, splitting tokens wider than a line by display width."""
        if not text:
            return []
        prefix_width = display_width(prefix)
        room = width - 2 - prefix_width
        words = []
        for word in text.split():
            if room > 0 and display_width(word) > room:
                words.extend(_split_word_to_width(word, room))
            else:
                words.append(word)
        lines = []
        current_line = prefix
        current_width = prefix_width
        for word in words:
            word_width = display_width(word)
            sep = " " if current_line != prefix else ""
            sep_width = 1 if sep else 0
            if current_width + sep_width + word_width <= width - 2:
                current_line += sep + word
                current_width += sep_width + word_width
            else:
                if current_line != prefix:
                    lines.append(current_line)
                current_line = prefix + word
                current_width = prefix_width + word_width
        if current_line != prefix:
            lines.append(current_line)
        return lines

    def add_wrapped(text: str, prefix: str = "│     ") -> None:
        for line in wrap_text(text, prefix, BOX_WIDTH):
            lines.append(ansi_ljust(line, BOX_WIDTH) + "│")

    # Build sections from pattern
    sections = pattern.get("sections", "").split(" > ")
    sections = [s.strip() for s in sections if s.strip()]

    # Build output lines
    lines = []
    w = BOX_WIDTH - 1

    # Header with double-line box
    lines.append("╔" + "═" * w + "╗")
    lines.append(ansi_ljust(f"║  TARGET: {project} - RECOMMENDED DESIGN SYSTEM", BOX_WIDTH) + "║")
    lines.append("╚" + "═" * w + "╝")
    lines.append("┌" + "─" * w + "┐")

    # Design Dials section (only if at least one dial was set)
    if any(dials.get(k) is not None for k in ("variance", "motion", "density")):
        lines.append(section_header("DESIGN DIALS", BOX_WIDTH))
        if dials.get("variance") is not None:
            lines.append(ansi_ljust(f"│  Variance: {dials['variance']}/10 — {dials['variance_label']}", BOX_WIDTH) + "│")
        if dials.get("motion") is not None:
            lines.append(ansi_ljust(f"│  Motion:   {dials['motion']}/10 — {dials['motion_label']}", BOX_WIDTH) + "│")
        if dials.get("density") is not None:
            lines.append(ansi_ljust(f"│  Density:  {dials['density']}/10 — {dials['density_label']}", BOX_WIDTH) + "│")

    # Pattern section
    lines.append(section_header("PATTERN", BOX_WIDTH))
    add_wrapped(f"Name: {pattern.get('name', '')}", "│  ")
    if pattern.get('conversion'):
        add_wrapped(f"Conversion: {pattern.get('conversion', '')}")
    if pattern.get('cta_placement'):
        add_wrapped(f"CTA: {pattern.get('cta_placement', '')}")
    lines.append(ansi_ljust("│     Sections:", BOX_WIDTH) + "│")
    for i, section in enumerate(sections, 1):
        add_wrapped(f"{i}. {section}", "│       ")

    # Style section
    lines.append(section_header("STYLE", BOX_WIDTH))
    add_wrapped(f"Name: {style.get('name', '')}", "│  ")
    light, dark = _mode_support_labels(style, anti_patterns)
    if light or dark:
        add_wrapped(f"Mode Support: Light {light} | Dark {dark}")
    if style.get("keywords"):
        add_wrapped(f"Keywords: {style.get('keywords', '')}")
    if style.get("best_for"):
        add_wrapped(f"Best For: {style.get('best_for', '')}")
    if style.get("performance") or style.get("accessibility"):
        add_wrapped(f"Performance: {style.get('performance', '')} | Accessibility: {style.get('accessibility', '')}")

    # Colors section (extended palette with ANSI swatches)
    lines.append(section_header("COLORS", BOX_WIDTH))
    for label, key, css_var in SEMANTIC_COLOR_ENTRIES:
        hex_val = colors.get(key, "")
        if not hex_val:
            continue
        swatch = hex_to_ansi(hex_val)
        content = f"│     {swatch}{label + ':':18s} {hex_val:10s} ({css_var})"
        lines.append(ansi_ljust(content, BOX_WIDTH) + "│")
    if colors.get("notes"):
        add_wrapped(f"Notes: {colors.get('notes', '')}")

    # Typography section
    lines.append(section_header("TYPOGRAPHY", BOX_WIDTH))
    add_wrapped(f"{typography.get('heading', '')} / {typography.get('body', '')}", "│  ")
    if typography.get("mood"):
        add_wrapped(f"Mood: {typography.get('mood', '')}")
    if typography.get("best_for"):
        add_wrapped(f"Best For: {typography.get('best_for', '')}")
    if typography.get("google_fonts_url"):
        add_wrapped(f"Google Fonts: {typography.get('google_fonts_url', '')}")
    if typography.get("css_import"):
        lines.append(ansi_ljust(f"│     CSS Import: {typography.get('css_import', '')[:67]}...", BOX_WIDTH) + "│")

    # Key Effects section
    if effects:
        lines.append(section_header("KEY EFFECTS", BOX_WIDTH))
        add_wrapped(effects)

    # Motion section (GSAP skeleton, only if --motion dial was set)
    if motion_snippet:
        lines.append(section_header("MOTION", BOX_WIDTH))
        add_wrapped(f"{motion_snippet.get('Category', '')} ({motion_snippet.get('Intensity Tier', '')})", "│  ")
        add_wrapped(f"Trigger: {motion_snippet.get('Trigger', '')} | Duration: {motion_snippet.get('Duration', '')} | Easing: {motion_snippet.get('Easing', '')}")
        add_wrapped(f"GSAP: {motion_snippet.get('GSAP Snippet', '')}")
        if motion_snippet.get("Framework Notes"):
            add_wrapped(f"Framework: {motion_snippet.get('Framework Notes', '')}")

    # Anti-patterns section
    if anti_patterns:
        lines.append(section_header("AVOID", BOX_WIDTH))
        add_wrapped(anti_patterns)

    # Pre-Delivery Checklist section
    lines.append(section_header("PRE-DELIVERY CHECKLIST", BOX_WIDTH))
    checklist_items = [
        "[ ] No emojis as icons (use SVG: Heroicons/Lucide)",
        "[ ] cursor-pointer on all clickable elements",
        "[ ] Hover states with smooth transitions (150-300ms)",
        "[ ] Light mode: text contrast 4.5:1 minimum",
        "[ ] Focus states visible for keyboard nav",
        "[ ] prefers-reduced-motion respected",
        "[ ] Responsive: 375px, 768px, 1024px, 1440px"
    ]
    for item in checklist_items:
        lines.append(ansi_ljust(f"│     {item}", BOX_WIDTH) + "│")

    lines.append("└" + "─" * w + "┘")

    return "\n".join(lines)


def format_markdown(design_system: dict) -> str:
    """Format design system as markdown."""
    project = design_system.get("project_name", "PROJECT")
    pattern = design_system.get("pattern", {})
    style = design_system.get("style", {})
    colors = design_system.get("colors", {})
    typography = design_system.get("typography", {})
    effects = design_system.get("key_effects", "")
    anti_patterns = design_system.get("anti_patterns", "")
    dials = design_system.get("dials", {})
    motion_snippet = design_system.get("motion_snippet", {})

    lines = []
    lines.append(f"## Design System: {project}")
    lines.append("")

    # Design Dials section (only if at least one dial was set)
    if any(dials.get(k) is not None for k in ("variance", "motion", "density")):
        lines.append("### Design Dials")
        if dials.get("variance") is not None:
            lines.append(f"- **Variance:** {dials['variance']}/10 — {dials['variance_label']}")
        if dials.get("motion") is not None:
            lines.append(f"- **Motion:** {dials['motion']}/10 — {dials['motion_label']}")
        if dials.get("density") is not None:
            lines.append(f"- **Density:** {dials['density']}/10 — {dials['density_label']}")
        lines.append("")

    # Pattern section
    lines.append("### Pattern")
    lines.append(f"- **Name:** {pattern.get('name', '')}")
    if pattern.get('conversion'):
        lines.append(f"- **Conversion Focus:** {pattern.get('conversion', '')}")
    if pattern.get('cta_placement'):
        lines.append(f"- **CTA Placement:** {pattern.get('cta_placement', '')}")
    if pattern.get('color_strategy'):
        lines.append(f"- **Color Strategy:** {pattern.get('color_strategy', '')}")
    lines.append(f"- **Sections:** {pattern.get('sections', '')}")
    lines.append("")

    # Style section
    lines.append("### Style")
    lines.append(f"- **Name:** {style.get('name', '')}")
    light, dark = _mode_support_labels(style, anti_patterns)
    if light or dark:
        lines.append(f"- **Mode Support:** Light {light} | Dark {dark}")
    if style.get('keywords'):
        lines.append(f"- **Keywords:** {style.get('keywords', '')}")
    if style.get('best_for'):
        lines.append(f"- **Best For:** {style.get('best_for', '')}")
    if style.get('performance') or style.get('accessibility'):
        lines.append(f"- **Performance:** {style.get('performance', '')} | **Accessibility:** {style.get('accessibility', '')}")
    lines.append("")

    # Colors section (extended palette)
    lines.append("### Colors")
    lines.append("| Role | Hex | CSS Variable |")
    lines.append("|------|-----|--------------|")
    for label, key, css_var in SEMANTIC_COLOR_ENTRIES:
        hex_val = colors.get(key, "")
        if hex_val:
            lines.append(f"| {label} | `{hex_val}` | `{css_var}` |")
    if colors.get("notes"):
        lines.append(f"\n*Notes: {colors.get('notes', '')}*")
    lines.append("")

    # Typography section
    lines.append("### Typography")
    lines.append(f"- **Heading:** {typography.get('heading', '')}")
    lines.append(f"- **Body:** {typography.get('body', '')}")
    if typography.get("mood"):
        lines.append(f"- **Mood:** {typography.get('mood', '')}")
    if typography.get("best_for"):
        lines.append(f"- **Best For:** {typography.get('best_for', '')}")
    if typography.get("google_fonts_url"):
        lines.append(f"- **Google Fonts:** {typography.get('google_fonts_url', '')}")
    if typography.get("css_import"):
        lines.append(f"- **CSS Import:**")
        lines.append(f"```css")
        lines.append(f"{typography.get('css_import', '')}")
        lines.append(f"```")
    lines.append("")

    # Key Effects section
    if effects:
        lines.append("### Key Effects")
        lines.append(f"{effects}")
        lines.append("")

    # Motion section (GSAP skeleton, only if --motion dial was set)
    if motion_snippet:
        lines.append("### Motion")
        lines.append(f"**{motion_snippet.get('Category', '')}** ({motion_snippet.get('Intensity Tier', '')}) — Trigger: {motion_snippet.get('Trigger', '')} | Duration: {motion_snippet.get('Duration', '')} | Easing: `{motion_snippet.get('Easing', '')}`")
        lines.append("```js")
        lines.append(motion_snippet.get("GSAP Snippet", ""))
        lines.append("```")
        if motion_snippet.get("Framework Notes"):
            lines.append(f"*Framework notes: {motion_snippet.get('Framework Notes', '')}*")
        motion_do = motion_snippet.get("Do", "")
        motion_dont = motion_snippet.get("Don't", "")
        if motion_do:
            lines.append(f"- ✅ {motion_do}")
        if motion_dont:
            lines.append(f"- ❌ {motion_dont}")
        lines.append("")

    # Anti-patterns section
    if anti_patterns:
        lines.append("### Avoid (Anti-patterns)")
        newline_bullet = '\n- '
        lines.append(f"- {anti_patterns.replace(' + ', newline_bullet)}")
        lines.append("")

    # Pre-Delivery Checklist section
    lines.append("### Pre-Delivery Checklist")
    lines.append("- [ ] No emojis as icons (use SVG: Heroicons/Lucide)")
    lines.append("- [ ] cursor-pointer on all clickable elements")
    lines.append("- [ ] Hover states with smooth transitions (150-300ms)")
    lines.append("- [ ] Light mode: text contrast 4.5:1 minimum")
    lines.append("- [ ] Focus states visible for keyboard nav")
    lines.append("- [ ] prefers-reduced-motion respected")
    lines.append("- [ ] Responsive: 375px, 768px, 1024px, 1440px")
    lines.append("")

    return "\n".join(lines)


# ============ DESIGN TOKENS (DTCG / CSS) ============
# Token names follow SEMANTIC_COLOR_ENTRIES CSS variables so --tokens css
# and cli/assets/skills/design-system/scripts/generate-tokens.cjs agree:
# semantic.color.primary -> --color-primary.
TOKEN_SCHEMA = "https://design-tokens.org/schema.json"
_HEX6 = re.compile(r"^#[0-9A-Fa-f]{6}$")
_TW_FONT_PAIR = re.compile(r"\['([^']+)',\s*'([^']+)'\]")


def _css_font_family(font_name: str, tailwind_config: str = "") -> str:
    """CSS font-family stack using the pairing's Tailwind Config fallback when present."""
    name = (font_name or "").strip()
    if not name:
        return ""
    generic = "sans-serif"
    for listed_name, fallback in _TW_FONT_PAIR.findall(tailwind_config or ""):
        if listed_name == name and fallback:
            generic = fallback
            break
    quoted = f'"{name}"' if (" " in name or "," in name) else name
    return f"{quoted}, {generic}"


def _token_color_entries(colors: dict):
    """Yield (kebab-name, hex) for 6-digit palette roles the design system actually has."""
    for _label, key, _css_var in SEMANTIC_COLOR_ENTRIES:
        hex_val = (colors or {}).get(key, "")
        if not hex_val:
            continue
        value = str(hex_val).strip()
        if _HEX6.match(value):
            yield key.replace("_", "-"), value


def _resolve_token_reference(value, tokens):
    """Resolve DTCG `{group.token}` references the same way generate-tokens.cjs does."""
    if not isinstance(value, str) or not value.startswith("{") or not value.endswith("}"):
        return value
    node = tokens
    for key in value[1:-1].split("."):
        if not isinstance(node, dict):
            return value
        node = node.get(key)
    if isinstance(node, dict) and "$value" in node:
        return _resolve_token_reference(node["$value"], tokens)
    return value if node is None else node


def _flatten_tokens(obj, tokens, prefix=None, result=None):
    """Flatten a DTCG group into CSS custom properties (generate-tokens.cjs flattenTokens)."""
    prefix = prefix or []
    result = {} if result is None else result
    if not isinstance(obj, dict):
        return result
    for key, value in obj.items():
        if not isinstance(value, dict):
            continue
        current = prefix + [key]
        if "$value" in value:
            css_var = "--" + "-".join(current).replace(".", "-")
            result[css_var] = _resolve_token_reference(value["$value"], tokens)
        else:
            _flatten_tokens(value, tokens, current, result)
    return result


def _root_block(mapping: dict) -> str:
    body = "\n".join(f"  {name}: {value};" for name, value in mapping.items())
    return f":root {{\n{body}\n}}"


def build_design_tokens(design_system: dict) -> dict:
    """W3C DTCG document for a generated design system. Invents nothing beyond CSS generic fallbacks."""
    colors = design_system.get("colors") or {}
    typography = design_system.get("typography") or {}
    mode = design_system.get("color_mode") or "light"
    derivation = (design_system.get("source_derivations") or {}).get("color_mode")
    project = design_system.get("project_name") or "PROJECT"
    description = f"Design tokens for {project} ({mode} mode)."
    if derivation == "derived-dark":
        description += " Surface colors were derived for dark mode from the product palette."

    color_group = {}
    semantic_color = {}
    for name, hex_val in _token_color_entries(colors):
        color_group[name] = {"$value": hex_val, "$type": "color"}
        semantic_color[name] = {"$value": f"{{color.{name}}}", "$type": "color"}

    tailwind_config = typography.get("tailwind_config", "")
    font_group = {}
    semantic_font = {}
    for role in ("heading", "body"):
        stack = _css_font_family(typography.get(role, ""), tailwind_config)
        if not stack:
            continue
        font_group[role] = {"$value": stack, "$type": "fontFamily"}
        semantic_font[role] = {"$value": f"{{font.{role}}}", "$type": "fontFamily"}

    tokens = {
        "$schema": TOKEN_SCHEMA,
        "$description": description,
        "color": color_group,
        "font": font_group,
        "semantic": {},
    }
    if semantic_color:
        tokens["semantic"]["color"] = semantic_color
    if semantic_font:
        tokens["semantic"]["font"] = semantic_font

    spacing_scale = design_system.get("spacing_scale")
    if spacing_scale:
        space_group = {}
        semantic_space = {}
        for token, px_value in spacing_scale.items():
            if not px_value:
                continue
            space_group[token] = {"$value": px_value, "$type": "dimension"}
            semantic_space[token] = {"$value": f"{{space.{token}}}", "$type": "dimension"}
        if space_group:
            tokens["space"] = space_group
            tokens["semantic"]["space"] = semantic_space

    return tokens


def format_tokens_dtcg(tokens: dict) -> str:
    """Pretty-print a DTCG document as JSON."""
    return json.dumps(tokens, indent=2, ensure_ascii=False) + "\n"


def format_tokens_css(tokens: dict) -> str:
    """CSS custom properties matching generate-tokens.cjs generateCSS()."""
    primitive = _flatten_tokens(tokens.get("primitive") or {}, tokens, ["primitive"])
    semantic = _flatten_tokens(tokens.get("semantic") or {}, tokens, [])
    component = _flatten_tokens(tokens.get("component") or {}, tokens, [])
    dark_semantic = _flatten_tokens(
        (tokens.get("dark") or {}).get("semantic") or {}, tokens, []
    )
    css = (
        "/* Design Tokens - Auto-generated */\n"
        "/* Do not edit directly - modify tokens.json instead */\n"
        "\n"
        "/* === PRIMITIVES === */\n"
        f"{_root_block(primitive)}\n"
        "\n"
        "/* === SEMANTIC === */\n"
        f"{_root_block(semantic)}\n"
        "\n"
        "/* === COMPONENTS === */\n"
        f"{_root_block(component)}\n"
    )
    if dark_semantic:
        dark_body = "\n".join(
            f"  {name}: {value};" for name, value in dark_semantic.items()
        )
        css += f"\n/* === DARK MODE === */\n.dark {{\n{dark_body}\n}}\n"
    return css


# ============ ENTERPRISE 3-LAYER DTCG TOKENS ============
_SCALE_STOPS = ("50", "100", "200", "300", "400", "500", "600", "700", "800", "900", "950")
_SCALE_TARGET_LUMINANCE = (0.94, 0.86, 0.70, 0.50, 0.32, 0.18, 0.10, 0.055, 0.028, 0.015, 0.007)
_RGB_FUNC_RE = re.compile(
    r"^rgba?\(\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)"
    r"(?:\s*,\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+)))?\s*\)$",
    re.IGNORECASE,
)
_ENTERPRISE_FALLBACKS = {
    "primary": "#2563EB",
    "secondary": "#64748B",
    "accent": "#EA580C",
    "neutral": "#64748B",
    "destructive": "#DC2626",
    "success": "#16A34A",
    "warning": "#D97706",
    "info": "#0284C7",
}


def _parse_color_rgb(value, bg_rgb=(15, 23, 42)):
    """Parse #RGB, #RGBA, #RRGGBB, #RRGGBBAA, rgb(...), or rgba(...) into (r, g, b)."""
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None

    if raw.startswith("#"):
        hex_part = raw[1:]
        if not all(ch in "0123456789abcdefABCDEF" for ch in hex_part):
            return None
        if len(hex_part) == 3:
            return tuple(int(ch * 2, 16) for ch in hex_part)
        if len(hex_part) == 4:
            r, g, b, a = (int(ch * 2, 16) for ch in hex_part)
            alpha = a / 255.0
            return tuple(
                max(0, min(255, round(ch * alpha + bg_ch * (1.0 - alpha))))
                for ch, bg_ch in zip((r, g, b), bg_rgb)
            )
        if len(hex_part) == 6:
            return tuple(int(hex_part[i:i + 2], 16) for i in (0, 2, 4))
        if len(hex_part) == 8:
            r, g, b, a = (int(hex_part[i:i + 2], 16) for i in (0, 2, 4, 6))
            alpha = a / 255.0
            return tuple(
                max(0, min(255, round(ch * alpha + bg_ch * (1.0 - alpha))))
                for ch, bg_ch in zip((r, g, b), bg_rgb)
            )
        return None

    match = _RGB_FUNC_RE.match(raw)
    if not match:
        return None
    r_f, g_f, b_f, a_f = match.groups()
    r = max(0.0, min(255.0, float(r_f)))
    g = max(0.0, min(255.0, float(g_f)))
    b = max(0.0, min(255.0, float(b_f)))
    if a_f is None:
        return (round(r), round(g), round(b))
    alpha = max(0.0, min(1.0, float(a_f)))
    return tuple(
        max(0, min(255, round(ch * alpha + bg_ch * (1.0 - alpha))))
        for ch, bg_ch in zip((r, g, b), bg_rgb)
    )


def _rgb_to_hex(rgb) -> str:
    """Format an (r, g, b) tuple as uppercase #RRGGBB."""
    return "#{:02X}{:02X}{:02X}".format(
        max(0, min(255, int(round(rgb[0])))),
        max(0, min(255, int(round(rgb[1])))),
        max(0, min(255, int(round(rgb[2])))),
    )


def _rgb_relative_luminance(rgb) -> float:
    """WCAG relative luminance for an (r, g, b) integer tuple."""
    linear = []
    for channel in rgb:
        c = channel / 255.0
        linear.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _blend_rgb(rgb_a, rgb_b, weight_b: float):
    """Linear sRGB blend between rgb_a and rgb_b by weight_b in [0, 1]."""
    w = max(0.0, min(1.0, float(weight_b)))
    return tuple(
        max(0, min(255, round(a + (b - a) * w)))
        for a, b in zip(rgb_a, rgb_b)
    )


def _solve_blend_for_luminance(anchor_rgb, endpoint_rgb, target_y: float):
    """Binary search blend factor toward endpoint_rgb to hit target_y."""
    anchor_y = _rgb_relative_luminance(anchor_rgb)
    endpoint_y = _rgb_relative_luminance(endpoint_rgb)
    increasing = endpoint_y >= anchor_y
    lo, hi = 0.0, 1.0
    best_rgb = anchor_rgb
    best_diff = abs(anchor_y - target_y)
    for _ in range(20):
        mid = (lo + hi) * 0.5
        cand = _blend_rgb(anchor_rgb, endpoint_rgb, mid)
        cand_y = _rgb_relative_luminance(cand)
        diff = abs(cand_y - target_y)
        if diff < best_diff:
            best_diff = diff
            best_rgb = cand
        if increasing:
            if cand_y < target_y:
                lo = mid
            else:
                hi = mid
        else:
            if cand_y > target_y:
                lo = mid
            else:
                hi = mid
    return best_rgb


def _generate_color_scale(base_color: str, fallback: str = "#2563EB",
                          neutral: bool = False, bg_rgb=(15, 23, 42)) -> dict:
    """Generate an anchored, strictly decreasing luminance 50-950 hex scale."""
    rgb = _parse_color_rgb(base_color, bg_rgb=bg_rgb)
    if rgb is None:
        rgb = _parse_color_rgb(fallback, bg_rgb=bg_rgb) or (37, 99, 235)

    h, _base_l, base_s = colorsys.rgb_to_hls(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
    base_y = _rgb_relative_luminance(rgb)

    if neutral:
        hue = h if base_s >= 0.02 else 215.0 / 360.0
        sat = min(base_s, 0.12)
        anchor_rgb = tuple(max(0, min(255, round(c * 255))) for c in colorsys.hls_to_rgb(hue, 0.50, sat))
        anchor_idx = None
    elif 0.04 <= base_y <= 0.75:
        anchor_idx = min(
            range(2, 9),
            key=lambda idx: abs(_SCALE_TARGET_LUMINANCE[idx] - base_y),
        )
        anchor_rgb = rgb
    else:
        sat = base_s if base_s > 0.02 else 0.0
        anchor_rgb = tuple(max(0, min(255, round(c * 255))) for c in colorsys.hls_to_rgb(h, 0.50, sat))
        anchor_idx = None

    anchor_y = _rgb_relative_luminance(anchor_rgb)
    stop_rgbs = []
    for idx, target_y in enumerate(_SCALE_TARGET_LUMINANCE):
        if anchor_idx is not None and idx == anchor_idx:
            stop_rgbs.append(anchor_rgb)
        elif target_y >= anchor_y:
            stop_rgbs.append(_solve_blend_for_luminance(anchor_rgb, (255, 255, 255), target_y))
        else:
            stop_rgbs.append(_solve_blend_for_luminance(anchor_rgb, (0, 0, 0), target_y))

    # Monotonic luminance guard after 8-bit quantization
    for idx in range(1, len(stop_rgbs)):
        prev_y = _rgb_relative_luminance(stop_rgbs[idx - 1])
        curr = stop_rgbs[idx]
        if _rgb_relative_luminance(curr) >= prev_y:
            r, g, b = curr
            while _rgb_relative_luminance((r, g, b)) >= prev_y and (r > 0 or g > 0 or b > 0):
                r = max(0, r - 1)
                g = max(0, g - 1)
                b = max(0, b - 1)
            stop_rgbs[idx] = (r, g, b)

    return {stop: _rgb_to_hex(val) for stop, val in zip(_SCALE_STOPS, stop_rgbs)}


def _rgb_distance_sq(rgb_a, rgb_b) -> int:
    return sum((a - b) ** 2 for a, b in zip(rgb_a, rgb_b))


def _best_fg_ref(bg_hex: str, min_ratio: float, hex_lookup: dict,
                 high_contrast: bool = False) -> tuple:
    """Pick a primitive color reference achieving >= min_ratio over bg_hex."""
    candidates = (
        ("white", "black", "neutral.950", "neutral.50")
        if high_contrast
        else ("white", "neutral.950", "black", "neutral.50")
    )
    valid = []
    best = None
    best_cr = -1.0
    for ref in candidates:
        cand_hex = hex_lookup[ref]
        cr = _contrast_ratio(cand_hex, bg_hex) or 0.0
        if cr > best_cr:
            best_cr = cr
            best = (ref, cand_hex)
        if cr >= min_ratio:
            valid.append((ref, cand_hex, cr))
    if valid:
        # Prefer pure white/black in high-contrast, or first valid candidate
        return valid[0][0], valid[0][1]
    return best


def _resolve_brand_role(family: str, target_hex: str, bg_hexes: list,
                        scales: dict, hex_lookup: dict, min_fg_ratio: float,
                        min_bg_ratio: float = None, high_contrast: bool = False) -> dict:
    """Select base, hover, active, and foreground primitive refs satisfying WCAG."""
    scale = scales[family]
    target_rgb = _parse_color_rgb(target_hex) or _parse_color_rgb(scale["500"])
    ordered_indices = sorted(
        range(len(_SCALE_STOPS)),
        key=lambda idx: _rgb_distance_sq(_parse_color_rgb(scale[_SCALE_STOPS[idx]]), target_rgb),
    )

    chosen_idx = None
    chosen_fg = None
    for idx in ordered_indices:
        stop = _SCALE_STOPS[idx]
        stop_hex = scale[stop]
        if min_bg_ratio is not None:
            if any((_contrast_ratio(stop_hex, bg) or 0.0) < min_bg_ratio for bg in bg_hexes):
                continue
        fg_ref, fg_hex = _best_fg_ref(stop_hex, min_fg_ratio, hex_lookup, high_contrast=high_contrast)
        if (_contrast_ratio(fg_hex, stop_hex) or 0.0) >= min_fg_ratio:
            chosen_idx = idx
            chosen_fg = (fg_ref, fg_hex)
            break

    if chosen_idx is None:
        # Fallback to highest contrast stop (950 on light surfaces, 50 on dark surfaces)
        avg_bg_y = sum(_relative_luminance(bg) or 0.5 for bg in bg_hexes) / max(1, len(bg_hexes))
        fallback_indices = range(len(_SCALE_STOPS) - 1, -1, -1) if avg_bg_y >= 0.18 else range(len(_SCALE_STOPS))
        for idx in fallback_indices:
            stop_hex = scale[_SCALE_STOPS[idx]]
            fg_ref, fg_hex = _best_fg_ref(stop_hex, min_fg_ratio, hex_lookup, high_contrast=high_contrast)
            if (_contrast_ratio(fg_hex, stop_hex) or 0.0) >= min_fg_ratio:
                chosen_idx = idx
                chosen_fg = (fg_ref, fg_hex)
                break

    if chosen_idx is None:
        chosen_idx = 10 if (sum(_relative_luminance(bg) or 0.5 for bg in bg_hexes) / max(1, len(bg_hexes))) >= 0.18 else 0
        chosen_fg = _best_fg_ref(scale[_SCALE_STOPS[chosen_idx]], min_fg_ratio, hex_lookup, high_contrast=high_contrast)

    fg_ref, fg_hex = chosen_fg
    fg_is_light = (_relative_luminance(fg_hex) or 0.0) > 0.5
    step = 1 if fg_is_light else -1

    def _safe_step(offset: int) -> str:
        cand_idx = max(0, min(len(_SCALE_STOPS) - 1, chosen_idx + offset))
        cand_stop = _SCALE_STOPS[cand_idx]
        cand_hex = scale[cand_stop]
        fg_ok = (_contrast_ratio(fg_hex, cand_hex) or 0.0) >= min_fg_ratio
        bg_ok = min_bg_ratio is None or all((_contrast_ratio(cand_hex, bg) or 0.0) >= min_bg_ratio for bg in bg_hexes)
        if fg_ok and bg_ok:
            return f"{family}.{cand_stop}"
        return f"{family}.{_SCALE_STOPS[chosen_idx]}"

    return {
        "base": f"{family}.{_SCALE_STOPS[chosen_idx]}",
        "hover": _safe_step(step),
        "active": _safe_step(step * 2),
        "foreground": fg_ref,
    }


def _resolve_neutral_stop(candidates: tuple, bg_hexes: list, min_ratio: float,
                          hex_lookup: dict, fallback: str) -> str:
    """Return the first neutral/base candidate ref achieving >= min_ratio over all bg_hexes."""
    for ref in candidates:
        cand_hex = hex_lookup[ref]
        if all((_contrast_ratio(cand_hex, bg) or 0.0) >= min_ratio for bg in bg_hexes):
            return ref
    return fallback


def _resolve_ui_indicator(preferred_families: tuple, target_hex: str, bg_hexes: list,
                          scales: dict, hex_lookup: dict, min_ratio: float) -> str:
    """Resolve a focus ring or input border primitive ref achieving >= min_ratio."""
    target_rgb = _parse_color_rgb(target_hex)
    for family in preferred_families:
        scale = scales[family]
        ref_rgb = target_rgb or _parse_color_rgb(scale["500"])
        ordered = sorted(
            _SCALE_STOPS,
            key=lambda stop: _rgb_distance_sq(_parse_color_rgb(scale[stop]), ref_rgb),
        )
        for stop in ordered:
            cand_hex = scale[stop]
            if all((_contrast_ratio(cand_hex, bg) or 0.0) >= min_ratio for bg in bg_hexes):
                return f"{family}.{stop}"
    white_cr = min(_contrast_ratio("#FFFFFF", bg) or 0.0 for bg in bg_hexes)
    black_cr = min(_contrast_ratio("#000000", bg) or 0.0 for bg in bg_hexes)
    return "white" if white_cr >= black_cr else "black"


def _build_theme_semantic_colors(theme_name: str, colors: dict, scales: dict,
                                 hex_lookup: dict, base_color_mode: str) -> tuple:
    """Build WCAG-verified semantic.color map and audit stats for one theme."""
    is_hc = theme_name == "high-contrast"
    dark_polarity = theme_name == "dark" or (is_hc and base_color_mode == "dark")
    min_text = 7.0 if is_hc else 4.5
    min_ui = 4.5 if is_hc else 3.0

    if is_hc:
        if dark_polarity:
            bg_ref, card_ref, popover_ref, muted_ref = "black", "black", "black", "neutral.900"
            fg_ref = "white"
            muted_fg_candidates = ("neutral.200", "neutral.100", "neutral.50", "white")
            border_candidates = ("neutral.300", "neutral.200", "neutral.100", "neutral.50", "white")
            fg_fallback = "white"
        else:
            bg_ref, card_ref, popover_ref, muted_ref = "white", "white", "white", "neutral.100"
            fg_ref = "black"
            muted_fg_candidates = ("neutral.800", "neutral.900", "neutral.950", "black")
            border_candidates = ("neutral.700", "neutral.800", "neutral.900", "neutral.950", "black")
            fg_fallback = "black"
    elif dark_polarity:
        bg_ref, card_ref, popover_ref, muted_ref = "neutral.950", "neutral.900", "neutral.900", "neutral.800"
        fg_candidates = ("neutral.50", "white")
        bg_hex_tmp = [hex_lookup[bg_ref], hex_lookup[card_ref], hex_lookup[muted_ref]]
        fg_ref = _resolve_neutral_stop(fg_candidates, bg_hex_tmp, min_text, hex_lookup, "white")
        muted_fg_candidates = ("neutral.400", "neutral.300", "neutral.200", "neutral.100", "neutral.50", "white")
        border_candidates = ("neutral.700", "neutral.800")
        fg_fallback = "white"
    else:
        bg_ref, card_ref, popover_ref, muted_ref = "neutral.50", "white", "white", "neutral.100"
        fg_candidates = ("neutral.950", "neutral.900", "black")
        bg_hex_tmp = [hex_lookup[bg_ref], hex_lookup[card_ref], hex_lookup[muted_ref]]
        fg_ref = _resolve_neutral_stop(fg_candidates, bg_hex_tmp, min_text, hex_lookup, "black")
        muted_fg_candidates = ("neutral.500", "neutral.600", "neutral.700", "neutral.800", "neutral.900", "neutral.950", "black")
        border_candidates = ("neutral.200", "neutral.300")
        fg_fallback = "black"

    surface_hexes = [hex_lookup[bg_ref], hex_lookup[card_ref], hex_lookup[popover_ref], hex_lookup[muted_ref]]
    main_bg_hexes = [hex_lookup[bg_ref], hex_lookup[card_ref]]

    muted_fg_ref = _resolve_neutral_stop(
        muted_fg_candidates, surface_hexes, min_text, hex_lookup, fg_fallback
    )
    if is_hc:
        border_ref = _resolve_neutral_stop(border_candidates, main_bg_hexes, min_ui, hex_lookup, fg_fallback)
        input_ref = border_ref
    else:
        border_ref = border_candidates[0]
        input_candidates = (
            ("neutral.500", "neutral.400", "neutral.300", "neutral.200", "neutral.100", "neutral.50", "white")
            if dark_polarity
            else ("neutral.400", "neutral.500", "neutral.600", "neutral.700", "neutral.800", "neutral.950", "black")
        )
        input_ref = _resolve_neutral_stop(input_candidates, main_bg_hexes, min_ui, hex_lookup, fg_fallback)

    primary_bg_min = 7.0 if is_hc else 3.0
    secondary_bg_min = 4.5 if is_hc else 3.0
    destructive_bg_min = min_text  # Used as component.input.error-fg over background/card

    primary_roles = _resolve_brand_role(
        "primary", colors.get("primary") or _ENTERPRISE_FALLBACKS["primary"],
        main_bg_hexes, scales, hex_lookup, min_text, min_bg_ratio=primary_bg_min, high_contrast=is_hc,
    )
    secondary_roles = _resolve_brand_role(
        "secondary", colors.get("secondary") or _ENTERPRISE_FALLBACKS["secondary"],
        main_bg_hexes, scales, hex_lookup, min_text, min_bg_ratio=secondary_bg_min, high_contrast=is_hc,
    )
    accent_roles = _resolve_brand_role(
        "accent", colors.get("accent") or _ENTERPRISE_FALLBACKS["accent"],
        main_bg_hexes, scales, hex_lookup, min_text, min_bg_ratio=secondary_bg_min, high_contrast=is_hc,
    )
    destructive_roles = _resolve_brand_role(
        "destructive", colors.get("destructive") or _ENTERPRISE_FALLBACKS["destructive"],
        main_bg_hexes, scales, hex_lookup, min_text, min_bg_ratio=destructive_bg_min, high_contrast=is_hc,
    )
    success_roles = _resolve_brand_role(
        "success", _ENTERPRISE_FALLBACKS["success"],
        main_bg_hexes, scales, hex_lookup, min_text, min_bg_ratio=secondary_bg_min, high_contrast=is_hc,
    )
    warning_roles = _resolve_brand_role(
        "warning", _ENTERPRISE_FALLBACKS["warning"],
        main_bg_hexes, scales, hex_lookup, min_text, min_bg_ratio=secondary_bg_min, high_contrast=is_hc,
    )
    info_roles = _resolve_brand_role(
        "info", _ENTERPRISE_FALLBACKS["info"],
        main_bg_hexes, scales, hex_lookup, min_text, min_bg_ratio=secondary_bg_min, high_contrast=is_hc,
    )

    ring_ref = _resolve_ui_indicator(
        ("primary", "info", "neutral"),
        colors.get("ring") or hex_lookup[primary_roles["base"]],
        main_bg_hexes, scales, hex_lookup, min_ui,
    )

    role_refs = {
        "background": bg_ref,
        "foreground": fg_ref,
        "card": card_ref,
        "card-foreground": fg_ref,
        "popover": popover_ref,
        "popover-foreground": fg_ref,
        "muted": muted_ref,
        "muted-foreground": muted_fg_ref,
        "primary": primary_roles["base"],
        "primary-hover": primary_roles["hover"],
        "primary-active": primary_roles["active"],
        "primary-foreground": primary_roles["foreground"],
        "secondary": secondary_roles["base"],
        "secondary-hover": secondary_roles["hover"],
        "secondary-foreground": secondary_roles["foreground"],
        "accent": accent_roles["base"],
        "accent-hover": accent_roles["hover"],
        "accent-foreground": accent_roles["foreground"],
        "destructive": destructive_roles["base"],
        "destructive-hover": destructive_roles["hover"],
        "destructive-foreground": destructive_roles["foreground"],
        "success": success_roles["base"],
        "success-foreground": success_roles["foreground"],
        "warning": warning_roles["base"],
        "warning-foreground": warning_roles["foreground"],
        "info": info_roles["base"],
        "info-foreground": info_roles["foreground"],
        "border": border_ref,
        "input": input_ref,
        "ring": ring_ref,
    }

    text_pairs = (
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
    ui_pairs = [
        ("ring", "background"),
        ("ring", "card"),
        ("input", "background"),
        ("input", "card"),
        ("primary", "background"),
        ("primary", "card"),
    ]
    if is_hc:
        ui_pairs.extend([("border", "background"), ("border", "card")])

    min_verified_text = min(
        _contrast_ratio(hex_lookup[role_refs[fg]], hex_lookup[role_refs[bg]]) or 0.0
        for fg, bg in text_pairs
    )
    min_verified_ui = min(
        _contrast_ratio(hex_lookup[role_refs[fg]], hex_lookup[role_refs[bg]]) or 0.0
        for fg, bg in ui_pairs
    )

    dtcg_color_map = {
        role: {"$value": f"{{primitive.color.{ref}}}", "$type": "color"}
        for role, ref in role_refs.items()
    }
    audit = {
        "target": "AAA" if is_hc else "AA",
        "normalTextMin": min_text,
        "uiMin": min_ui,
        "verifiedMinText": round(min_verified_text, 2),
        "verifiedMinUi": round(min_verified_ui, 2),
    }
    return dtcg_color_map, audit


def build_enterprise_tokens(design_system: dict, query: str = None) -> dict:
    """Build a 3-layer W3C DTCG enterprise token document with WCAG-verified themes."""
    colors = design_system.get("colors") or {}
    typography = design_system.get("typography") or {}
    style = design_system.get("style") or {}
    dials = design_system.get("dials") or {}
    source_identities = design_system.get("source_identities") or {}
    derivation = (design_system.get("source_derivations") or {}).get("color_mode")
    mode = design_system.get("color_mode") or "light"
    if mode not in ("light", "dark"):
        mode = "light"
    project = design_system.get("project_name") or "PROJECT"

    bg_rgb = _parse_color_rgb(colors.get("background")) or (
        (15, 23, 42) if mode == "dark" else (248, 250, 252)
    )
    neutral_seed = colors.get("foreground") or colors.get("background") or _ENTERPRISE_FALLBACKS["neutral"]
    scales = {
        "primary": _generate_color_scale(colors.get("primary"), _ENTERPRISE_FALLBACKS["primary"], bg_rgb=bg_rgb),
        "secondary": _generate_color_scale(colors.get("secondary"), _ENTERPRISE_FALLBACKS["secondary"], bg_rgb=bg_rgb),
        "accent": _generate_color_scale(colors.get("accent"), _ENTERPRISE_FALLBACKS["accent"], bg_rgb=bg_rgb),
        "neutral": _generate_color_scale(neutral_seed, _ENTERPRISE_FALLBACKS["neutral"], neutral=True, bg_rgb=bg_rgb),
        "destructive": _generate_color_scale(colors.get("destructive"), _ENTERPRISE_FALLBACKS["destructive"], bg_rgb=bg_rgb),
        "success": _generate_color_scale(_ENTERPRISE_FALLBACKS["success"], _ENTERPRISE_FALLBACKS["success"], bg_rgb=bg_rgb),
        "warning": _generate_color_scale(_ENTERPRISE_FALLBACKS["warning"], _ENTERPRISE_FALLBACKS["warning"], bg_rgb=bg_rgb),
        "info": _generate_color_scale(_ENTERPRISE_FALLBACKS["info"], _ENTERPRISE_FALLBACKS["info"], bg_rgb=bg_rgb),
    }

    hex_lookup = {"white": "#FFFFFF", "black": "#000000"}
    primitive_color = {}
    for family, scale in scales.items():
        primitive_color[family] = {
            stop: {"$value": hex_val, "$type": "color"}
            for stop, hex_val in scale.items()
        }
        for stop, hex_val in scale.items():
            hex_lookup[f"{family}.{stop}"] = hex_val
    primitive_color["white"] = {"$value": "#FFFFFF", "$type": "color"}
    primitive_color["black"] = {"$value": "#000000", "$type": "color"}

    default_spacing = DIAL_TIERS["density"][1][2]["spacing"]
    spacing_source = design_system.get("spacing_scale") or default_spacing
    primitive_spacing = {"0": {"$value": "0", "$type": "dimension"}}
    for key in ("xs", "sm", "md", "lg", "xl", "2xl", "3xl"):
        px_val = spacing_source.get(key) or default_spacing[key]
        primitive_spacing[key] = {"$value": px_val, "$type": "dimension"}

    tailwind_config = typography.get("tailwind_config", "")
    heading_font = _css_font_family(typography.get("heading", ""), tailwind_config) or '"Inter", sans-serif'
    body_font = _css_font_family(typography.get("body", ""), tailwind_config) or '"Inter", sans-serif'

    primitive = {
        "color": primitive_color,
        "spacing": primitive_spacing,
        "fontSize": {
            "xs": {"$value": "0.75rem", "$type": "dimension"},
            "sm": {"$value": "0.875rem", "$type": "dimension"},
            "base": {"$value": "1rem", "$type": "dimension"},
            "lg": {"$value": "1.125rem", "$type": "dimension"},
            "xl": {"$value": "1.25rem", "$type": "dimension"},
            "2xl": {"$value": "1.5rem", "$type": "dimension"},
            "3xl": {"$value": "1.875rem", "$type": "dimension"},
            "4xl": {"$value": "2.25rem", "$type": "dimension"},
            "5xl": {"$value": "3rem", "$type": "dimension"},
        },
        "fontFamily": {
            "heading": {"$value": heading_font, "$type": "fontFamily"},
            "body": {"$value": body_font, "$type": "fontFamily"},
            "mono": {"$value": '"JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace', "$type": "fontFamily"},
        },
        "radius": {
            "none": {"$value": "0", "$type": "dimension"},
            "sm": {"$value": "0.125rem", "$type": "dimension"},
            "default": {"$value": "0.25rem", "$type": "dimension"},
            "md": {"$value": "0.375rem", "$type": "dimension"},
            "lg": {"$value": "0.5rem", "$type": "dimension"},
            "xl": {"$value": "0.75rem", "$type": "dimension"},
            "2xl": {"$value": "1rem", "$type": "dimension"},
            "full": {"$value": "9999px", "$type": "dimension"},
        },
        "shadow": {
            "none": {"$value": "none", "$type": "shadow"},
            "sm": {"$value": "0 1px 2px 0 rgb(0 0 0 / 0.05)", "$type": "shadow"},
            "default": {"$value": "0 1px 3px 0 rgb(0 0 0 / 0.1), 0 1px 2px -1px rgb(0 0 0 / 0.1)", "$type": "shadow"},
            "md": {"$value": "0 4px 6px -1px rgb(0 0 0 / 0.1), 0 2px 4px -2px rgb(0 0 0 / 0.1)", "$type": "shadow"},
            "lg": {"$value": "0 10px 15px -3px rgb(0 0 0 / 0.1), 0 4px 6px -4px rgb(0 0 0 / 0.1)", "$type": "shadow"},
            "xl": {"$value": "0 20px 25px -5px rgb(0 0 0 / 0.1), 0 8px 10px -6px rgb(0 0 0 / 0.1)", "$type": "shadow"},
        },
        "duration": {
            "fast": {"$value": "150ms", "$type": "duration"},
            "normal": {"$value": "200ms", "$type": "duration"},
            "slow": {"$value": "300ms", "$type": "duration"},
            "slower": {"$value": "500ms", "$type": "duration"},
        },
        "zIndex": {
            "base": {"$value": 0, "$type": "number"},
            "dropdown": {"$value": 1000, "$type": "number"},
            "sticky": {"$value": 1100, "$type": "number"},
            "overlay": {"$value": 1150, "$type": "number"},
            "modal": {"$value": 1200, "$type": "number"},
            "popover": {"$value": 1300, "$type": "number"},
            "tooltip": {"$value": 1400, "$type": "number"},
        },
        "breakpoint": {
            "sm": {"$value": "640px", "$type": "dimension"},
            "md": {"$value": "768px", "$type": "dimension"},
            "lg": {"$value": "1024px", "$type": "dimension"},
            "xl": {"$value": "1280px", "$type": "dimension"},
            "2xl": {"$value": "1440px", "$type": "dimension"},
        },
    }

    themes = {}
    wcag_audit = {}
    theme_descriptions = {
        "light": "WCAG AA light theme semantic colors (>= 4.5:1 text, >= 3.0:1 UI).",
        "dark": "WCAG AA dark theme semantic colors (>= 4.5:1 text, >= 3.0:1 UI).",
        "high-contrast": "WCAG AAA high-contrast theme semantic colors (>= 7.0:1 text, >= 4.5:1 UI/borders).",
    }
    for theme_name in ("light", "dark", "high-contrast"):
        theme_colors, audit = _build_theme_semantic_colors(
            theme_name, colors, scales, hex_lookup, mode
        )
        themes[theme_name] = {
            "$description": theme_descriptions[theme_name],
            "semantic": {"color": theme_colors},
        }
        wcag_audit[theme_name] = audit

    active_semantic_color = {
        role: dict(token_obj)
        for role, token_obj in themes[mode]["semantic"]["color"].items()
    }

    semantic = {
        "color": active_semantic_color,
        "spacing": {
            "component-sm": {"$value": "{primitive.spacing.sm}", "$type": "dimension"},
            "component": {"$value": "{primitive.spacing.md}", "$type": "dimension"},
            "component-lg": {"$value": "{primitive.spacing.lg}", "$type": "dimension"},
            "section-sm": {"$value": "{primitive.spacing.xl}", "$type": "dimension"},
            "section": {"$value": "{primitive.spacing.2xl}", "$type": "dimension"},
            "section-lg": {"$value": "{primitive.spacing.3xl}", "$type": "dimension"},
        },
        "typography": {
            "font-heading": {"$value": "{primitive.fontFamily.heading}", "$type": "fontFamily"},
            "font-body": {"$value": "{primitive.fontFamily.body}", "$type": "fontFamily"},
            "font-mono": {"$value": "{primitive.fontFamily.mono}", "$type": "fontFamily"},
            "heading-xl": {"$value": "{primitive.fontSize.4xl}", "$type": "dimension"},
            "heading-lg": {"$value": "{primitive.fontSize.3xl}", "$type": "dimension"},
            "heading": {"$value": "{primitive.fontSize.2xl}", "$type": "dimension"},
            "body-lg": {"$value": "{primitive.fontSize.lg}", "$type": "dimension"},
            "body": {"$value": "{primitive.fontSize.base}", "$type": "dimension"},
            "body-sm": {"$value": "{primitive.fontSize.sm}", "$type": "dimension"},
            "caption": {"$value": "{primitive.fontSize.xs}", "$type": "dimension"},
        },
        "radius": {
            "control": {"$value": "{primitive.radius.md}", "$type": "dimension"},
            "surface": {"$value": "{primitive.radius.lg}", "$type": "dimension"},
            "pill": {"$value": "{primitive.radius.full}", "$type": "dimension"},
        },
        "shadow": {
            "surface": {"$value": "{primitive.shadow.default}", "$type": "shadow"},
            "surface-hover": {"$value": "{primitive.shadow.md}", "$type": "shadow"},
            "overlay": {"$value": "{primitive.shadow.lg}", "$type": "shadow"},
        },
        "duration": {
            "interactive": {"$value": "{primitive.duration.fast}", "$type": "duration"},
            "transition": {"$value": "{primitive.duration.normal}", "$type": "duration"},
            "modal": {"$value": "{primitive.duration.slow}", "$type": "duration"},
        },
        "zIndex": {
            "dropdown": {"$value": "{primitive.zIndex.dropdown}", "$type": "number"},
            "modal": {"$value": "{primitive.zIndex.modal}", "$type": "number"},
            "tooltip": {"$value": "{primitive.zIndex.tooltip}", "$type": "number"},
        },
    }

    component = {
        "button": {
            "bg": {"$value": "{semantic.color.primary}", "$type": "color"},
            "fg": {"$value": "{semantic.color.primary-foreground}", "$type": "color"},
            "hover-bg": {"$value": "{semantic.color.primary-hover}", "$type": "color"},
            "active-bg": {"$value": "{semantic.color.primary-active}", "$type": "color"},
            "secondary-bg": {"$value": "{semantic.color.secondary}", "$type": "color"},
            "secondary-fg": {"$value": "{semantic.color.secondary-foreground}", "$type": "color"},
            "secondary-hover-bg": {"$value": "{semantic.color.secondary-hover}", "$type": "color"},
            "destructive-bg": {"$value": "{semantic.color.destructive}", "$type": "color"},
            "destructive-fg": {"$value": "{semantic.color.destructive-foreground}", "$type": "color"},
            "destructive-hover-bg": {"$value": "{semantic.color.destructive-hover}", "$type": "color"},
            "outline-border": {"$value": "{semantic.color.border}", "$type": "color"},
            "outline-fg": {"$value": "{semantic.color.foreground}", "$type": "color"},
            "focus-ring": {"$value": "{semantic.color.ring}", "$type": "color"},
            "padding-x": {"$value": "{semantic.spacing.component}", "$type": "dimension"},
            "padding-y": {"$value": "{semantic.spacing.component-sm}", "$type": "dimension"},
            "radius": {"$value": "{semantic.radius.control}", "$type": "dimension"},
            "font-size": {"$value": "{semantic.typography.body-sm}", "$type": "dimension"},
            "font-family": {"$value": "{semantic.typography.font-body}", "$type": "fontFamily"},
            "duration": {"$value": "{semantic.duration.interactive}", "$type": "duration"},
        },
        "input": {
            "bg": {"$value": "{semantic.color.background}", "$type": "color"},
            "fg": {"$value": "{semantic.color.foreground}", "$type": "color"},
            "border": {"$value": "{semantic.color.input}", "$type": "color"},
            "placeholder": {"$value": "{semantic.color.muted-foreground}", "$type": "color"},
            "focus-ring": {"$value": "{semantic.color.ring}", "$type": "color"},
            "error-border": {"$value": "{semantic.color.destructive}", "$type": "color"},
            "error-fg": {"$value": "{semantic.color.destructive}", "$type": "color"},
            "disabled-bg": {"$value": "{semantic.color.muted}", "$type": "color"},
            "disabled-fg": {"$value": "{semantic.color.muted-foreground}", "$type": "color"},
            "padding-x": {"$value": "{semantic.spacing.component}", "$type": "dimension"},
            "padding-y": {"$value": "{semantic.spacing.component-sm}", "$type": "dimension"},
            "radius": {"$value": "{semantic.radius.control}", "$type": "dimension"},
            "font-size": {"$value": "{semantic.typography.body-sm}", "$type": "dimension"},
            "font-family": {"$value": "{semantic.typography.font-body}", "$type": "fontFamily"},
        },
        "card": {
            "bg": {"$value": "{semantic.color.card}", "$type": "color"},
            "fg": {"$value": "{semantic.color.card-foreground}", "$type": "color"},
            "border": {"$value": "{semantic.color.border}", "$type": "color"},
            "shadow": {"$value": "{semantic.shadow.surface}", "$type": "shadow"},
            "hover-shadow": {"$value": "{semantic.shadow.surface-hover}", "$type": "shadow"},
            "padding": {"$value": "{semantic.spacing.component-lg}", "$type": "dimension"},
            "gap": {"$value": "{semantic.spacing.component}", "$type": "dimension"},
            "radius": {"$value": "{semantic.radius.surface}", "$type": "dimension"},
        },
        "badge": {
            "bg": {"$value": "{semantic.color.primary}", "$type": "color"},
            "fg": {"$value": "{semantic.color.primary-foreground}", "$type": "color"},
            "secondary-bg": {"$value": "{semantic.color.secondary}", "$type": "color"},
            "secondary-fg": {"$value": "{semantic.color.secondary-foreground}", "$type": "color"},
            "accent-bg": {"$value": "{semantic.color.accent}", "$type": "color"},
            "accent-fg": {"$value": "{semantic.color.accent-foreground}", "$type": "color"},
            "destructive-bg": {"$value": "{semantic.color.destructive}", "$type": "color"},
            "destructive-fg": {"$value": "{semantic.color.destructive-foreground}", "$type": "color"},
            "success-bg": {"$value": "{semantic.color.success}", "$type": "color"},
            "success-fg": {"$value": "{semantic.color.success-foreground}", "$type": "color"},
            "warning-bg": {"$value": "{semantic.color.warning}", "$type": "color"},
            "warning-fg": {"$value": "{semantic.color.warning-foreground}", "$type": "color"},
            "info-bg": {"$value": "{semantic.color.info}", "$type": "color"},
            "info-fg": {"$value": "{semantic.color.info-foreground}", "$type": "color"},
            "outline-border": {"$value": "{semantic.color.border}", "$type": "color"},
            "outline-fg": {"$value": "{semantic.color.foreground}", "$type": "color"},
            "padding-x": {"$value": "{semantic.spacing.component-sm}", "$type": "dimension"},
            "padding-y": {"$value": "{primitive.spacing.xs}", "$type": "dimension"},
            "radius": {"$value": "{semantic.radius.pill}", "$type": "dimension"},
            "font-size": {"$value": "{semantic.typography.caption}", "$type": "dimension"},
        },
        "modal": {
            "bg": {"$value": "{semantic.color.card}", "$type": "color"},
            "fg": {"$value": "{semantic.color.card-foreground}", "$type": "color"},
            "border": {"$value": "{semantic.color.border}", "$type": "color"},
            "shadow": {"$value": "{semantic.shadow.overlay}", "$type": "shadow"},
            "padding": {"$value": "{semantic.spacing.component-lg}", "$type": "dimension"},
            "radius": {"$value": "{semantic.radius.surface}", "$type": "dimension"},
            "z-index": {"$value": "{semantic.zIndex.modal}", "$type": "number"},
            "duration": {"$value": "{semantic.duration.modal}", "$type": "duration"},
        },
    }

    description = f"Enterprise 3-layer W3C DTCG design tokens for {project} ({mode} mode)."
    if derivation == "derived-dark":
        description += " Surface colors were derived for dark mode from the product palette."

    return {
        "$schema": TOKEN_SCHEMA,
        "$description": description,
        "$extensions": {
            "uupm": {
                "format": "enterprise",
                "version": "1.0.0",
                "layers": ["primitive", "semantic", "component"],
                "query": query or "",
                "project": project,
                "category": design_system.get("category", "General"),
                "colorMode": mode,
                "style": {
                    "id": style.get("id", ""),
                    "name": style.get("name", ""),
                },
                "palette": {
                    "source": source_identities.get("color"),
                    "derivation": derivation or "native",
                },
                "typography": {
                    "heading": typography.get("heading", ""),
                    "body": typography.get("body", ""),
                    "googleFontsUrl": typography.get("google_fonts_url", ""),
                },
                "dials": {
                    "variance": dials.get("variance"),
                    "motion": dials.get("motion"),
                    "density": dials.get("density"),
                    "densityLabel": dials.get("density_label") or "Standard",
                },
                "wcag": wcag_audit,
            }
        },
        "primitive": primitive,
        "semantic": semantic,
        "component": component,
        "themes": themes,
    }


# ============ MAIN ENTRY POINT ============
def generate_design_system(query: str, project_name: str = None, output_format: str = "ascii",
                           persist: bool = False, page: str = None, output_dir: str = None,
                           variance: int = None, motion: int = None, density: int = None,
                           force: bool = False, preview: bool = False,
                           token_format: str = None, lang: str = None,
                           direction: str = None) -> dict:
    """
    Main entry point for design system generation.

    Args:
        query: Search query (e.g., "SaaS dashboard", "e-commerce luxury")
        project_name: Optional project name for output header
        output_format: "ascii" (default) or "markdown"
        persist: If True, save design system to design-system/ folder
        page: Optional page name for page-specific override file
        output_dir: Optional output directory (defaults to current working directory)
        variance: Optional 1-10 DESIGN_VARIANCE dial (1=centered/minimal, 10=bold/asymmetric)
        motion: Optional 1-10 MOTION_INTENSITY dial, pulls a matching GSAP snippet from motion.csv
        density: Optional 1-10 VISUAL_DENSITY dial, overrides the spacing scale (1=spacious, 10=dense)
        force: If True, overwrite an existing MASTER.md; otherwise persistence
               is skipped (with a status message) when one already exists
        preview: If True, write a self-contained preview.html of this system
        lang: Optional preview language tag (for example, "ar" or "he")
        direction: Optional preview text direction ("ltr" or "rtl")
        token_format: Optional "dtcg", "css", or "enterprise". When set, "text"
               is the token document and persist writes tokens.json (and
               tokens.css for css) next to MASTER.md. Tokens are master-level
               only; --page does not emit page-specific token files.

    Returns:
        dict with keys: "text" (formatted design system or token string),
        "design_system" (raw dict, useful for --json callers), "tokens"
        (DTCG dict when token_format is set), "persistence" (result of
        persist_design_system(), or None if persist=False), and "preview"
        (result of write_preview_html(), or None if preview=False)
    """
    generator = DesignSystemGenerator()
    design_system = generator.generate(
        query, project_name, variance=variance, motion=motion, density=density,
        lang=lang, direction=direction,
    )

    if token_format == "enterprise":
        tokens = build_enterprise_tokens(design_system, query=query)
    elif token_format:
        tokens = build_design_tokens(design_system)
    else:
        tokens = None

    persistence_result = None
    if persist:
        persistence_result = persist_design_system(
            design_system, page, output_dir, query, force=force,
            token_format=token_format, tokens=tokens,
        )

    preview_result = None
    if preview:
        from preview import write_preview_html
        preview_result = write_preview_html(
            design_system, persist=persist, output_dir=output_dir, force=force
        )

    if token_format == "css":
        text = format_tokens_css(tokens)
    elif token_format in ("dtcg", "enterprise"):
        text = format_tokens_dtcg(tokens)
    elif output_format == "markdown":
        text = format_markdown(design_system)
    else:
        text = format_ascii_box(design_system)

    return {
        "text": text,
        "design_system": design_system,
        "persistence": persistence_result,
        "preview": preview_result,
        "tokens": tokens,
    }


# ============ PERSISTENCE FUNCTIONS ============
def safe_slug(name, fallback: str = "default") -> str:
    """Slugify a name into a single safe path segment.

    Only [a-z0-9_-] survives; every other character (including '/', '\\' and
    '.') collapses into '-'. This makes path traversal via project/page names
    (e.g. "../../etc") impossible — the slug can never leave its parent dir.
    """
    slug = re.sub(r'[^a-z0-9_-]+', '-', str(name).lower()).strip('-')
    return slug or fallback


def _write_persisted_file(path: Path, content: str, force: bool) -> None:
    """Write fully to a temp file, then publish atomically."""
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(
                mode='w', encoding='utf-8', dir=path.parent,
                prefix=f".{path.name}.", suffix=".tmp", delete=False) as handle:
            temp_name = handle.name
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if force:
            os.replace(temp_name, path)
            temp_name = None
        else:
            # A same-filesystem hard link atomically publishes only if the
            # destination is absent. Losing writers get FileExistsError.
            os.link(temp_name, path)
    finally:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)


def persist_design_system(design_system: dict, page: str = None, output_dir: str = None,
                           page_query: str = None, force: bool = False,
                           token_format: str = None, tokens: dict = None) -> dict:
    """
    Persist design system to design-system/<project>/ folder using Master + Overrides pattern.

    Args:
        design_system: The generated design system dictionary
        page: Optional page name for page-specific override file
        output_dir: Optional output directory (defaults to current working directory)
        page_query: Optional query string for intelligent page override generation
        force: If True, overwrite an existing MASTER.md. If False (default) and
               MASTER.md already exists, persistence is skipped so prior design
               decisions aren't silently discarded.
        token_format: Optional "dtcg", "css", or "enterprise". When set, also
               write tokens.json next to MASTER.md (and tokens.css when css).
               Token files are master-level only; --page does not emit
               page-specific tokens.
        tokens: Optional pre-built DTCG dict; built from design_system when omitted.

    Returns:
        dict with created file paths and status. status is "skipped_exists" if
        no files were written because they already existed and force was not set.
    """
    base_dir = Path(output_dir) if output_dir else Path.cwd()

    # Use project name for project-specific folder. Coalesce falsy values
    # (missing key, explicit None, or "") so the .lower() below can't crash.
    project_name = design_system.get("project_name") or "default"
    project_slug = safe_slug(project_name)

    design_system_dir = base_dir / "design-system" / project_slug
    pages_dir = design_system_dir / "pages"

    master_file = design_system_dir / "MASTER.md"

    created_files = []

    # Create directories
    design_system_dir.mkdir(parents=True, exist_ok=True)
    pages_dir.mkdir(parents=True, exist_ok=True)

    # Exclusive creation makes the default no-overwrite contract safe when
    # multiple agents persist the same project concurrently.
    master_content = format_master_md(design_system, token_format=token_format)
    try:
        _write_persisted_file(master_file, master_content, force)
        created_files.append(str(master_file))
    except FileExistsError:
        pass

    if token_format:
        if tokens is not None:
            token_doc = tokens
        elif token_format == "enterprise":
            token_doc = build_enterprise_tokens(design_system, query=page_query)
        else:
            token_doc = build_design_tokens(design_system)
        json_path = design_system_dir / "tokens.json"
        try:
            _write_persisted_file(json_path, format_tokens_dtcg(token_doc), force)
            created_files.append(str(json_path))
        except FileExistsError:
            pass
        if token_format == "css":
            css_path = design_system_dir / "tokens.css"
            try:
                _write_persisted_file(css_path, format_tokens_css(token_doc), force)
                created_files.append(str(css_path))
            except FileExistsError:
                pass

    # If page is specified, create page override file with intelligent content
    if page:
        page_file = pages_dir / f"{safe_slug(page, 'page')}.md"
        page_content = format_page_override_md(design_system, page, page_query)
        try:
            _write_persisted_file(page_file, page_content, force)
            created_files.append(str(page_file))
        except FileExistsError:
            pass

    if not created_files:
        existing = master_file if master_file.exists() else design_system_dir
        return {
            "status": "skipped_exists",
            "design_system_dir": str(design_system_dir),
            "master_file": str(master_file),
            "created_files": [],
            "message": (
                f"{existing} already exists and was not modified. "
                "Read it first to check for prior design decisions, then "
                "re-run with force=True / --force to overwrite."
            ),
        }

    return {
        "status": "success",
        "design_system_dir": str(design_system_dir),
        "master_file": str(master_file),
        "created_files": created_files
    }


def format_master_md(design_system: dict, token_format: str = None) -> str:
    """Format design system as MASTER.md with hierarchical override logic."""
    project = design_system.get("project_name", "PROJECT")
    pattern = design_system.get("pattern", {})
    style = design_system.get("style", {})
    colors = design_system.get("colors", {})
    typography = design_system.get("typography", {})
    effects = design_system.get("key_effects", "")
    anti_patterns = design_system.get("anti_patterns", "")
    dials = design_system.get("dials", {})
    motion_snippet = design_system.get("motion_snippet", {})
    spacing_scale = design_system.get("spacing_scale")

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    lines = []

    # Logic header
    lines.append("# Design System Master File")
    lines.append("")
    lines.append("> **LOGIC:** When building a specific page, first check `design-system/pages/[page-name].md`.")
    lines.append("> If that file exists, its rules **override** this Master file.")
    lines.append("> If not, strictly follow the rules below.")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(f"**Project:** {project}")
    lines.append(f"**Generated:** {timestamp}")
    lines.append(f"**Category:** {design_system.get('category', 'General')}")
    if token_format:
        if token_format == "enterprise":
            lines.append("**Token files:** `tokens.json` (W3C DTCG 3-layer enterprise JSON with light/dark/high-contrast themes).")
        else:
            lines.append("**Token files:** `tokens.json` (W3C Design Tokens Community Group JSON).")
        if token_format == "css":
            lines.append("**CSS variables:** `tokens.css` (`:root` custom properties).")
        lines.append("Token files are master-level only; `--page` overrides do not emit tokens.")
    if any(dials.get(k) is not None for k in ("variance", "motion", "density")):
        dial_parts = []
        if dials.get("variance") is not None:
            dial_parts.append(f"Variance {dials['variance']}/10 ({dials['variance_label']})")
        if dials.get("motion") is not None:
            dial_parts.append(f"Motion {dials['motion']}/10 ({dials['motion_label']})")
        if dials.get("density") is not None:
            dial_parts.append(f"Density {dials['density']}/10 ({dials['density_label']})")
        lines.append(f"**Design Dials:** {' | '.join(dial_parts)}")
    lines.append("")
    lines.append("---")
    lines.append("")
    
    # Global Rules section
    lines.append("## Global Rules")
    lines.append("")
    
    # Color Palette
    lines.append("### Color Palette")
    lines.append("")
    lines.append("| Role | Hex | CSS Variable |")
    lines.append("|------|-----|--------------|")
    for label, key, css_var in SEMANTIC_COLOR_ENTRIES:
        hex_val = colors.get(key, "")
        if hex_val:
            lines.append(f"| {label} | `{hex_val}` | `{css_var}` |")
    lines.append("")
    if colors.get("notes"):
        lines.append(f"**Color Notes:** {colors.get('notes', '')}")
        lines.append("")
    
    # Typography
    lines.append("### Typography")
    lines.append("")
    lines.append(f"- **Heading Font:** {typography.get('heading', 'Inter')}")
    lines.append(f"- **Body Font:** {typography.get('body', 'Inter')}")
    if typography.get("mood"):
        lines.append(f"- **Mood:** {typography.get('mood', '')}")
    if typography.get("google_fonts_url"):
        lines.append(f"- **Google Fonts:** [{typography.get('heading', '')} + {typography.get('body', '')}]({typography.get('google_fonts_url', '')})")
    lines.append("")
    if typography.get("css_import"):
        lines.append("**CSS Import:**")
        lines.append("```css")
        lines.append(typography.get("css_import", ""))
        lines.append("```")
        lines.append("")
    
    # Spacing Variables (overridden by the VISUAL_DENSITY dial when set)
    default_spacing = DIAL_TIERS["density"][1][2]["spacing"]  # mid-tier = the historical defaults
    scale = spacing_scale or default_spacing
    spacing_usage = {
        "xs": "Tight gaps", "sm": "Icon gaps, inline spacing", "md": "Standard padding",
        "lg": "Section padding", "xl": "Large gaps", "2xl": "Section margins", "3xl": "Hero padding",
    }
    lines.append("### Spacing Variables")
    lines.append("")
    if spacing_scale:
        lines.append(f"*Density: {dials.get('density')}/10 — {dials.get('density_label')}*")
        lines.append("")
    lines.append("| Token | Value | Usage |")
    lines.append("|-------|-------|-------|")
    for token in ("xs", "sm", "md", "lg", "xl", "2xl", "3xl"):
        px_value = scale[token]
        rem_value = f"{int(px_value.rstrip('px')) / 16:g}rem"
        lines.append(f"| `--space-{token}` | `{px_value}` / `{rem_value}` | {spacing_usage[token]} |")
    lines.append("")
    
    # Shadow Depths
    lines.append("### Shadow Depths")
    lines.append("")
    lines.append("| Level | Value | Usage |")
    lines.append("|-------|-------|-------|")
    lines.append("| `--shadow-sm` | `0 1px 2px rgba(0,0,0,0.05)` | Subtle lift |")
    lines.append("| `--shadow-md` | `0 4px 6px rgba(0,0,0,0.1)` | Cards, buttons |")
    lines.append("| `--shadow-lg` | `0 10px 15px rgba(0,0,0,0.1)` | Modals, dropdowns |")
    lines.append("| `--shadow-xl` | `0 20px 25px rgba(0,0,0,0.15)` | Hero images, featured cards |")
    lines.append("")
    
    # Component Specs section
    lines.append("---")
    lines.append("")
    lines.append("## Component Specs")
    lines.append("")
    
    # Buttons
    lines.append("### Buttons")
    lines.append("")
    lines.append("```css")
    lines.append("/* Primary Button */")
    lines.append(".btn-primary {")
    lines.append(f"  background: {colors.get('cta', '#F97316')};")
    lines.append(f"  color: {colors.get('on_cta') or 'white'};")
    lines.append("  padding: 12px 24px;")
    lines.append("  border-radius: 8px;")
    lines.append("  font-weight: 600;")
    lines.append("  transition: all 200ms ease;")
    lines.append("  cursor: pointer;")
    lines.append("}")
    lines.append("")
    lines.append(".btn-primary:hover {")
    lines.append("  opacity: 0.9;")
    lines.append("  transform: translateY(-1px);")
    lines.append("}")
    lines.append("")
    lines.append("/* Secondary Button */")
    lines.append(".btn-secondary {")
    lines.append(f"  background: transparent;")
    lines.append(f"  color: {_button_outline_text_color(colors)};")
    lines.append(f"  border: 2px solid {colors.get('primary', '#2563EB')};")
    lines.append("  padding: 12px 24px;")
    lines.append("  border-radius: 8px;")
    lines.append("  font-weight: 600;")
    lines.append("  transition: all 200ms ease;")
    lines.append("  cursor: pointer;")
    lines.append("}")
    lines.append("```")
    lines.append("")
    
    # Cards
    lines.append("### Cards")
    lines.append("")
    lines.append("```css")
    lines.append(".card {")
    lines.append(f"  background: {colors.get('background', '#FFFFFF')};")
    lines.append("  border-radius: 12px;")
    lines.append("  padding: 24px;")
    lines.append("  box-shadow: var(--shadow-md);")
    lines.append("  transition: all 200ms ease;")
    lines.append("  cursor: pointer;")
    lines.append("}")
    lines.append("")
    lines.append(".card:hover {")
    lines.append("  box-shadow: var(--shadow-lg);")
    lines.append("  transform: translateY(-2px);")
    lines.append("}")
    lines.append("```")
    lines.append("")
    
    # Inputs
    lines.append("### Inputs")
    lines.append("")
    lines.append("```css")
    lines.append(".input {")
    lines.append("  padding: 12px 16px;")
    lines.append("  border: 1px solid #E2E8F0;")
    lines.append("  border-radius: 8px;")
    lines.append("  font-size: 16px;")
    lines.append("  transition: border-color 200ms ease;")
    lines.append("}")
    lines.append("")
    lines.append(".input:focus {")
    lines.append(f"  border-color: {colors.get('primary', '#2563EB')};")
    lines.append("  outline: none;")
    lines.append(f"  box-shadow: 0 0 0 3px {colors.get('primary', '#2563EB')}20;")
    lines.append("}")
    lines.append("```")
    lines.append("")
    
    # Modals
    lines.append("### Modals")
    lines.append("")
    lines.append("```css")
    lines.append(".modal-overlay {")
    lines.append("  background: rgba(0, 0, 0, 0.5);")
    lines.append("  backdrop-filter: blur(4px);")
    lines.append("}")
    lines.append("")
    lines.append(".modal {")
    lines.append("  background: white;")
    lines.append("  border-radius: 16px;")
    lines.append("  padding: 32px;")
    lines.append("  box-shadow: var(--shadow-xl);")
    lines.append("  max-width: 500px;")
    lines.append("  width: 90%;")
    lines.append("}")
    lines.append("```")
    lines.append("")
    
    # Style section
    lines.append("---")
    lines.append("")
    lines.append("## Style Guidelines")
    lines.append("")
    lines.append(f"**Style:** {style.get('name', 'Minimalism')}")
    lines.append("")
    if style.get("keywords"):
        lines.append(f"**Keywords:** {style.get('keywords', '')}")
        lines.append("")
    if style.get("best_for"):
        lines.append(f"**Best For:** {style.get('best_for', '')}")
        lines.append("")
    if effects:
        lines.append(f"**Key Effects:** {effects}")
        lines.append("")
    
    # Layout Pattern
    lines.append("### Page Pattern")
    lines.append("")
    lines.append(f"**Pattern Name:** {pattern.get('name', '')}")
    lines.append("")
    if pattern.get('conversion'):
        lines.append(f"- **Conversion Strategy:** {pattern.get('conversion', '')}")
    if pattern.get('cta_placement'):
        lines.append(f"- **CTA Placement:** {pattern.get('cta_placement', '')}")
    lines.append(f"- **Section Order:** {pattern.get('sections', '')}")
    lines.append("")

    # Motion section (GSAP skeleton, only if --motion dial was set)
    if motion_snippet:
        lines.append("---")
        lines.append("")
        lines.append("## Motion")
        lines.append("")
        lines.append(f"**{motion_snippet.get('Category', '')}** ({motion_snippet.get('Intensity Tier', '')}) — Trigger: {motion_snippet.get('Trigger', '')} | Duration: {motion_snippet.get('Duration', '')} | Easing: `{motion_snippet.get('Easing', '')}`")
        lines.append("")
        lines.append("```js")
        lines.append(motion_snippet.get("GSAP Snippet", ""))
        lines.append("```")
        lines.append("")
        if motion_snippet.get("Framework Notes"):
            lines.append(f"**Framework notes:** {motion_snippet.get('Framework Notes', '')}")
            lines.append("")
        motion_do = motion_snippet.get("Do", "")
        motion_dont = motion_snippet.get("Don't", "")
        if motion_do:
            lines.append(f"- ✅ {motion_do}")
        if motion_dont:
            lines.append(f"- ❌ {motion_dont}")
        if motion_snippet.get("Performance Notes"):
            lines.append(f"- ⚡ {motion_snippet.get('Performance Notes', '')}")
        lines.append("")

    # Anti-Patterns section
    lines.append("---")
    lines.append("")
    lines.append("## Anti-Patterns (Do NOT Use)")
    lines.append("")
    if anti_patterns:
        anti_list = [a.strip() for a in anti_patterns.split("+")]
        for anti in anti_list:
            if anti:
                lines.append(f"- ❌ {anti}")
    lines.append("")
    lines.append("### Additional Forbidden Patterns")
    lines.append("")
    lines.append("- ❌ **Emojis as icons** — Use SVG icons (Heroicons, Lucide, Simple Icons)")
    lines.append("- ❌ **Missing cursor:pointer** — All clickable elements must have cursor:pointer")
    lines.append("- ❌ **Layout-shifting hovers** — Avoid scale transforms that shift layout")
    lines.append("- ❌ **Low contrast text** — Maintain 4.5:1 minimum contrast ratio")
    lines.append("- ❌ **Instant state changes** — Always use transitions (150-300ms)")
    lines.append("- ❌ **Invisible focus states** — Focus states must be visible for a11y")
    lines.append("")
    
    # Pre-Delivery Checklist
    lines.append("---")
    lines.append("")
    lines.append("## Pre-Delivery Checklist")
    lines.append("")
    lines.append("Before delivering any UI code, verify:")
    lines.append("")
    lines.append("- [ ] No emojis used as icons (use SVG instead)")
    lines.append("- [ ] All icons from consistent icon set (Heroicons/Lucide)")
    lines.append("- [ ] `cursor-pointer` on all clickable elements")
    lines.append("- [ ] Hover states with smooth transitions (150-300ms)")
    lines.append("- [ ] Light mode: text contrast 4.5:1 minimum")
    lines.append("- [ ] Focus states visible for keyboard navigation")
    lines.append("- [ ] `prefers-reduced-motion` respected")
    lines.append("- [ ] Responsive: 375px, 768px, 1024px, 1440px")
    lines.append("- [ ] No content hidden behind fixed navbars")
    lines.append("- [ ] No horizontal scroll on mobile")
    lines.append("")
    
    return "\n".join(lines)


def format_page_override_md(design_system: dict, page_name: str, page_query: str = None) -> str:
    """Format a page-specific override file with intelligent AI-generated content."""
    project = design_system.get("project_name", "PROJECT")
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    page_title = page_name.replace("-", " ").replace("_", " ").title()
    
    # Detect page type and generate intelligent overrides
    page_overrides = _generate_intelligent_overrides(page_name, page_query, design_system)
    
    lines = []
    
    lines.append(f"# {page_title} Page Overrides")
    lines.append("")
    lines.append(f"> **PROJECT:** {project}")
    lines.append(f"> **Generated:** {timestamp}")
    lines.append(f"> **Page Type:** {page_overrides.get('page_type', 'General')}")
    lines.append("")
    lines.append("> ⚠️ **IMPORTANT:** Rules in this file **override** the Master file (`design-system/MASTER.md`).")
    lines.append("> Only deviations from the Master are documented here. For all other rules, refer to the Master.")
    lines.append("")
    lines.append("---")
    lines.append("")
    
    # Page-specific rules with actual content
    lines.append("## Page-Specific Rules")
    lines.append("")
    
    # Layout Overrides
    lines.append("### Layout Overrides")
    lines.append("")
    layout = page_overrides.get("layout", {})
    if layout:
        for key, value in layout.items():
            lines.append(f"- **{key}:** {value}")
    else:
        lines.append("- No overrides — use Master layout")
    lines.append("")
    
    # Spacing Overrides
    lines.append("### Spacing Overrides")
    lines.append("")
    spacing = page_overrides.get("spacing", {})
    if spacing:
        for key, value in spacing.items():
            lines.append(f"- **{key}:** {value}")
    else:
        lines.append("- No overrides — use Master spacing")
    lines.append("")
    
    # Typography Overrides
    lines.append("### Typography Overrides")
    lines.append("")
    typography = page_overrides.get("typography", {})
    if typography:
        for key, value in typography.items():
            lines.append(f"- **{key}:** {value}")
    else:
        lines.append("- No overrides — use Master typography")
    lines.append("")
    
    # Color Overrides
    lines.append("### Color Overrides")
    lines.append("")
    colors = page_overrides.get("colors", {})
    if colors:
        for key, value in colors.items():
            lines.append(f"- **{key}:** {value}")
    else:
        lines.append("- No overrides — use Master colors")
    lines.append("")
    
    # Component Overrides
    lines.append("### Component Overrides")
    lines.append("")
    components = page_overrides.get("components", [])
    if components:
        for comp in components:
            lines.append(f"- {comp}")
    else:
        lines.append("- No overrides — use Master component specs")
    lines.append("")
    
    # Page-Specific Components
    lines.append("---")
    lines.append("")
    lines.append("## Page-Specific Components")
    lines.append("")
    unique_components = page_overrides.get("unique_components", [])
    if unique_components:
        for comp in unique_components:
            lines.append(f"- {comp}")
    else:
        lines.append("- No unique components for this page")
    lines.append("")
    
    # Recommendations
    lines.append("---")
    lines.append("")
    lines.append("## Recommendations")
    lines.append("")
    recommendations = page_overrides.get("recommendations", [])
    if recommendations:
        for rec in recommendations:
            lines.append(f"- {rec}")
    lines.append("")
    
    return "\n".join(lines)


def _generate_intelligent_overrides(page_name: str, page_query: str, design_system: dict) -> dict:
    """
    Generate intelligent overrides based on page type using layered search.
    
    Uses the existing search infrastructure to find relevant style, UX, and layout
    data instead of hardcoded page types.
    """
    from core import search
    
    page_lower = page_name.lower()
    query_lower = (page_query or "").lower()
    combined_context = f"{page_lower} {query_lower}"
    
    # Search across multiple domains for page-specific guidance
    style_search = search(combined_context, "style", max_results=1)
    ux_search = search(combined_context, "ux", max_results=3)
    landing_search = search(combined_context, "landing", max_results=1)
    
    # Extract results from search response
    style_results = style_search.get("results", [])
    ux_results = ux_search.get("results", [])
    landing_results = landing_search.get("results", [])
    
    # Detect page type from search results or context
    page_type = _detect_page_type(combined_context, style_results)
    
    # Build overrides from search results
    layout = {}
    spacing = {}
    typography = {}
    colors = {}
    components = []
    unique_components = []
    recommendations = []
    
    # Extract style-based overrides
    if style_results:
        style = style_results[0]
        style_name = style.get("Style Category", "")
        keywords = style.get("Keywords", "")
        best_for = style.get("Best For", "")
        effects = style.get("Effects & Animation", "")
        
        # Infer layout from style keywords
        if any(kw in keywords.lower() for kw in ["data", "dense", "dashboard", "grid"]):
            layout["Max Width"] = "1400px or full-width"
            layout["Grid"] = "12-column grid for data flexibility"
            spacing["Content Density"] = "High — optimize for information display"
        elif any(kw in keywords.lower() for kw in ["minimal", "simple", "clean", "single"]):
            layout["Max Width"] = "800px (narrow, focused)"
            layout["Layout"] = "Single column, centered"
            spacing["Content Density"] = "Low — focus on clarity"
        else:
            layout["Max Width"] = "1200px (standard)"
            layout["Layout"] = "Full-width sections, centered content"
        
        if effects:
            recommendations.append(f"Effects: {effects}")
    
    # Extract UX guidelines as recommendations
    for ux in ux_results:
        category = ux.get("Category", "")
        do_text = ux.get("Do", "")
        dont_text = ux.get("Don't", "")
        if do_text:
            recommendations.append(f"{category}: {do_text}")
        if dont_text:
            components.append(f"Avoid: {dont_text}")
    
    # Extract landing pattern info for section structure
    if landing_results:
        landing = landing_results[0]
        sections = landing.get("Section Order", "")
        cta_placement = landing.get("Primary CTA Placement", "")
        color_strategy = landing.get("Color Strategy", "")
        
        if sections:
            layout["Sections"] = sections
        if cta_placement:
            recommendations.append(f"CTA Placement: {cta_placement}")
        if color_strategy:
            colors["Strategy"] = color_strategy
    
    # Add page-type specific defaults if no search results
    if not layout:
        layout["Max Width"] = "1200px"
        layout["Layout"] = "Responsive grid"
    
    if not recommendations:
        recommendations = [
            "Refer to MASTER.md for all design rules",
            "Add specific overrides as needed for this page"
        ]
    
    return {
        "page_type": page_type,
        "layout": layout,
        "spacing": spacing,
        "typography": typography,
        "colors": colors,
        "components": components,
        "unique_components": unique_components,
        "recommendations": recommendations
    }


def _detect_page_type(context: str, style_results: list) -> str:
    """Detect page type from context and search results."""
    context_lower = context.lower()
    
    # Check for common page type patterns
    page_patterns = [
        (["dashboard", "admin", "analytics", "data", "metrics", "stats", "monitor", "overview"], "Dashboard / Data View"),
        (["checkout", "payment", "cart", "purchase", "order", "billing"], "Checkout / Payment"),
        (["settings", "profile", "account", "preferences", "config"], "Settings / Profile"),
        (["landing", "marketing", "homepage", "hero", "home", "promo"], "Landing / Marketing"),
        (["login", "signin", "signup", "register", "auth", "password"], "Authentication"),
        (["pricing", "plans", "subscription", "tiers", "packages"], "Pricing / Plans"),
        (["blog", "article", "post", "news", "content", "story"], "Blog / Article"),
        (["product", "item", "detail", "pdp", "shop", "store"], "Product Detail"),
        (["search", "results", "browse", "filter", "catalog", "list"], "Search Results"),
        (["empty", "404", "error", "not found", "zero"], "Empty State"),
    ]
    
    for keywords, page_type in page_patterns:
        if any(re.search(r"(?<!\w)" + re.escape(kw) + r"s?(?!\w)", context_lower)
               for kw in keywords):
            return page_type
    
    # Fallback: try to infer from style results
    if style_results:
        style_name = style_results[0].get("Style Category", "").lower()
        best_for = style_results[0].get("Best For", "").lower()
        
        if "dashboard" in best_for or "data" in best_for:
            return "Dashboard / Data View"
        elif "landing" in best_for or "marketing" in best_for:
            return "Landing / Marketing"
    
    return "General"


# ============ CLI SUPPORT ============
if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Generate Design System")
    parser.add_argument("query", help="Search query (e.g., 'SaaS dashboard')")
    parser.add_argument("--project-name", "-p", type=str, default=None, help="Project name")
    parser.add_argument("--format", "-f", choices=["ascii", "markdown"], default="ascii", help="Output format")

    args = parser.parse_args()

    result = generate_design_system(args.query, args.project_name, args.format)
    print(result["text"])
