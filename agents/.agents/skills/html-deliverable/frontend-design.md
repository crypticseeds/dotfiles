# Frontend design reference

Adapted guidance for making an html-deliverable or Magpie artifact look
intentional instead of templated. Synthesised from Anthropic's
`frontend-design` skill (`github.com/anthropics/skills/tree/main/skills/frontend-design`)
and tailored to this skill's constraints: the house palette stays, the file
stays self-contained, and the feedback contract stays.

Use this reference when the deliverable is **meant to be looked at and judged**
(a showcase, prototype, visual comparison, design direction, landing page with
an artifact) or when a page feels plain even though its content is right.
Routine internal reports keep the quick house-style path in `SKILL.md`.

## Palette and brand: keep DevOpsFoundry v10

The house palette is the brand. Do not replace it with a generic AI palette:

```css
:root{
  --mono:'Geist Mono', ui-monospace, SFMono-Regular, Menlo, monospace;
  --bg:#faf5ec; --surface:#f4ecdf;
  --ink:#000000; --muted:#4d4947; --ink-body:#1a1a1a;
  --accent:#e07000; --accent-press:#c96400; --on-accent:#000000;
  --added:#007038; --open:#00667a; --data:#7340bf; --removed:#c2334a;
  --border:#202020; --rule:#202020; --hairline:#00000022;
}
html[data-mode="dark"]{
  --bg:#0a0a0a; --surface:#141414;
  --ink:#eeeae4; --muted:#a8a29b; --ink-body:#cfc9c0;
  --accent:#ff8100; --accent-press:#ee7800; --on-accent:#000000;
  --added:#00c26e; --open:#00abd6; --data:#af85ff; --removed:#ff6b81;
  --border:#4d4947; --rule:#6b6560; --hairline:#ffffff24;
}
```

Use the palette deliberately:

- One accent. Orange marks the primary action, the active/selected state, the
  focus ring, and one focal point per view. Everything else is ink, muted and
  surface.
- Spend boldness once. Pick one signature element (a strong hero line, a live
  control, a diagram, a number) and keep everything around it quiet.
- Both modes are first class; check both, not just light.
- No new hue without a reason tied to the subject. `--data`, `--added`,
  `--removed` are semantic, not decoration.

## Two-pass process

### 1. Plan (five quiet minutes, then write it down)

For the specific deliverable, decide:

- **Audience and job** - who reads it and what they must decide or do after.
- **Content shape** - one sentence: what is the single thing they should see?
- **Layout concept** - choose one: single ledger column, split evidence pane,
  card grid, timeline, or a full-bleed hero plus tight sections. Sketch an
  ASCII wireframe in a comment or note before writing CSS.
- **Type roles** - display (title), body, label/mono data, eyebrow. Keep the
  mono house face; vary size, weight and spacing instead of adding families.
- **Density and rhythm** - a spacing scale (4/8/12/16/20/28/40), one control
  height (28px or 32px), one card padding (16px or 20px), consistent gaps.
- **Signature element** - the one thing that carries the page.

Review the plan for default drift before coding: if it would fit any similar
brief (hero number + gradient, identical rounded cards, center-stacked
everything, purple/teal AI gradients, Inter everywhere, emoji headings), change
that part. Say what you changed.

### 2. Build and critique

Build tokens and layout first, then content, then components. Screenshot the
result in light and dark, desktop and ~390px, populated and empty/focused
states. Critique like a design lead: remove one accessory; align what is
nearly aligned; shrink what competes with the signature element.

## Uniformity rules

Most "ugly" pages are inconsistency, not missing decoration.

- **Controls share one height** (28px default for UI SDK components; same for
  buttons, inputs, triggers, switch rows). Do not mix 24, 28 and 36 on one row.
- **One border weight** (1px; buttons may use the 1.5px house `--btn-bw`),
  **radius 0**, **no gradients**, **no drop shadows**.
- **One focus indicator**: 1px accent. Use the generated UI SDK theme so
  inputs whose border turns accent do not also get an outline (never a double
  orange box).
- **Icons**: Lucide only, 20px standalone, 18px inside controls, stroke 1.75;
  never a text glyph next to a web.css-drawn icon (leave indicator/trigger
  parts empty when web.css draws the check or chevron).
- **Cards**: same border, padding, internal rhythm and header pattern. Grid
  gaps equal vertical and horizontal. Avoid orphan tiles (use 2x2 or fill the
  row).
- **Numbers and labels**: tabular figures for columns; sentence case for
  actions ("Save changes", not "Submit"); no filler copy.

## Anti-patterns to check

- Warm cream + serif + terracotta, or near-black + acid green: generic
  AI-default palettes. The house palette is different on purpose.
- Identical rounded cards with the same soft shadow regardless of hierarchy.
- Centered everything and a giant hero number with a small label and gradient.
- ALL-CAPS eyebrows and mono labels on every element; use the house
  `[ WORD ]` section label only where it carries section structure.
- Decorative emoji, icon soup, redundant status dots, motion for its own sake.
- Double borders/outlines, mismatched control heights, uneven card padding,
  misaligned right edges.
- Copy that sells instead of explaining; vague errors and dead-end empty states.

## Writing and states

- Name actions by what happens: "Publish", "Save changes", "Copy feedback".
- Empty state: say what will appear and how to start.
- Error: say what failed and the next step.
- Loading/pending: keep the layout stable; no layout shift.
- Motion only as feedback (open, expand, select, copy confirmation).

## Quality floor

- Responsive to 390px with no horizontal scroll.
- Keyboard reachable with a visible focus indicator; Escape closes overlays
  and returns focus to the trigger.
- Contrast holds in both modes; colour is never the only signal.
- No external requests; opens from `file://`; console clean.
- Screenshot-reviewed before showing the user (light, dark, narrow).
