# UI SDK in html-deliverables and Magpie artifacts

UI SDK (`@ui-sdk/web` from `vercel-labs/ui`) provides headless Web Components
for behaviors that are expensive to get right by hand: combobox/select,
command menu, dialog/popover, tabs, date picker, tree, resizable, and more.
It ships no styles, so the house style (`style-guide.md`, zero radius, 1px
focus ring, no gradients, mono tokens) still applies to every part you render.

It is **optional**. Reports, feedback pages and simple controls stay vanilla,
zero-dependency, as the main skill describes. Use UI SDK when you need a
complex widget and the keyboard/focus/selection/ARIA behavior is the hard
part. It is in beta (`0.1.0-beta.26` pinned for this skill).

A bare marker bundles **everything**: all 61 `@ui-sdk/web` exports (the 57
web components plus utilities), the root `window.UISDK` API (toast, confirm,
controllers, date/number/color helpers, `createParts`, ...), and all 2553
Lucide icons as an inline SVG sprite with `window.uiIcon()`. That is ~914 KB
of script + ~645 KB of icons (about 1.6 MB HTML). The same marker attributes
let you narrow either part while keeping the full API in reach:

| Marker | Components | Icons |
|---|---|---|
| `<script data-ui-sdk></script>` or `="all"` | all 61 exports | all 2553 |
| `data-ui-sdk="combobox,command"` | only those | all 2553 |
| `data-ui-sdk-icons="used"` | per marker | only names found via `data-lucide`, `#lucide-...` or `uiIcon("...")` |
| `data-ui-sdk-icons="none"` | per marker | none |
| `data-ui-sdk-icons="check,x,star"` | per marker | those symbols |

## Files beside this guide

- `ui-sdk-bundle.mjs` - builds a self-contained deliverable from a source HTML
  containing a marker script.
- `ui-sdk-example.src.html` - the UI SDK workbench: buttons, switch, combobox,
  select, slider, tabs, dialog, popover, toast, icons and dark mode, built on
  web.css + the house theme. Build it to see the target look. It demonstrates
  component wiring only; a real deliverable still carries the sticky top bar,
  comment apparatus and export button from the main skill.

## Build

Author a normal deliverable HTML, with an empty marker where the bundle goes:

```html
<!-- everything: all UI SDK exports + all Lucide icons -->
<script data-ui-sdk></script>

<!-- or lean: two components + only the icons this file references -->
<script data-ui-sdk="combobox,dialog" data-ui-sdk-icons="used"></script>
```

Then run:

```bash
node ~/.agents/skills/html-deliverable/ui-sdk-bundle.mjs src.html slug-v1.html
```

The helper:

- installs pinned `@ui-sdk/core`, `@ui-sdk/web`, `esbuild` and `lucide-static`
  into `~/.cache/html-deliverable/ui-sdk` on first use (never into the repo),
- validates component and icon names (`--list` prints the 57 components and
  the utility exports),
- bundles the selected `@ui-sdk/web/<name>` entries plus the root namespace as
  one minified classic IIFE script `window.UISDK` + registered custom elements
  (so it runs from `file://`, no module server needed),
- inlines the Lucide sprite as `<svg data-ui-sdk-icons style="display:none">`
  with `lucide-*` symbol ids, `.ui-icon` CSS, and `window.uiIcon()`,
- replaces the marker script and injects, in order: the small `ui-sdk` layer
  declaration, the whole `@ui-sdk/web/browser/web.css` default component sheet
  (minified), and a small unlayered house theme that maps every `--ui-*` token
  to `--bg`/`--surface`/`--ink-body`/`--muted`/`--border`/`--accent`/
  `--on-accent` with `--ui-radius:0px`, `--ui-shadow:none`, the mono font and
  the 1px accent `:focus-visible` ring,
- writes a single self-contained file with no external requests.

The output is the deliverable: open it from `file://`, show it, or publish it
to Magpie. Never use the `https://ui-sdk.dev/web@0.js` CDN loader, module
imports, `web.css`, or external fonts/icons in a deliverable; those break
offline/file:// and artifact self-containment.

For component docs and markup, read what ships in the cache:

```
~/.cache/html-deliverable/ui-sdk/node_modules/@ui-sdk/web/docs/llms.txt
~/.cache/html-deliverable/ui-sdk/node_modules/@ui-sdk/web/docs/components/<name>.md
```

Use `type="button"` on buttons inside triggers/closes so they do not submit a
surrounding form.

## Styling

The helper inlines `layer.css`, `browser/web.css` and the house theme, so
buttons, inputs, selects, switches, tabs, sliders, dialogs and toasts arrive
uniform (28px controls) and house-coloured without writing per-part CSS. Your
own unlayered CSS always wins over the `ui-sdk` layer; override only layout and
what web.css leaves open. Style the parts with the house tokens by element tag
and `data-slot`/state attributes:

```css
ui-combobox-input{display:block;border:1px solid var(--border);background:var(--surface)}
ui-combobox-input input{font:inherit;color:var(--ink-body);background:transparent;border:0}
ui-combobox-content{background:var(--bg);border:1px solid var(--border);padding:4px}
ui-combobox-item[data-highlighted]{background:var(--surface)}
ui-combobox-item[data-selected]{color:var(--accent)}
```

Rules that matter:

- **Do not set `position`, `transform`, `inset`, or `z-index` on
  `ui-dialog-content`, `ui-popover-content`, `ui-menu-content`,
  `ui-select-content`, etc.** They render in the browser top layer and UI SDK
  positions them. Set width, background, border and padding only. For a modal
  dialog, style `ui-dialog-backdrop` (fixed, inset 0, translucent) or
  `::backdrop` if you omit the backdrop part.
- Popups expose `--anchor-width` and `--available-height` for sizing.
- The house style's global `:focus-visible{outline:1px solid var(--accent);...}`
  still applies; do not add per-component focus rings.
- Icons: all Lucide icons ship inline in the sprite; no external icon package
  or font. House rule is 20px standalone, 18px embedded, `stroke-width:1.75`.
  Static markup: `<svg class="ui-icon ui-icon--sm" width="18" height="18"
  viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75"
  stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><use
  href="#lucide-check"></use></svg>`. JS: `uiIcon("sparkles", { size: 18 })`
  returns an SVG element; `uiIcon.svg(name, opts)` returns its HTML string
  (handy inside template literals or UI SDK item icon parts). Add
  `{ label: "..." }` when the icon is the only content of a control; otherwise
  it is `aria-hidden`. `uiIcon` defaults to 20px. Icon names are files in
  `lucide-static/icons` without `.svg`; use `data-ui-sdk-icons="used"` to
  keep only referenced ones.
- Keep border radius 0, borders 1px, no gradients; hover/focus states use the
  house tokens.
- **Single focus indicator**: the generated theme suppresses the outer outline
  on inputs/triggers whose border turns accent on focus (no double orange
  box); other controls keep the 1px accent `:focus-visible` ring.
- **Do not add text glyphs to parts web.css draws**: leave
  `ui-*-item-indicator` and `ui-*-trigger` empty (or supply your own `<svg>`);
  web.css renders the check/chevron via `::before`/`::after` when no SVG is
  present. Putting `✓` inside the indicator produces a double check.
- Put `hidden` on initially closed `*-content` / backdrop parts so they do not
  flash before the elements upgrade (as in the UI SDK docs).

## State and events

HTML attributes set initial state: `default-value`, `default-open`,
`default-checked`, `default-pressed`, `multiple`, `disabled`, `read-only`.
Once upgraded, read/write live properties (`box.value`, `popover.open`).
Programmatic writes do not fire events; user/agent changes fire lowercase
events that do **not** bubble; listen on the root element:

```js
const box = document.getElementById("framework");
box.addEventListener("valuechange", (ev) => {
  // ev.detail.value is a string, or an array with `multiple`, or null
});
popover.addEventListener("openchange", (ev) => { /* ev.detail.value */ });
```

Call `event.preventDefault()` in the listener to reject a change. For the
deliverable contract, wire changes into your export/state code and save to
`localStorage` exactly as the main skill requires; UI SDK does not replace
section comments, quotes, the catch-all box, or the export button.

## Magpie artifacts

The built file works unchanged as an artifact: publish it directly with
`publish_artifact` (single HTML, no side files needed). The inline classic
script upgrades the custom elements inside Magpie's CSP sandbox; no CDN or
package install happens at view time. Artifact capabilities (`claude.use("db")`,
`"artifact"`, `"room"`, `"user"`) can be combined with UI SDK components in the
same page. Keep the bundle inline even for artifacts, so remote viewing does
not depend on the viewer's internet access or external CSP allowances.

Example: the built `ui-sdk-example.src.html` was published and verified as an
artifact and from `file://`: combobox typed filter and selection,
`valuechange`, dialog open/close and popover open all worked with the inline
bundle.

## Verification

Add these checks to the main checklist when UI SDK is used:

- [ ] Output is one file; no `http(s)://` script/link/module requests; opens
      from `file://` with a clean console
- [ ] `customElements.get("ui-combobox")` (and each used component) is defined
- [ ] Keyboard path works: Tab reaches the control, Arrow keys move, Enter
      selects, Escape closes; focus returns to the trigger
- [ ] Every part uses house tokens (border radius 0, 1px focus ring, no
      gradients); popup content is not mispositioned by a `position` override
- [ ] State survives reload (localStorage) and the export button still yields
      plain-text feedback per the main skill
- [ ] Artifact (if published): page loads through the normal URL with
      capabilities granted; the same components upgrade and behave

## Troubleshooting

- **Custom elements stay inert / plain children**: the bundled marker script
  is missing, was moved after your app script, or the component name was not
  in `data-ui-sdk`. Check `customElements.get("ui-...")` and the build output.
- **Plain ugly controls (unstyled browser look)**: `data-ui-sdk-web-css` is
  missing from the output; rebuild with the helper so `web.css` is inlined.
- **Double border or double check**: a text glyph was put inside a part that
  web.css draws (`ui-combobox-trigger`, `ui-*-item-indicator`), or a custom
  rule re-added an outline on an input that already changes border colour.
  Leave drawn parts empty; let the generated theme handle focus.
- **Popup appears at a wrong place**: a CSS rule set `position`/`transform`
  on `ui-*-content`. Remove it; only size and paint it.
- **Popup clipped or behind content**: UI SDK uses the top layer; style the
  backdrop and content, never fight its positioning.
- **Bundle too large**: the bare marker is ~1.6 MB (all components + all
  icons). Narrow with `data-ui-sdk="combobox,dialog"` and
  `data-ui-sdk-icons="used|none|name,..."`; a 1-2 component page with used
  icons is roughly 300-350 KB. The shared core is the bulk.
- **Icon missing**: the name is not in Lucide's `icons/*.svg`, or the sprite
  was omitted (`data-ui-sdk-icons="none"`) or not included by `"used"`
  (dynamic names built at runtime need to be listed explicitly or use `all`).
- **Docs/API drift**: versions are pinned (`VERSIONS` in
  `ui-sdk-bundle.mjs`). Bump `@ui-sdk/core`, `@ui-sdk/web`, `esbuild` and
  `lucide-static` together deliberately, rebuild the example and rerun
  verification.
