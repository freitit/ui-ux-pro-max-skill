---
name: ask-ui-ux
description: Route any UI, UX, design system, styling, motion, mobile, or audit request to the right skill or workflow across the entire 28-skill UI/UX Pro Max suite. Use when unsure which skill fits or when a task spans multiple design and engineering stages.
---

# Ask UI/UX — Unified Skill Router

Before stating what a skill does or recommending one, read that skill's `SKILL.md`: the summaries here are for orientation only. Then recommend **one** skill (or one short sequence) for the user's situation, say why in a sentence, and name the skill they'd reach for next. Don't list the whole map back at them.

A **flow** is a path through the skills. Most UI work travels one **main flow**, from visual strategy and design system to polished, tested UI. Some skills are **upkeep** you run on a codebase that already exists, some are **craft references** that sit underneath everything, and one stands alone for native Swift.

## The main flow: strategy → build → verify → learn

1. **Set visual direction, brand & tokens.** Start here for a new product, page, or design language:
   - **`ui-ux-pro-max`**: core design intelligence CLI (`--design-system`, `--domain`, `--stack`, `--tokens`) for styles, palettes, typography, UX/WCAG rules, charts, icons, and GSAP presets.
   - **`brand`**: visual identity, voice/messaging, brand color/typography specs, and logo usage rules.
   - **`design-system`**: three-layer token architecture (primitive → semantic → component), CSS variables, and component specs.
   - **`design`**, **`banner-design`**, **`slides`**: logos, icons, mockups, social/ad banners, and HTML presentations.

2. **Not sure what a component should look or feel like?**
   - **`prototype`**: builds several genuinely different variants behind a live visual picker, then promotes the winner into real code.
   - **`pick-ui-library`**: picks the right frontend dependency (primitives, toasts, drawers, command menus, charts, virtualized lists) before anyone hand-rolls one.
   - **`animation-vocabulary`**: translates a vague motion description ("that bouncy thing when a popover opens") into exact CSS/JS terminology.

3. **Build, style & animate it.**
   - **`ui-styling`**: implements accessible components and responsive layouts using shadcn/ui (Radix + Tailwind CSS) and dark-mode tokens.
   - **`ui-craft`**: core design-engineering philosophy for UI polish, press/hover states, popover origins, clip-path techniques, and invisible details. Fallback when no narrower craft skill fits.
   - **`animate`**: builds one web animation/transition from scratch (whether to animate, tool, properties, easing, duration, interruption, exit).
   - **`choreograph`**: coordinates multiple elements moving together (staggers, hero entrances, view swaps, item removal closing gaps).
   - **`gestures`**: 1:1 finger-tracking drag, swipe, sheets, snap points, and swipe-to-dismiss.
   - **`apple-design`**: Apple's interface principles and fluid, physical motion translated for the web.
   - **`mobile-native`**: fixes mobile-web friction (sticky hover, `100vh`, input zoom, tap highlight, safe areas, scroll).
   - **`animate-expo`**: Reanimated, Gesture Handler, Expo Router transitions, and haptics for React Native / Expo.
   - **`ask-sonner`**: installing, configuring, styling, and troubleshooting Sonner toasts.

4. **Try to break it & verify quality.** Before calling it done:
   - **`break-ui`**: feeds realistic worst-case data (long names, empty lists, huge counts, emoji, non-Latin text) behind a toggle and reports what broke.
   - **`fix-layout-shift`**: finds and fixes root causes of CLS on load and after interaction, with before/after video proof.
   - **`animation-performance`**: diagnoses dropped frames, main-thread jank, and blur/layout-thrashing bottlenecks.
   - **`review-animations`**: reviews animation diffs against a strict craft bar. Default to flagging; approval is earned.

5. **Capture what you learned.**
   - **`learn-taste`**: closes the loop at the end of a session by turning your design corrections into durable rules in `DESIGN.md`, `MASTER.md`, project skills, or lint checks.

## Upkeep: a codebase that already exists

Run these when auditing an existing app or when the UI "feels off":

- **Bad or inconsistent motion across the app** → **`improve-animations`**. Read-only audit producing prioritized, self-contained plans for other agents to execute.
- **Feels static** → **`find-animation-opportunities`**. Read-only scan proposing purposeful motion with exact values and rejecting unnecessary motion; build accepted items with `animate`.
- **Feels slow or over-animated** → **`remove-animations`**. Edits code strictly to subtract motion on keyboard actions, high-frequency surfaces, and purposeless decoration.

If the user isn't sure which, ask whether the problem is *bad* motion, *missing* motion, or *too much* motion.

## Standalone

- **`write-swift`**: modern Swift, Swift 6 data-race safety, concurrency, and Swift Testing for Apple platforms.

## Common situations

| You say | Reach for |
| --- | --- |
| "Build a new SaaS dashboard / landing page" | `ui-ux-pro-max` → `ui-styling` → `ui-craft` |
| "Set up design tokens / CSS variables" | `design-system` (and `ui-ux-pro-max` `--tokens`) |
| "Build a component with shadcn/Tailwind" | `ui-styling` |
| "Create a logo, banner, or slide deck" | `design`, `banner-design`, or `slides` |
| "Define brand colors, voice, and guidelines" | `brand` |
| "Give me a few different UI options" | `prototype` |
| "Which UI library should I use?" | `pick-ui-library` |
| "Polish this component's interactions" | `ui-craft` |
| "Animate this" | `animate` |
| "These should come in one after another" | `choreograph` |
| "It doesn't follow my finger" | `gestures` |
| "It stutters" / "it's janky" | `animation-performance` |
| "Does this animation feel right?" | `review-animations` |
| "Make the app's motion feel better" | `improve-animations` |
| "What could animate here?" | `find-animation-opportunities` |
| "Too much is moving" | `remove-animations` |
| "Works in Chrome, feels wrong on my phone" | `mobile-native` |
| "Try the worst case" | `break-ui` |
| "The page jumps while it loads" / "the button moved" | `fix-layout-shift` |
| "What's that bouncy thing called?" | `animation-vocabulary` |
| "Toasts aren't showing or look broken" | `ask-sonner` |
| "Stop making that design mistake" | `learn-taste` |
