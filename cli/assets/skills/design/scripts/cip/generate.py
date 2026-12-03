#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CIP Design Generator - Generate corporate identity mockups using Gemini Nano Banana
or alternative providers (Atlas Cloud, MuAPI, UberLLM, OpenAI).

Uses Gemini's native image generation (Nano Banana Flash/Pro) by default for
high-quality mockups and supports text-and-image-to-image generation with an
actual brand logo.

- gemini-2.5-flash-image: Fast generation, cost-effective (default)
- gemini-3-pro-image: Pro quality, 4K text rendering

Set GEMINI_FLASH_IMAGE_MODEL or GEMINI_PRO_IMAGE_MODEL to use another Gemini
model id, for example when Google retires one of these.

Image Editing (text-and-image-to-image):
  When --logo is provided with --provider gemini, the script uses Gemini's image
  editing capability to incorporate the actual logo into CIP mockups instead of
  generating one. Other providers fall back to text-to-image mode with a warning.

Each mockup is saved with the extension of the returned image type (.png, .jpg,
or .webp). Exit status is 1 when nothing was generated: a failed single
deliverable, or a set where every deliverable failed. A set where some
deliverables succeed exits 0 and reports how many were generated.
"""

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

# Ensure scripts/ is on sys.path for shared providers and scripts/cip/ stays at
# index 0 so `from core import ...` always resolves cip/core.py.
_CIP_DIR = Path(__file__).resolve().parent
_SCRIPTS_DIR = _CIP_DIR.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
if not sys.path or sys.path[0] != str(_CIP_DIR):
    sys.path.insert(0, str(_CIP_DIR))

from core import search, get_cip_brief  # noqa: E402
import providers  # noqa: E402

providers.configure_utf8_stdio()
load_env = providers.load_env
load_env()

# Module-level client slot (can be injected by tests; None uses genai.Client)
client = None


def load_logo_image(logo_path):
    """Load logo image using PIL for Gemini image editing"""
    try:
        from PIL import Image
    except ImportError:
        print("Error: pillow package not installed.")
        print("Install with: pip install pillow")
        return None

    logo_path = Path(logo_path)
    if not logo_path.exists():
        print(f"Error: Logo file not found: {logo_path}")
        return None

    try:
        img = Image.open(logo_path)
        # Convert to RGB if necessary (Gemini works best with RGB)
        if img.mode in ("RGBA", "P"):
            # Create white background for transparent images
            background = Image.new("RGB", img.size, (255, 255, 255))
            if img.mode == "RGBA":
                background.paste(img, mask=img.split()[3])  # Use alpha channel as mask
            else:
                background.paste(img)
            img = background
        elif img.mode != "RGB":
            img = img.convert("RGB")
        return img
    except Exception as e:
        print(f"Error loading logo: {e}")
        return None


# Model options (read after load_env so .env files can override the ids)
MODELS = {
    "flash": os.environ.get("GEMINI_FLASH_IMAGE_MODEL") or providers.DEFAULT_GEMINI_FLASH,
    "pro": os.environ.get("GEMINI_PRO_IMAGE_MODEL") or providers.DEFAULT_GEMINI_PRO,
}
DEFAULT_MODEL = "flash"

# File extensions for the image types returned by providers
IMAGE_EXTENSIONS = providers.IMAGE_EXTENSIONS

PROVIDERS = providers.PROVIDERS
ATLAS_MODEL = providers.ATLAS_MODEL
MUAPI_MODEL = providers.MUAPI_MODEL
MUAPI_MODELS = providers.MUAPI_MODELS
UBERLLM_MODEL = providers.UBERLLM_MODEL
OPENAI_MODEL = os.environ.get("OPENAI_IMAGE_MODEL") or providers.OPENAI_MODEL


def build_cip_prompt(
    deliverable,
    brand_name,
    style=None,
    industry=None,
    mockup=None,
    use_logo_image=False,
):
    """Build an optimized prompt for CIP mockup generation

    Args:
        deliverable: Type of deliverable (business card, letterhead, etc.)
        brand_name: Name of the brand
        style: Design style preference
        industry: Industry for style recommendations
        mockup: Mockup context override
        use_logo_image: If True, prompt is optimized for image editing with logo
    """

    # Get deliverable details
    deliverable_info = search(deliverable, "deliverable", 1)
    deliverable_data = (
        deliverable_info.get("results", [{}])[0]
        if deliverable_info.get("results")
        else {}
    )

    # Get style details
    style_info = search(style or "corporate minimal", "style", 1) if style else {}
    style_data = style_info.get("results", [{}])[0] if style_info.get("results") else {}

    # Get industry details
    industry_info = search(industry or "technology", "industry", 1) if industry else {}
    industry_data = (
        industry_info.get("results", [{}])[0] if industry_info.get("results") else {}
    )

    # Get mockup context
    mockup_context = deliverable_data.get("Mockup Context", "clean professional")
    if mockup:
        mockup_info = search(mockup, "mockup", 1)
        if mockup_info.get("results"):
            mockup_data = mockup_info["results"][0]
            mockup_context = mockup_data.get("Scene Description", mockup_context)

    # Build prompt components
    deliverable_name = deliverable_data.get("Deliverable", deliverable)
    description = deliverable_data.get("Description", "")
    logo_placement = deliverable_data.get("Logo Placement", "center")

    style_name = style_data.get("Style Name", style or "corporate")
    primary_colors = style_data.get(
        "Primary Colors", industry_data.get("Primary Colors", "#0F172A #FFFFFF")
    )
    typography = style_data.get(
        "Typography", industry_data.get("Typography", "clean sans-serif")
    )
    materials = style_data.get("Materials", "premium quality")
    finishes = style_data.get("Finishes", "professional")

    mood = style_data.get("Mood", industry_data.get("Mood", "professional"))

    # Construct the prompt - different for image editing vs pure generation
    if use_logo_image:
        # Image editing prompt: instructs to USE the provided logo image
        prompt_parts = [
            f"Create a professional corporate identity mockup photograph of a {deliverable_name}",
            "Use the EXACT logo from the provided image - do NOT modify or recreate the logo",
            "The logo MUST appear exactly as shown in the input image",
            f"Place the logo on the {deliverable_name} at: {logo_placement}",
            f"Brand name: '{brand_name}'",
            f"{description}" if description else "",
            f"Design style: {style_name}",
            "Color scheme matching the logo colors",
            f"Materials: {materials} with {finishes} finish",
            f"Setting: {mockup_context}",
            f"Mood: {mood}",
            "Photorealistic product photography",
            "Soft natural lighting, professional studio quality",
            "8K resolution, sharp details",
        ]
    else:
        # Pure text-to-image prompt
        prompt_parts = [
            "Professional corporate identity mockup photograph",
            f"showing {deliverable_name} for brand '{brand_name}'",
            f"{description}" if description else "",
            f"{style_name} design style",
            f"using colors {primary_colors}",
            f"{typography} typography",
            f"logo placement: {logo_placement}",
            f"{materials} materials with {finishes} finish",
            f"{mockup_context} setting",
            f"{mood} mood",
            "photorealistic product photography",
            "soft natural lighting",
            "high quality professional shot",
            "8k resolution detailed",
        ]

    prompt = ", ".join([p for p in prompt_parts if p])

    return {
        "prompt": prompt,
        "deliverable": deliverable_name,
        "style": style_name,
        "brand": brand_name,
        "colors": primary_colors,
        "mockup_context": mockup_context,
        "logo_placement": logo_placement,
    }


def _resolve_model_for_provider(
    provider,
    model_key="flash",
    atlas_model=ATLAS_MODEL,
    muapi_model=MUAPI_MODEL,
    uberllm_model=UBERLLM_MODEL,
    openai_model=OPENAI_MODEL,
):
    if provider == "atlas":
        return atlas_model
    if provider == "muapi":
        return muapi_model
    if provider == "uberllm":
        return uberllm_model
    if provider == "openai":
        return openai_model
    return MODELS.get(model_key, MODELS[DEFAULT_MODEL])


def generate_with_nano_banana(
    prompt_data,
    output_dir=None,
    model_key="flash",
    aspect_ratio="1:1",
    logo_image=None,
    provider="gemini",
    atlas_model=ATLAS_MODEL,
    muapi_model=MUAPI_MODEL,
    uberllm_model=UBERLLM_MODEL,
    openai_model=OPENAI_MODEL,
    dry_run=False,
    quiet=False,
):
    """Generate image using Gemini Nano Banana or another configured provider.

    Supports two modes on Gemini:
    1. Text-to-image: Pure prompt-based generation (logo_image=None)
    2. Image editing: Text-and-image-to-image using provided logo (logo_image=PIL.Image)
    """
    if provider != "gemini" and logo_image is not None:
        if not quiet:
            print(
                f"Warning: Logo image editing (--logo) is only supported with --provider gemini; "
                f"falling back to text-to-image mode for {provider}."
            )
        logo_image = None

    prompt = prompt_data["prompt"]
    model_name = _resolve_model_for_provider(
        provider,
        model_key=model_key,
        atlas_model=atlas_model,
        muapi_model=muapi_model,
        uberllm_model=uberllm_model,
        openai_model=openai_model,
    )

    target_dir = Path(output_dir or Path.cwd())
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    brand_slug = prompt_data["brand"].lower().replace(" ", "-")
    deliverable_slug = prompt_data["deliverable"].lower().replace(" ", "-")
    target_path = target_dir / f"{brand_slug}-{deliverable_slug}-{timestamp}.png"

    if dry_run:
        providers.generate_image(
            prompt,
            target_path,
            provider=provider,
            aspect_ratio=aspect_ratio,
            model=model_name,
            use_pro=(model_key == "pro"),
            logo_image=logo_image,
            response_modalities=["IMAGE"],
            dry_run=True,
            quiet=quiet,
        )
        return None

    mode = "image-editing" if logo_image else "text-to-image"
    print("\n🎨 Generating CIP mockup...")
    print(f"   Provider: {provider}")
    print(f"   Mode: {mode}")
    print(f"   Deliverable: {prompt_data['deliverable']}")
    print(f"   Brand: {prompt_data['brand']}")
    print(f"   Style: {prompt_data['style']}")
    print(f"   Model: {model_name}")
    print(f"   Context: {prompt_data['mockup_context']}")
    if logo_image:
        print(
            f"   Logo: Using provided image ({logo_image.size[0]}x{logo_image.size[1]})"
        )

    try:
        api_key = (
            (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "")
            if provider == "gemini"
            else None
        )
        saved_path = providers.generate_image(
            prompt,
            target_path,
            provider=provider,
            aspect_ratio=aspect_ratio,
            api_key=api_key,
            model=model_name,
            use_pro=(model_key == "pro"),
            logo_image=logo_image,
            client=client if provider == "gemini" else None,
            response_modalities=["IMAGE"],
            safety_settings=None,
            dry_run=False,
        )
        print(f"\n✅ Generated: {saved_path}")
        return str(saved_path)
    except Exception as exc:
        print(f"Error generating image: {exc}")
        return None


def generate_cip_set(
    brand_name,
    industry,
    style=None,
    deliverables=None,
    output_dir=None,
    model_key="flash",
    logo_path=None,
    aspect_ratio="1:1",
    provider="gemini",
    atlas_model=ATLAS_MODEL,
    muapi_model=MUAPI_MODEL,
    uberllm_model=UBERLLM_MODEL,
    openai_model=OPENAI_MODEL,
    dry_run=False,
    quiet=False,
):
    """Generate a complete CIP set for a brand."""
    logo_image = None
    if logo_path:
        if provider != "gemini":
            if not quiet:
                print(
                    f"Warning: Logo image editing (--logo) is only supported with --provider gemini; "
                    f"falling back to text-to-image mode for {provider}."
                )
        else:
            logo_image = load_logo_image(logo_path)
            if not logo_image:
                print("Warning: Could not load logo, falling back to text-to-image mode")

    brief = get_cip_brief(brand_name, industry, style)

    if not deliverables:
        deliverables = [
            "business card",
            "letterhead",
            "office signage",
            "vehicle",
            "polo shirt",
        ]

    results = []
    for deliverable in deliverables:
        prompt_data = build_cip_prompt(
            deliverable=deliverable,
            brand_name=brand_name,
            style=brief.get("style", {}).get("Style Name"),
            industry=industry,
            use_logo_image=(logo_image is not None),
        )

        filepath = generate_with_nano_banana(
            prompt_data,
            output_dir,
            model_key=model_key,
            aspect_ratio=aspect_ratio,
            logo_image=logo_image,
            provider=provider,
            atlas_model=atlas_model,
            muapi_model=muapi_model,
            uberllm_model=uberllm_model,
            openai_model=openai_model,
            dry_run=dry_run,
            quiet=quiet,
        )
        if dry_run:
            model_name = _resolve_model_for_provider(
                provider,
                model_key=model_key,
                atlas_model=atlas_model,
                muapi_model=muapi_model,
                uberllm_model=uberllm_model,
                openai_model=openai_model,
            )
            dry_info = providers.build_dry_run_info(
                provider,
                prompt_data["prompt"],
                aspect_ratio=aspect_ratio,
                model=model_name,
                use_pro=(model_key == "pro"),
                logo_image=logo_image,
                response_modalities=["IMAGE"],
            )
            results.append(
                {
                    "deliverable": deliverable,
                    "filepath": None,
                    "prompt": prompt_data["prompt"],
                    "dry_run": dry_info,
                }
            )
        elif filepath:
            results.append(
                {
                    "deliverable": deliverable,
                    "filepath": filepath,
                    "prompt": prompt_data["prompt"],
                }
            )

    return results


def check_logo_required(brand_name, skip_prompt=False):
    """Check if logo is required and suggest logo-design skill if not provided

    Returns:
        str: 'continue' to proceed without logo, 'generate' to use logo-design skill, 'exit' to abort
    """
    if skip_prompt:
        return "continue"

    print(f"\n⚠️  No logo image provided for '{brand_name}'")
    print("   Without a logo, AI will generate its own interpretation of the brand logo.")
    print("")
    print("   Options:")
    print("   1. Continue without logo (AI-generated logo interpretation)")
    print("   2. Generate a logo first using 'logo-design' skill")
    print("   3. Exit and provide a logo path with --logo")
    print("")

    try:
        choice = input("   Enter choice [1/2/3] (default: 1): ").strip()
        if choice == "2":
            return "generate"
        elif choice == "3":
            return "exit"
        return "continue"
    except (EOFError, KeyboardInterrupt):
        return "continue"


def main():
    parser = argparse.ArgumentParser(
        description="Generate CIP mockups using Gemini Nano Banana or alternative providers",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Generate with brand logo (RECOMMENDED)
  python generate.py --brand "TopGroup" --logo /path/to/logo.png --deliverable "business card"

  # Generate CIP set with logo
  python generate.py --brand "TopGroup" --logo /path/to/logo.png --industry "consulting" --set

  # Generate without logo (AI interprets brand)
  python generate.py --brand "TechFlow" --deliverable "business card" --no-logo-prompt

  # Generate with Pro model (higher quality, 4K text)
  python generate.py --brand "TechFlow" --logo logo.png --deliverable "business card" --model pro

  # Dry-run with OpenAI provider
  python generate.py --brand "TechFlow" --provider openai --dry-run

  # Specify output directory and aspect ratio
  python generate.py --brand "MyBrand" --logo logo.png --deliverable "vehicle" --output ./mockups --ratio 16:9

Models:
  flash (default): gemini-2.5-flash-image - Fast, cost-effective
  pro: gemini-3-pro-image - Quality, 4K text rendering

Image Editing Mode:
  When --logo is provided with --provider gemini, uses Gemini's text-and-image-to-image
  capability to incorporate your ACTUAL logo into the CIP mockups.
        """,
    )

    parser.add_argument("--brand", "-b", required=True, help="Brand name")
    parser.add_argument(
        "--logo", "-l", help="Path to brand logo image (enables image editing mode)"
    )
    parser.add_argument("--deliverable", "-d", help="Single deliverable to generate")
    parser.add_argument("--deliverables", help="Comma-separated list of deliverables")
    parser.add_argument("--industry", "-i", default="technology", help="Industry type")
    parser.add_argument("--style", "-s", help="Design style")
    parser.add_argument("--mockup", "-m", help="Mockup context")
    parser.add_argument("--set", action="store_true", help="Generate full CIP set")
    parser.add_argument("--output", "-o", help="Output directory")
    parser.add_argument(
        "--model",
        default="flash",
        choices=["flash", "pro"],
        help="Model: flash (fast) or pro (quality)",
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
        choices=list(MUAPI_MODELS),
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
        "--ratio", default="1:1", help="Aspect ratio (1:1, 16:9, 4:3, etc.)"
    )
    parser.add_argument(
        "--prompt-only", action="store_true", help="Only show prompt, don't generate"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print prompt and request payload without calling external APIs or writing files",
    )
    parser.add_argument("--json", "-j", action="store_true", help="Output as JSON")
    parser.add_argument(
        "--no-logo-prompt",
        action="store_true",
        help="Skip logo prompt, proceed without logo",
    )

    args = parser.parse_args()

    if args.provider != "gemini" and args.model == "pro":
        parser.error("--model pro is only available with --provider gemini")

    # Check if logo is provided, prompt user if not
    logo_image = None
    logo_path_for_set = args.logo
    if args.logo:
        if args.provider != "gemini":
            if not (args.dry_run and args.json):
                print(
                    f"Warning: Logo image editing (--logo) is only supported with --provider gemini; "
                    f"falling back to text-to-image mode for {args.provider}."
                )
            logo_image = None
            logo_path_for_set = None
        else:
            logo_image = load_logo_image(args.logo)
            if not logo_image:
                print("Error: Could not load logo image")
                sys.exit(1)
    elif not args.prompt_only and not args.dry_run:
        # No logo provided - ask user what to do
        action = check_logo_required(args.brand, skip_prompt=args.no_logo_prompt)
        if action == "generate":
            print("\n💡 To generate a logo, use the logo-design skill:")
            # Resolved from this file so the hint is correct from any cwd and in
            # every install layout (plugin cache, project or --global install).
            logo_script = Path(__file__).resolve().parents[1] / "logo" / "generate.py"
            print(
                f'   python "{logo_script}" --brand "{args.brand}" --industry "{args.industry}"'
            )
            print("\n   Then re-run this command with --logo <generated_logo.png>")
            sys.exit(0)
        elif action == "exit":
            print("\n   Provide logo with: --logo /path/to/your/logo.png")
            sys.exit(0)
        # else: continue without logo

    use_logo = logo_image is not None

    if args.set or args.deliverables:
        # Generate multiple deliverables
        deliverables = args.deliverables.split(",") if args.deliverables else None

        if args.prompt_only:
            results = []
            deliverables = deliverables or [
                "business card",
                "letterhead",
                "office signage",
                "vehicle",
                "polo shirt",
            ]
            for d in deliverables:
                prompt_data = build_cip_prompt(
                    d,
                    args.brand,
                    args.style,
                    args.industry,
                    args.mockup,
                    use_logo_image=use_logo,
                )
                results.append(prompt_data)
            if args.json:
                print(json.dumps(results, indent=2))
            else:
                for r in results:
                    print(f"\n{r['deliverable']}:\n{r['prompt']}\n")
        else:
            results = generate_cip_set(
                args.brand,
                args.industry,
                args.style,
                deliverables,
                args.output,
                model_key=args.model,
                logo_path=logo_path_for_set,
                aspect_ratio=args.ratio,
                provider=args.provider,
                atlas_model=args.atlas_model,
                muapi_model=args.muapi_model,
                uberllm_model=args.uberllm_model,
                openai_model=args.openai_model,
                dry_run=args.dry_run,
                quiet=bool(args.dry_run and args.json),
            )
            if args.json:
                print(json.dumps(results, indent=2))
            elif args.dry_run:
                print(f"\n[DRY RUN] Planned {len(results)} CIP mockups (no files written)")
            else:
                print(f"\n✅ Generated {len(results)} CIP mockups")
            if not results and not args.dry_run:
                sys.exit(1)
    else:
        # Generate single deliverable
        deliverable = args.deliverable or "business card"
        prompt_data = build_cip_prompt(
            deliverable,
            args.brand,
            args.style,
            args.industry,
            args.mockup,
            use_logo_image=use_logo,
        )

        if args.prompt_only:
            if args.json:
                print(json.dumps(prompt_data, indent=2))
            else:
                print(f"\nPrompt:\n{prompt_data['prompt']}")
        else:
            filepath = generate_with_nano_banana(
                prompt_data,
                args.output,
                model_key=args.model,
                aspect_ratio=args.ratio,
                logo_image=logo_image,
                provider=args.provider,
                atlas_model=args.atlas_model,
                muapi_model=args.muapi_model,
                uberllm_model=args.uberllm_model,
                openai_model=args.openai_model,
                dry_run=args.dry_run,
                quiet=bool(args.dry_run and args.json),
            )
            if args.json:
                payload = {"filepath": filepath, **prompt_data}
                if args.dry_run:
                    model_name = _resolve_model_for_provider(
                        args.provider,
                        model_key=args.model,
                        atlas_model=args.atlas_model,
                        muapi_model=args.muapi_model,
                        uberllm_model=args.uberllm_model,
                        openai_model=args.openai_model,
                    )
                    payload["dry_run"] = providers.build_dry_run_info(
                        args.provider,
                        prompt_data["prompt"],
                        aspect_ratio=args.ratio,
                        model=model_name,
                        use_pro=(args.model == "pro"),
                        logo_image=logo_image,
                        response_modalities=["IMAGE"],
                    )
                print(json.dumps(payload, indent=2))
            if filepath is None and not args.dry_run:
                sys.exit(1)


if __name__ == "__main__":
    main()
