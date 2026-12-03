# UI/UX Pro Max — Antigravity Plugin Rules

Use the bundled 28-skill UI/UX suite whenever designing, building, styling, animating, reviewing, or debugging user interfaces.

## Skill Routing Matrix

Route to the matching skill(s) across the unified workflow before generating or modifying UI code:

| Stage | Skill | Primary Focus | Triggers / Use Cases |
| :--- | :--- | :--- | :--- |
| **Route & Strategy** | **`ask-ui-ux`** | Unified skill router | Unsure which skill fits or chaining a multi-stage UI/UX workflow |
| **Route & Strategy** | **`ui-ux-pro-max`** | Core design intelligence & search CLI | Full interface design, product styling, style recommendations, color palettes, font pairings, UX guidelines, stack rules, `--tokens` |
| **Route & Strategy** | **`brand`** | Visual brand identity & consistency | Brand guideline creation, brand color palettes, typography specifications, logo rules, and tone/voice frameworks |
| **Route & Strategy** | **`design-system`** | Systematic design tokens & specs | Design tokens (primitive, semantic, component), CSS variables, token architecture, and design token validation |
| **Styling & Creative** | **`ui-styling`** | Component styling & tokens | shadcn/ui component integration, Tailwind CSS customization, responsive layout rules, dark mode theming |
| **Styling & Creative** | **`design`** | Multi-domain creative generation | Logo design, CIP (Corporate Identity Pack), SVG icon design, and mockup contexts |
| **Styling & Creative** | **`banner-design`** | Marketing & ad creatives | Hero banners, promotional ad sizes, display banners, social graphics, and layout safe zones |
| **Styling & Creative** | **`slides`** | Presentation & slide design | Pitch decks, slide layouts, copywriting formulas, and data presentation strategies |
| **Explore & Craft** | **`prototype`** | Multi-variant UI exploration | Prototyping genuinely distinct UI component variants behind an interactive visual picker |
| **Explore & Craft** | **`pick-ui-library`** | Curated frontend library picker | Choosing primitives, toasts, drawers, command menus, OTP, numbers, charts, and virtualized lists |
| **Explore & Craft** | **`ui-craft`** | Component craft & polish | UI polish, invisible details, micro-interactions, press/hover states, popover origin, tooltip timing, clip-path, drag details |
| **Explore & Craft** | **`apple-design`** | Apple HIG & physical motion for web | Fluid, interruptible, physical motion and Apple-inspired interface ergonomics on the web |
| **Explore & Craft** | **`animation-vocabulary`** | Animation glossary & reverse-lookup | Translating vague motion descriptions ("bouncy spring", "morphing pill") into exact CSS/JS terms |
| **Motion & Mobile** | **`animate`** | Build web animations | Creating CSS/Motion/WAAPI animations or transitions from scratch with proper curves, timing, and interruption |
| **Motion & Mobile** | **`choreograph`** | Multi-element motion choreography | Coordinating overlapping entrances, exits, staggers, and keeping anchor elements still |
| **Motion & Mobile** | **`gestures`** | Touch & drag interactions | Building 1:1 finger-tracking drag, swipe, and sheet interactions that remain interruptible |
| **Motion & Mobile** | **`mobile-native`** | Mobile web native polish | Viewport, safe areas, touch highlight, scroll, and meta-tag fixes for phone-native web UX |
| **Motion & Mobile** | **`animate-expo`** | React Native & Expo animations | Building motion and Reanimated/Gesture Handler transitions in React Native / Expo apps |
| **Motion & Mobile** | **`ask-sonner`** | Sonner React toast guide | Installing, configuring, and calling `toast()` / `<Toaster />` with Sonner best practices |
| **QA & Audits** | **`break-ui`** | UI edge-case stress testing | Stress-testing layouts with worst-case data (long names, missing fields, extreme counts, overflowing strings) |
| **QA & Audits** | **`fix-layout-shift`** | CLS diagnosis & repair | Measuring, recording, and fixing layout shifts across routes, fonts, images, skeletons, and async UI |
| **QA & Audits** | **`animation-performance`** | Motion performance optimization | Auditing and fixing jank, layout thrashing, non-composited properties, blur perf, and main-thread frame drops |
| **QA & Audits** | **`review-animations`** | Strict motion code review | Reviewing animation diffs and PRs against design-engineering craft standards |
| **QA & Audits** | **`improve-animations`** | Codebase-wide motion roadmap | Surveying all animated surfaces in a repo and producing prioritized, self-contained improvement plans |
| **QA & Audits** | **`find-animation-opportunities`** | Animation discovery audit | Read-only scan for surfaces that would benefit from purposeful motion while rejecting unnecessary motion |
| **QA & Audits** | **`remove-animations`** | Motion pruning | Finding and removing unnecessary, repetitive, or keyboard-slowing animations |
| **Governance & Native** | **`learn-taste`** | Capturing user design preferences | Turning session corrections into durable rules in `DESIGN.md`, `MASTER.md`, project skills, or lint checks |
| **Governance & Native** | **`write-swift`** | Modern Swift & concurrency | Modeling with value types, Swift 6 data-race safety, and structured concurrency |

### Cross-Skill Handoff Rule

Chain skills naturally when a task spans stages instead of stopping after a single lookup:
- **New feature / page**: `ui-ux-pro-max` (`--design-system`) → `prototype` / `pick-ui-library` → `ui-styling` + `ui-craft` + `animate` → `break-ui` / `fix-layout-shift`.
- **Existing app polish**: `remove-animations` / `improve-animations` → `animation-performance` / `mobile-native` → `review-animations`.
- **After user corrections**: invoke `learn-taste` to persist rules into `DESIGN.md` and keep `design-system/<project-slug>/MASTER.md` aligned.
- **Unclear entry point**: start with `ask-ui-ux`.

## UI/UX Quality Guidelines

1. **Accessibility by Default:**
   - Maintain WCAG AA minimum contrast ratio (4.5:1 for normal text, 3:1 for large text and UI components).
   - Ensure full keyboard navigation (`Tab`, `Shift+Tab`, `Enter`, `Space`, `Escape`) with visible `:focus-visible` outlines.
   - Handle IME composition gracefully for text inputs to avoid prematurely intercepting `Enter`.
   - Include ARIA attributes (`aria-label`, `aria-expanded`, `aria-hidden`) where semantic HTML alone is insufficient.

2. **Responsive & Mobile-First:**
   - Design fluid layouts using CSS Grid and Flexbox across mobile, tablet, and desktop breakpoints.
   - Avoid fixed-width elements that cause horizontal overflow.
   - Keep touch targets at least 44×44px on mobile viewports.

3. **Systematic Design Decisions:**
   - Prefer design tokens (colors, spacing scale, font sizes) over arbitrary ad-hoc hex codes or magic pixel values.
   - Maintain visual hierarchy: 1 primary CTA per viewport, clear heading progression (`h1` → `h2` → `h3`), and consistent spacing rhythms.
