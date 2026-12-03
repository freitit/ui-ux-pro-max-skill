#!/usr/bin/env python3
"""Logo generation with Gemini, Atlas Cloud, MuAPI, UberLLM, or OpenAI.

Gemini remains the default provider. Atlas Cloud is opt-in with
``--provider atlas`` and uses its asynchronous image generation API. MuAPI is
opt-in with ``--provider muapi`` and uses its asynchronous image generation API
with the selected model's prompt/aspect-ratio contract. UberLLM is opt-in with
``--provider uberllm`` and uses its OpenAI-compatible image generation API; the
image comes back inside the JSON answer, so nothing else is downloaded. OpenAI
is opt-in with ``--provider openai`` and uses the OpenAI Images API over Python
stdlib ``urllib.request``.

Models:
- Nano Banana (default): gemini-2.5-flash-image - fast, high-volume, low-latency
- Nano Banana Pro (--pro): gemini-3-pro-image - professional quality, advanced reasoning
- MuAPI Nano Banana (--provider muapi): nano-banana - hosted asynchronous image generation
- UberLLM (--provider uberllm): google/venice-nano-banana-2-lite - any image model id from
  https://api.uberllm.dev/v1/models?type=image via --uberllm-model
- OpenAI (--provider openai): gpt-image-1 - any OpenAI Images API model via --openai-model

Set GEMINI_FLASH_IMAGE_MODEL or GEMINI_PRO_IMAGE_MODEL to use another Gemini
model id, for example when Google retires one of these.

Gemini returns PNG or JPEG data. The file gets the extension of the returned
type, so ``--output logo.png`` can be saved as ``logo.jpg``; the path actually
written is printed.

Exit status is 1 when nothing was generated: a failed single request, or a
batch where every variant failed. A batch where some variants succeed exits 0
and reports how many were generated.

Usage:
    python generate.py --prompt "tech startup logo minimalist blue"
    python generate.py --prompt "coffee shop vintage badge" --style vintage --output logo.png
    python generate.py --brand "TechFlow" --industry tech --style minimalist
    python generate.py --brand "TechFlow" --pro  # Use Nano Banana Pro model
    python generate.py --brand "TechFlow" --provider atlas
    python generate.py --brand "TechFlow" --provider muapi
    python generate.py --brand "TechFlow" --provider muapi --muapi-model nano-banana-pro
    python generate.py --brand "TechFlow" --provider uberllm
    python generate.py --brand "TechFlow" --provider uberllm --uberllm-model venice/recraft-v4
    python generate.py --brand "TechFlow" --provider openai
    python generate.py --brand "TechFlow" --provider openai --dry-run

Batch mode (generates multiple variants):
    python generate.py --brand "Unikorn" --batch 9 --output-dir ./logos --pro
"""

import argparse
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.request import build_opener

_SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import providers  # noqa: E402

providers.configure_utf8_stdio()
load_env = providers.load_env
load_env()


# ============ CONFIGURATION ============
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
ATLASCLOUD_API_KEY = os.environ.get("ATLASCLOUD_API_KEY")
MUAPI_API_KEY = os.environ.get("MUAPI_API_KEY")
UBERLLM_API_KEY = os.environ.get("UBERLLM_API_KEY")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")
OPENAI_BASE_URL = os.environ.get("OPENAI_BASE_URL") or providers.OPENAI_API_BASE

# Gemini "Nano Banana" model configurations for image generation
GEMINI_FLASH = (
    os.environ.get("GEMINI_FLASH_IMAGE_MODEL") or providers.DEFAULT_GEMINI_FLASH
)  # Nano Banana: fast, high-volume, low-latency
GEMINI_PRO = (
    os.environ.get("GEMINI_PRO_IMAGE_MODEL") or providers.DEFAULT_GEMINI_PRO
)  # Nano Banana Pro: professional quality, advanced reasoning

# File extensions for the image types returned by providers
IMAGE_EXTENSIONS = providers.IMAGE_EXTENSIONS

# Provider defaults
PROVIDERS = providers.PROVIDERS
ATLAS_MODEL = providers.ATLAS_MODEL
ATLAS_API_BASE = providers.ATLAS_API_BASE
MUAPI_MODEL = providers.MUAPI_MODEL
MUAPI_MODELS = providers.MUAPI_MODELS
MUAPI_API_BASE = providers.MUAPI_API_BASE
UBERLLM_MODEL = providers.UBERLLM_MODEL
UBERLLM_API_BASE = providers.UBERLLM_API_BASE
OPENAI_MODEL = os.environ.get("OPENAI_IMAGE_MODEL") or providers.OPENAI_MODEL
HTTP_USER_AGENT = "ui-ux-pro-max/2.5 (logo generation)"
ATLAS_POLL_INTERVAL = providers.ATLAS_POLL_INTERVAL
ATLAS_MAX_POLLS = providers.ATLAS_MAX_POLLS
MUAPI_POLL_INTERVAL = providers.MUAPI_POLL_INTERVAL
MUAPI_MAX_POLLS = providers.MUAPI_MAX_POLLS

# Supported aspect ratios
ASPECT_RATIOS = providers.ASPECT_RATIOS
DEFAULT_ASPECT_RATIO = providers.DEFAULT_ASPECT_RATIO  # Square is ideal for logos

# Logo-specific prompt templates
LOGO_PROMPT_TEMPLATE = """Generate a professional logo image: {prompt}

Style requirements:
- Clean vector-style illustration suitable for a logo
- Simple, scalable design that works at any size
- Clear silhouette and recognizable shape
- Professional quality suitable for business use
- Centered composition on plain white or transparent background
- No text unless specifically requested
- High contrast and clear edges
- Square format, perfectly centered
- Output as a clean, high-quality logo image
"""

STYLE_MODIFIERS = {
    "minimalist": "minimalist, simple geometric shapes, clean lines, lots of white space, single color or limited palette",
    "vintage": "vintage, retro, badge style, distressed texture, heritage feel, warm earth tones",
    "modern": "modern, sleek, gradient colors, tech-forward, innovative feel",
    "luxury": "luxury, elegant, gold accents, refined, premium feel, serif typography",
    "playful": "playful, fun, colorful, friendly, approachable, rounded shapes",
    "corporate": "corporate, professional, trustworthy, stable, conservative colors",
    "organic": "organic, natural, flowing lines, earth tones, sustainable feel",
    "geometric": "geometric, abstract, mathematical precision, symmetrical",
    "hand-drawn": "hand-drawn, artisan, sketch-like, authentic, imperfect lines",
    "3d": "3D, dimensional, depth, shadows, isometric perspective",
    "abstract": "abstract mark, conceptual, symbolic, non-literal representation, artistic interpretation",
    "lettermark": "lettermark, single letter or initials, typographic, monogram style, distinctive character",
    "wordmark": "wordmark, logotype, custom typography, brand name as logo, distinctive lettering",
    "emblem": "emblem, badge, crest style, enclosed design, traditional, authoritative feel",
    "mascot": "mascot, character, friendly face, personified, memorable figure",
    "gradient": "gradient, color transition, vibrant, modern digital feel, smooth color flow",
    "lineart": "line art, single stroke, continuous line, elegant simplicity, wire-frame style",
    "negative-space": "negative space, clever use of white space, hidden meaning, dual imagery, optical illusion",
}

INDUSTRY_PROMPTS = {
    "tech": "technology company, digital, innovative, modern, circuit-like elements",
    "healthcare": "healthcare, medical, caring, trust, cross or heart symbol",
    "finance": "financial services, stable, trustworthy, growth, upward elements",
    "food": "food and beverage, appetizing, warm colors, welcoming",
    "fashion": "fashion brand, elegant, stylish, refined, artistic",
    "fitness": "fitness and sports, dynamic, energetic, powerful, movement",
    "eco": "eco-friendly, sustainable, natural, green, leaf or earth elements",
    "education": "education, knowledge, growth, learning, book or cap symbol",
    "real-estate": "real estate, property, home, roof or building silhouette",
    "creative": "creative agency, artistic, unique, expressive, colorful",
}


def enhance_prompt(base_prompt, style=None, industry=None, brand_name=None):
    """Enhance the logo prompt with style and industry modifiers"""
    prompt_parts = [base_prompt]

    if style and style in STYLE_MODIFIERS:
        prompt_parts.append(STYLE_MODIFIERS[style])

    if industry and industry in INDUSTRY_PROMPTS:
        prompt_parts.append(INDUSTRY_PROMPTS[industry])

    if brand_name:
        prompt_parts.insert(0, f"Logo for '{brand_name}':")

    combined = ", ".join(prompt_parts)
    return LOGO_PROMPT_TEMPLATE.format(prompt=combined)


def _validate_public_https_url(url):
    return providers._validate_public_https_url(url)


class _SafeRedirectHandler(providers._SafeRedirectHandler):
    """Reject redirects to non-public or non-HTTPS destinations."""

    def __init__(self):
        super().__init__(validate_url=lambda url: _validate_public_https_url(url))


def _json_request(
    url, api_key, method="GET", payload=None, api_key_header="Authorization"
):
    return providers._json_request(
        url,
        api_key,
        method=method,
        payload=payload,
        api_key_header=api_key_header,
        opener_factory=build_opener,
        user_agent=HTTP_USER_AGENT,
    )


def _download_image(url, output_path, provider_name):
    return providers._download_image(
        url,
        output_path,
        provider_name,
        validate_url=_validate_public_https_url,
        opener_factory=build_opener,
        user_agent=HTTP_USER_AGENT,
        path_for_image_type_fn=_path_for_image_type,
    )


def _download_atlas_image(url, output_path):
    return _download_image(url, output_path, "image provider")


def _download_muapi_image(url, output_path):
    return _download_image(url, output_path, "MuAPI")


def _download_openai_image(url, output_path):
    return _download_image(url, output_path, "OpenAI")


def _image_type_from_bytes(data):
    return providers._image_type_from_bytes(data)


def _path_for_image_type(output_path, mime_type):
    return providers._path_for_image_type(output_path, mime_type)


def _generate_with_atlas(prompt, output_path, aspect_ratio, api_key, model):
    return providers.generate_with_atlas(
        prompt,
        output_path,
        aspect_ratio,
        api_key=api_key if api_key is not None else "",
        model=model,
        request_fn=_json_request,
        download_fn=_download_atlas_image,
        sleep_fn=time.sleep,
        path_for_image_type_fn=_path_for_image_type,
        api_base=ATLAS_API_BASE,
    )


def _generate_with_muapi(prompt, output_path, aspect_ratio, api_key, model):
    return providers.generate_with_muapi(
        prompt,
        output_path,
        aspect_ratio,
        api_key=api_key if api_key is not None else "",
        model=model,
        request_fn=_json_request,
        download_fn=_download_muapi_image,
        sleep_fn=time.sleep,
        validate_url=_validate_public_https_url,
        path_for_image_type_fn=_path_for_image_type,
        api_base=MUAPI_API_BASE,
        allowed_models=MUAPI_MODELS,
    )


def _generate_with_uberllm(prompt, output_path, aspect_ratio, api_key, model):
    return providers.generate_with_uberllm(
        prompt,
        output_path,
        aspect_ratio,
        api_key=api_key if api_key is not None else "",
        model=model,
        request_fn=_json_request,
        path_for_image_type_fn=_path_for_image_type,
        api_base=UBERLLM_API_BASE,
    )


def _generate_with_openai(
    prompt, output_path, aspect_ratio, api_key, model, base_url=None
):
    return providers.generate_with_openai(
        prompt,
        output_path,
        aspect_ratio,
        api_key=api_key if api_key is not None else "",
        model=model,
        base_url=base_url if base_url is not None else OPENAI_BASE_URL,
        request_fn=_json_request,
        download_fn=_download_openai_image,
        path_for_image_type_fn=_path_for_image_type,
    )


def _generate_with_gemini(prompt, output_path, aspect_ratio, use_pro):
    return providers.generate_with_gemini(
        prompt,
        output_path,
        aspect_ratio,
        api_key=GEMINI_API_KEY or "",
        model=GEMINI_PRO if use_pro else GEMINI_FLASH,
        use_pro=use_pro,
        response_modalities=["IMAGE", "TEXT"],
        safety_settings=providers.DEFAULT_GEMINI_SAFETY_SETTINGS,
        path_for_image_type_fn=_path_for_image_type,
    )


def generate_logo(
    prompt,
    style=None,
    industry=None,
    brand_name=None,
    output_path=None,
    use_pro=False,
    aspect_ratio=None,
    provider="gemini",
    atlas_model=ATLAS_MODEL,
    muapi_model=MUAPI_MODEL,
    uberllm_model=UBERLLM_MODEL,
    openai_model=OPENAI_MODEL,
    dry_run=False,
):
    """Generate a logo using Gemini, Atlas Cloud, MuAPI, UberLLM, or OpenAI.

    Args:
        aspect_ratio: Image aspect ratio. Options: "1:1", "16:9", "9:16", "4:3", "3:4"
                      Default is "1:1" (square) for logos.
    """

    # Enhance the prompt
    full_prompt = enhance_prompt(prompt, style, industry, brand_name)

    # Set aspect ratio (default to 1:1 for logos)
    ratio = aspect_ratio if aspect_ratio in ASPECT_RATIOS else DEFAULT_ASPECT_RATIO

    if output_path is None:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")  # noqa: DTZ005
        brand_slug = brand_name.lower().replace(" ", "_") if brand_name else "logo"
        output_path = f"{brand_slug}_{timestamp}.png"

    if provider == "atlas":
        model_label = f"Atlas Cloud ({atlas_model})"
        selected_model = atlas_model
    elif provider == "muapi":
        model_label = f"MuAPI ({muapi_model})"
        selected_model = muapi_model
    elif provider == "uberllm":
        model_label = f"UberLLM ({uberllm_model})"
        selected_model = uberllm_model
    elif provider == "openai":
        model_label = f"OpenAI ({openai_model})"
        selected_model = openai_model
    else:
        selected_model = GEMINI_PRO if use_pro else GEMINI_FLASH
        model_label = (
            f"Nano Banana Pro ({GEMINI_PRO})"
            if use_pro
            else f"Nano Banana ({GEMINI_FLASH})"
        )

    if dry_run:
        info = providers.build_dry_run_info(
            provider,
            full_prompt,
            aspect_ratio=ratio,
            model=selected_model,
            use_pro=use_pro,
            output_path=output_path,
            base_url=OPENAI_BASE_URL if provider == "openai" else None,
        )
        providers.print_dry_run(info)
        return output_path

    print(f"Generating logo with {model_label}...")
    print(f"Aspect ratio: {ratio}")
    print(f"Prompt: {full_prompt[:150]}...")
    print()

    try:
        if provider == "atlas":
            output_path = _generate_with_atlas(
                full_prompt,
                output_path,
                ratio,
                ATLASCLOUD_API_KEY,
                atlas_model,
            )
        elif provider == "muapi":
            output_path = _generate_with_muapi(
                full_prompt,
                output_path,
                ratio,
                MUAPI_API_KEY,
                muapi_model,
            )
        elif provider == "uberllm":
            output_path = _generate_with_uberllm(
                full_prompt,
                output_path,
                ratio,
                UBERLLM_API_KEY,
                uberllm_model,
            )
        elif provider == "openai":
            output_path = _generate_with_openai(
                full_prompt,
                output_path,
                ratio,
                OPENAI_API_KEY,
                openai_model,
            )
        else:
            output_path = _generate_with_gemini(full_prompt, output_path, ratio, use_pro)

        print(f"Logo saved to: {output_path}")
        return output_path

    except Exception as exc:  # noqa: BLE001 - provider SDK errors are not standardized
        print(f"Error generating logo: {exc}")
        return None


def generate_batch(
    prompt,
    brand_name,
    count,
    output_dir,
    use_pro=False,
    brand_context=None,
    aspect_ratio=None,
    provider="gemini",
    atlas_model=ATLAS_MODEL,
    muapi_model=MUAPI_MODEL,
    uberllm_model=UBERLLM_MODEL,
    openai_model=OPENAI_MODEL,
    dry_run=False,
):
    """Generate multiple logo variants with different styles"""

    # Select appropriate styles for batch generation
    batch_styles = [
        ("minimalist", "Clean, simple geometric shape with minimal details"),
        ("modern", "Sleek gradient with tech-forward aesthetic"),
        ("geometric", "Abstract geometric patterns, mathematical precision"),
        ("gradient", "Vibrant color transitions, modern digital feel"),
        ("abstract", "Conceptual symbolic representation"),
        ("lettermark", "Stylized letter 'U' as monogram"),
        ("negative-space", "Clever use of negative space, hidden meaning"),
        ("lineart", "Single stroke continuous line design"),
        ("3d", "Dimensional design with depth and shadows"),
    ]

    # Ensure output directory exists unless doing a dry run
    if not dry_run:
        os.makedirs(output_dir, exist_ok=True)

    results = []
    model_label = (
        f"Atlas Cloud ({atlas_model})"
        if provider == "atlas"
        else f"MuAPI ({muapi_model})"
        if provider == "muapi"
        else f"UberLLM ({uberllm_model})"
        if provider == "uberllm"
        else f"OpenAI ({openai_model})"
        if provider == "openai"
        else f"Nano Banana {'Pro' if use_pro else 'Flash'}"
    )
    ratio = aspect_ratio if aspect_ratio in ASPECT_RATIOS else DEFAULT_ASPECT_RATIO

    print(f"\n{'=' * 60}")
    print(f"  BATCH LOGO GENERATION: {brand_name}")
    print(f"  Model: {model_label}")
    print(f"  Aspect Ratio: {ratio}")
    print(f"  Variants: {count}")
    print(f"  Output: {output_dir}")
    print(f"{'=' * 60}\n")

    for i in range(min(count, len(batch_styles))):
        style_key, style_desc = batch_styles[i]

        # Build enhanced prompt with brand context
        enhanced_prompt = f"{prompt}, {style_desc}"
        if brand_context:
            enhanced_prompt = f"{brand_context}, {enhanced_prompt}"

        # Generate filename
        filename = f"{brand_name.lower().replace(' ', '_')}_{style_key}_{i + 1:02d}.png"
        output_path = os.path.join(output_dir, filename)

        print(f"[{i + 1}/{count}] Generating {style_key} variant...")

        result = generate_logo(
            prompt=enhanced_prompt,
            style=style_key,
            industry="tech",
            brand_name=brand_name,
            output_path=output_path,
            use_pro=use_pro,
            aspect_ratio=aspect_ratio,
            provider=provider,
            atlas_model=atlas_model,
            muapi_model=muapi_model,
            uberllm_model=uberllm_model,
            openai_model=openai_model,
            dry_run=dry_run,
        )

        if result:
            results.append(result)
            if dry_run:
                print(f"  [DRY RUN] Planned: {os.path.basename(result)}\n")
            else:
                print(f"  ✓ Saved: {os.path.basename(result)}\n")
        else:
            print(f"  ✗ Failed: {style_key}\n")

        # Rate limiting between requests
        if not dry_run and i < count - 1:
            time.sleep(2)

    print(f"\n{'=' * 60}")
    print(f"  BATCH COMPLETE: {len(results)}/{count} logos generated")
    print(f"{'=' * 60}\n")

    return results


def main():
    parser = argparse.ArgumentParser(
        description="Generate logos using Gemini, Atlas Cloud, MuAPI, UberLLM, or OpenAI"
    )
    parser.add_argument("--prompt", "-p", type=str, help="Logo description prompt")
    parser.add_argument("--brand", "-b", type=str, help="Brand name")
    parser.add_argument(
        "--style", "-s", choices=list(STYLE_MODIFIERS.keys()), help="Logo style"
    )
    parser.add_argument(
        "--industry", "-i", choices=list(INDUSTRY_PROMPTS.keys()), help="Industry type"
    )
    parser.add_argument("--output", "-o", type=str, help="Output file path")
    parser.add_argument(
        "--output-dir", type=str, help="Output directory for batch generation"
    )
    parser.add_argument(
        "--batch", type=int, help="Number of logo variants to generate (batch mode)"
    )
    parser.add_argument(
        "--brand-context", type=str, help="Additional brand context for prompts"
    )
    parser.add_argument(
        "--pro",
        action="store_true",
        help=f"Use Nano Banana Pro ({GEMINI_PRO}) for professional quality",
    )
    parser.add_argument(
        "--provider",
        choices=list(PROVIDERS),
        default="gemini",
        help="Image provider (default: gemini)",
    )
    parser.add_argument(
        "--atlas-model",
        default=ATLAS_MODEL,
        help=f"Atlas Cloud image model (default: {ATLAS_MODEL})",
    )
    parser.add_argument(
        "--muapi-model",
        choices=MUAPI_MODELS,
        default=MUAPI_MODEL,
        help=f"MuAPI image model (default: {MUAPI_MODEL})",
    )
    parser.add_argument(
        "--uberllm-model",
        default=UBERLLM_MODEL,
        help=f"UberLLM image model (default: {UBERLLM_MODEL})",
    )
    parser.add_argument(
        "--openai-model",
        default=OPENAI_MODEL,
        help=f"OpenAI image model (default: {OPENAI_MODEL})",
    )
    parser.add_argument(
        "--aspect-ratio",
        "-r",
        choices=ASPECT_RATIOS,
        default=DEFAULT_ASPECT_RATIO,
        help=f"Image aspect ratio (default: {DEFAULT_ASPECT_RATIO} for logos)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print prompt and request payload without calling external APIs or writing files",
    )
    parser.add_argument(
        "--list-styles", action="store_true", help="List available styles"
    )
    parser.add_argument(
        "--list-industries", action="store_true", help="List available industries"
    )

    args = parser.parse_args()

    if args.provider != "gemini" and args.pro:
        parser.error(
            "--pro is only available with --provider gemini; "
            "use --muapi-model nano-banana-pro for MuAPI"
        )

    if args.list_styles:
        print("Available styles:")
        for style, desc in STYLE_MODIFIERS.items():
            print(f"  {style}: {desc[:60]}...")
        return

    if args.list_industries:
        print("Available industries:")
        for industry, desc in INDUSTRY_PROMPTS.items():
            print(f"  {industry}: {desc[:60]}...")
        return

    if not args.prompt and not args.brand:
        parser.error("Either --prompt or --brand is required")

    prompt = args.prompt or "professional logo"

    # Batch mode
    if args.batch:
        output_dir = (
            args.output_dir or f"./{args.brand.lower().replace(' ', '_')}_logos"
        )
        results = generate_batch(
            prompt=prompt,
            brand_name=args.brand or "Logo",
            count=args.batch,
            output_dir=output_dir,
            use_pro=args.pro,
            brand_context=args.brand_context,
            aspect_ratio=args.aspect_ratio,
            provider=args.provider,
            atlas_model=args.atlas_model,
            muapi_model=args.muapi_model,
            uberllm_model=args.uberllm_model,
            openai_model=args.openai_model,
            dry_run=args.dry_run,
        )
        if not results:
            sys.exit(1)
    else:
        saved_path = generate_logo(
            prompt=prompt,
            style=args.style,
            industry=args.industry,
            brand_name=args.brand,
            output_path=args.output,
            use_pro=args.pro,
            aspect_ratio=args.aspect_ratio,
            provider=args.provider,
            atlas_model=args.atlas_model,
            muapi_model=args.muapi_model,
            uberllm_model=args.uberllm_model,
            openai_model=args.openai_model,
            dry_run=args.dry_run,
        )
        if saved_path is None:
            sys.exit(1)


if __name__ == "__main__":
    main()
