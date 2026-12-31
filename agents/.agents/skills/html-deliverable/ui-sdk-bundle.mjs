#!/usr/bin/env node
/**
 * Bundle UI SDK web components (and Lucide icons) into one self-contained
 * deliverable HTML. Output opens from file:// and can be published as a
 * Magpie artifact: no network, no modules, no CDN.
 *
 * Usage:
 *   node ui-sdk-bundle.mjs src.html out.html
 *   node ui-sdk-bundle.mjs --list
 *
 * Source marker (empty script):
 *   <script data-ui-sdk></script>                 all 61 exports + root API
 *   <script data-ui-sdk="all"></script>           same
 *   <script data-ui-sdk="combobox,command"></script>  only those components
 *
 * Icons are Lucide, inlined as an SVG sprite (all 2553 by default):
 *   data-ui-sdk-icons="all"          default
 *   data-ui-sdk-icons="none"         omit sprite + helper
 *   data-ui-sdk-icons="used"         only names referenced in this source
 *   data-ui-sdk-icons="check,x,star" only those icons
 */
import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { spawnSync } from "node:child_process";

const VERSIONS = {
  "@ui-sdk/core": "0.1.0-beta.26",
  "@ui-sdk/web": "0.1.0-beta.26",
  "esbuild": "0.28.2",
  "lucide-static": "1.98.0",
};

const cacheDir = join(process.env.XDG_CACHE_HOME || join(homedir(), ".cache"), "html-deliverable", "ui-sdk");

function fail(msg) {
  console.error(`ui-sdk-bundle: ${msg}`);
  process.exit(1);
}

function ensureDeps() {
  mkdirSync(cacheDir, { recursive: true });
  const pkgFile = join(cacheDir, "package.json");
  const want = {
    name: "html-deliverable-ui-sdk",
    private: true,
    type: "module",
    dependencies: VERSIONS,
  };
  let needInstall = !existsSync(pkgFile);
  if (!needInstall) {
    try {
      const have = JSON.parse(readFileSync(pkgFile, "utf8"));
      for (const [n, v] of Object.entries(VERSIONS)) {
        if (have.dependencies?.[n] !== v) needInstall = true;
      }
    } catch {
      needInstall = true;
    }
  }
  if (needInstall) {
    writeFileSync(pkgFile, JSON.stringify(want, null, 2) + "\n");
    console.error(`ui-sdk-bundle: installing pinned packages into ${cacheDir} ...`);
    const r = spawnSync(
      "npm",
      ["install", "--prefix", cacheDir, "--no-audit", "--no-fund", "--loglevel=error"],
      { stdio: ["ignore", "ignore", "inherit"] },
    );
    if (r.status !== 0) fail("npm install failed");
  }
  return createRequire(pkgFile);
}

function webPkg() {
  return JSON.parse(readFileSync(join(cacheDir, "node_modules/@ui-sdk/web/package.json"), "utf8"));
}

function exportNames() {
  return Object.keys(webPkg().exports)
    .filter((k) => /^\.\/[a-z0-9-]+$/.test(k))
    .map((k) => k.slice(2));
}

function listComponents() {
  return exportNames().filter((n) =>
    existsSync(join(cacheDir, "node_modules/@ui-sdk/web/dist/entries", n + ".js")),
  );
}

// sprite symbols, already id-prefixed with lucide-
function loadIconSymbols() {
  const file = join(cacheDir, "node_modules/lucide-static/sprite.svg");
  const sprite = readFileSync(file, "utf8");
  const map = new Map();
  const re = /<symbol id="([a-z0-9-]+)"[\s\S]*?<\/symbol>/g;
  let m;
  while ((m = re.exec(sprite))) {
    const symbol = m[0].replace(/^<symbol id="/, '<symbol id="lucide-');
    map.set(m[1], symbol);
  }
  return map;
}

function usage() {
  console.log(`Usage: node ui-sdk-bundle.mjs <input.html> <output.html>
       node ui-sdk-bundle.mjs --list

Source marker (empty script; content is replaced):
  <script data-ui-sdk></script>                    all components + root API
  <script data-ui-sdk="combobox,dialog"></script>   only those components
  <script data-ui-sdk="all"></script>              same as empty

Optional icons attribute on the marker or <html>/<head>/<body>:
  data-ui-sdk-icons="all"    all ${loadIconSymbols ? "Lucide icons" : "icons"} (default)
  data-ui-sdk-icons="none"   no sprite
  data-ui-sdk-icons="used"   only icons referenced in the source
  data-ui-sdk-icons="check,x,star"

Output: one self-contained HTML with one classic inline script, the ui-sdk CSS
layer, a hidden inline SVG sprite and window.uiIcon().
Packages (pinned) cached in ${cacheDir}`);
}

const args = process.argv.slice(2);

if (args.length === 0 || args.includes("--help") || args.includes("-h")) {
  usage();
  process.exit(args.length === 0 ? 1 : 0);
}

if (args[0] === "--list") {
  ensureDeps();
  const all = exportNames();
  const comps = listComponents();
  console.log(comps.join("\n"));
  const extra = all.filter((n) => !comps.includes(n));
  if (extra.length) console.log(`# utilities: ${extra.join(", ")}`);
  process.exit(0);
}

if (args.length < 2) fail("Need <input.html> and <output.html>.");
const [inputPath, outputPath] = args;
if (!existsSync(inputPath) || !statSync(inputPath).isFile()) fail(`No such file: ${inputPath}`);

const require = ensureDeps();
const esbuild = require("esbuild");
const available = exportNames();
const components = listComponents();
const iconsAll = loadIconSymbols();

const src = readFileSync(inputPath, "utf8");
const scriptRe =
  /<script\b([^>]*\bdata-ui-sdk(?![-a-z0-9_])(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?[^>]*)>\s*<\/script>/gi;
const markers = [];
let m;
while ((m = scriptRe.exec(src))) {
  const rawAttrs = m[1];
  const value = (m[2] ?? m[3] ?? m[4] ?? "").trim();
  const iconsAttr = /\bdata-ui-sdk-icons\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/i.exec(rawAttrs);
  markers.push({
    index: m.index,
    len: m[0].length,
    rawAttrs,
    value,
    icons: (iconsAttr?.[1] ?? iconsAttr?.[2] ?? iconsAttr?.[3] ?? "").trim(),
  });
}
if (!markers.length) {
  fail('No marker found. Put an empty <script data-ui-sdk></script> (all) or <script data-ui-sdk="combobox,dialog"></script> in the source.');
}

let selected = null; // null = all
let iconSpec = markers.find((x) => x.icons)?.icons || null;
for (const mk of markers) {
  if (!mk.value || mk.value.toLowerCase() === "all") {
    selected = null;
    continue;
  }
  const names = mk.value
    .split(/[,\s]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  if (names.includes("all")) {
    selected = null;
    continue;
  }
  for (const n of names) {
    if (!available.includes(n)) {
      fail(`Unknown UI SDK entry "${n}". Run --list, or see ${join(cacheDir, "node_modules/@ui-sdk/web/docs/llms.txt")}`);
    }
  }
  selected = selected === null ? names : [...new Set([...selected, ...names])];
}
const importNames = selected ?? available;
const allComponents = importNames.length === available.length;

// resolve icons
if (!iconSpec) {
  const scopeAttr = /\bdata-ui-sdk-icons\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/i.exec(
    /<html\b[^>]*>/i.exec(src)?.[0] || "",
  );
  iconSpec = (scopeAttr?.[1] ?? scopeAttr?.[2] ?? scopeAttr?.[3] ?? "all").trim() || "all";
}
let iconSymbols = null;
if (iconSpec.toLowerCase() !== "none") {
  if (iconSpec.toLowerCase() === "all") {
    iconSymbols = [...iconsAll.values()];
  } else {
    let names;
    if (iconSpec.toLowerCase() === "used") {
      const re =
        /\bdata-lucide\s*=\s*["']([a-z0-9-]+)["']|#lucide-([a-z0-9-]+)\b|uiIcon(?:\.svg)?\(\s*["']([a-z0-9-]+)["']/g;
      names = [];
      let u;
      while ((u = re.exec(src))) names.push(u[1] || u[2] || u[3]);
      names = [...new Set(names)];
    } else {
      names = iconSpec
        .split(/[,\s]+/)
        .map((s) => s.trim())
        .filter(Boolean);
    }
    if (!names.length) fail('data-ui-sdk-icons="used" found no icon names in the source.');
    iconSymbols = [];
    for (const n of names) {
      if (!iconsAll.has(n)) {
        fail(`Unknown Lucide icon "${n}". Names are the files in lucide-static/icons (without .svg).`);
      }
      iconSymbols.push(iconsAll.get(n));
    }
  }
}

const entry = [
  `import * as UISDK from "@ui-sdk/web";`,
  `globalThis.UISDK = UISDK;`,
  ...importNames.map((n) => `import "@ui-sdk/web/${n}";`),
].join("\n");

const built = await esbuild.build({
  stdin: { contents: entry, resolveDir: cacheDir, loader: "ts", sourcefile: "ui-sdk-entry.ts" },
  bundle: true,
  format: "iife",
  target: "es2020",
  minify: true,
  write: false,
  legalComments: "inline",
  logLevel: "silent",
});

const iconRuntime = `
;(function(){
  if (globalThis.uiIcon) return;
  var NS = "http://www.w3.org/2000/svg";
  function icon(name, opts) {
    opts = opts || {};
    name = String(name).replace(/^lucide-/, "");
    var size = opts.size || 20;
    var svg = document.createElementNS(NS, "svg");
    svg.setAttribute("class", "ui-icon" + (opts.className ? " " + opts.className : ""));
    svg.setAttribute("width", size); svg.setAttribute("height", size);
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none"); svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", opts.strokeWidth || 1.75);
    svg.setAttribute("stroke-linecap", "round"); svg.setAttribute("stroke-linejoin", "round");
    if (opts.label) { svg.setAttribute("role", "img"); svg.setAttribute("aria-label", opts.label); }
    else svg.setAttribute("aria-hidden", "true");
    var use = document.createElementNS(NS, "use");
    use.setAttribute("href", "#lucide-" + name);
    svg.appendChild(use);
    return svg;
  }
  icon.svg = function (name, opts) { return icon(name, opts).outerHTML; };
  globalThis.uiIcon = icon;
})();`;

const js = (built.outputFiles[0].text + (iconSymbols ? iconRuntime : "")).replace(/<\/script/gi, "<\\/script");

const layerCss = readFileSync(join(cacheDir, "node_modules/@ui-sdk/core/dist/layer.css"), "utf8").replace(
  /<\/style/gi,
  "<\\/style",
);
const rawWebCss = readFileSync(join(cacheDir, "node_modules/@ui-sdk/web/browser/web.css"), "utf8");
const webCssMin = (
  await esbuild.transform(rawWebCss, { loader: "css", minify: true, legalComments: "inline" })
).code.replace(/<\/style/gi, "<\\/style");
const iconCss = `.ui-icon{display:inline-block;flex:none;vertical-align:-0.125em;color:currentColor;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}`;
// House theme: UI SDK's default look, recoloured from the page's house tokens.
// Unlayered so it beats the layered web.css rules; --ui-radius:0 keeps the
// square house language.
const themeCss = `:root,html[data-mode="light"]{color-scheme:light;--ui-background:var(--bg,#faf5ec);--ui-foreground:var(--ink-body,#1a1a1a);--ui-muted:var(--surface,#f4ecdf);--ui-muted-foreground:var(--muted,#4d4947);--ui-border:var(--border,#202020);--ui-input:var(--border,#202020);--ui-primary:var(--accent,#e07000);--ui-primary-foreground:var(--on-accent,#000000);--ui-destructive:var(--removed,#c2334a);--ui-ring:var(--accent,#e07000);--ui-ring-border:var(--accent,#e07000);--ui-overlay:rgba(0,0,0,.55);--ui-shadow:none;--ui-radius:0px;--ui-spacing:.25rem;--ui-font-size:14px;--ui-line-height:1.55;--ui-font-sans:var(--mono,ui-monospace,SFMono-Regular,Menlo,monospace);--ui-font-mono:var(--mono,ui-monospace,SFMono-Regular,Menlo,monospace)}
html[data-mode="dark"]{color-scheme:dark}
:focus-visible{outline:1px solid var(--accent,#e07000);outline-offset:3px}
/* one visible focus indicator: controls whose border turns accent on focus
   drop the extra outline, so there is never a double orange border */
:is([data-slot="input"],[data-slot="textarea"],[data-slot="combobox-input"],[data-slot="autocomplete-input"],[data-slot="trigger-menu-input"],[data-slot="select-trigger"]):focus-visible,
:is([data-slot="date-input"],[data-slot="time-input"],[data-slot="password-input"],[data-slot="input-group"]):has(:focus-visible),
:is([data-slot="date-input"],[data-slot="time-input"],[data-slot="password-input"],[data-slot="input-group"]) :focus-visible,
[data-slot="otp-input"] [data-active]{outline:none}
[data-slot="select-trigger"]:is(:focus-visible,[data-open]){border-color:var(--accent,#e07000)}`;

let html = src;

// Inject styles right after <head> (layer first so authored CSS wins).
let styles = "";
if (!/data-ui-sdk-layer/.test(html)) {
  styles += `<style data-ui-sdk-layer>${layerCss}</style>`;
}
if (iconSymbols && !/data-ui-sdk-icons-css/.test(html)) {
  styles += `<style data-ui-sdk-icons-css>${iconCss}</style>`;
}
if (!/data-ui-sdk-web-css/.test(html)) {
  styles += `<style data-ui-sdk-web-css>${webCssMin}</style>`;
}
if (!/data-ui-sdk-theme/.test(html)) {
  styles += `<style data-ui-sdk-theme>${themeCss}</style>`;
}
if (styles) {
  const headRe = /<head\b[^>]*>/i;
  if (headRe.test(html)) html = html.replace(headRe, (h) => h + styles);
  else html = styles + html;
}

// Inject the hidden sprite at the top of <body>.
if (iconSymbols) {
  const sprite = `<svg xmlns="http://www.w3.org/2000/svg" data-ui-sdk-icons style="display:none" aria-hidden="true"><defs>${iconSymbols.join("")}</defs></svg>`;
  const bodyRe = /<body\b[^>]*>/i;
  if (bodyRe.test(html)) html = html.replace(bodyRe, (b) => b + sprite);
  else html = sprite + html;
}

// Replace the first marker script with the bundle; drop any extras.
let first = true;
html = html.replace(
  /<script\b([^>]*\bdata-ui-sdk(?![-a-z0-9_])(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?[^>]*)>\s*<\/script>/gi,
  (_tag, rawAttrs) => {
    if (!first) return "";
    first = false;
    const attrs = rawAttrs.replace(/\btype\s*=\s*("module"|'module'|module)/gi, "").trim();
    return `<script${attrs ? " " + attrs : ""}>${js}</script>`;
  },
);

writeFileSync(outputPath, html);

const compLabel = allComponents
  ? `all ${available.length} exports`
  : importNames.join(", ");
const iconLabel = iconSymbols ? `${iconSymbols.length} lucide icons` : "no icons";
const kb = (n) => `${Math.round(n / 1024)} KB`;
console.log(
  `UI SDK bundled: ${compLabel} + ${iconLabel} -> ${outputPath} ` +
    `(script ${kb(Buffer.byteLength(js))}, icons ${kb(Buffer.byteLength(iconSymbols ? iconSymbols.join("") : ""))}, file ${kb(Buffer.byteLength(html))})`,
);
console.log(`Docs: ${join(cacheDir, "node_modules/@ui-sdk/web/docs/llms.txt")}`);
