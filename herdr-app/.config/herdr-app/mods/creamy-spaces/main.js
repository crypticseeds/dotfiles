// Workspace spaces: stable colored avatars, worktrees under their checkout,
// grouped by machine when more than one is known. After a space's name, the repo
// its first terminal is in now, only where unusual: branch, ahead/behind. Agent state lives in the agents list, not here. Click to
// switch, right-click for its menu, drag to reorder.

import { View, div, svg } from "gpui-kit";
import { v_flex, h_flex, ScrollHandle } from "gpui-base";
import { spaces, machines, panes, run, openOverlay, exec, hc, theme, shared, setShared, watchFolder, window, layout, layoutOptions } from "herdr";

function find(node, id) {
  if (node?.id === id) return node;
  for (const child of node?.children ?? []) {
    const found = find(child, id);
    if (found) return found;
  }
  return null;
}

// The sidebar's rail goes by its width, not a flag: dragging its edge narrows it too.
const narrow = () => (find(layout(), "sidebar")?.size?.px ?? Infinity) < 160;
// A rail wider than the collapsed 44px has room for an icon beside each number.
const roomy = () => (find(layout(), "sidebar")?.size?.px ?? 0) >= 72;
// From 110px the name fits (it takes the number's place); from 130px both fit.
const named = () => (find(layout(), "sidebar")?.size?.px ?? 0) >= 110;
const numbered = () => !named() || (find(layout(), "sidebar")?.size?.px ?? 0) >= 130;
// A machine's CPU/MEM: one line from 210px, MEM under CPU from 100px, letters below that.
const loadMode = () => {
  const w = find(layout(), "sidebar")?.size?.px ?? 0;
  return w >= 210 ? "line" : w >= 100 ? "stack" : "rail";
};

// Where a space is now: its first terminal's live folder, else where it was made.
// `ps`: panes(), read once by the caller (each read copies every pane).
function place(s, ps) {
  const tabs = new Set((s.tabs ?? []).map((c) => c.id));
  return ps.find((p) => tabs.has(p.tab) && p.cwd)?.cwd || s.folder;
}
const rowHeight = ({ tree }) => (tree ? 28 : 30);
const where = (s, ps) => JSON.stringify([s.machine ?? null, place(s, ps)]);
const base = (path) => path.replace(/\/+$/, "").split("/").pop();
// Changes made outside Herdr (an editor's save, a commit in another app): looked
// for this often, in repos the list shows, while the window is in front.
const FALLBACK = 60000;

// What a stored color name looks like on an avatar (the same in every mod
// that draws space avatars): one strong color per hue, light and dark alike.
const MARK = { ansi6: "#22a99a", ansi3: "#e3814f", ansi4: "#5b8def", ansi5: "#8b7cf6", ansi2: "#3fae6a", ansi1: "#d9649a" };
const lettersOn = () => layoutOptions().space_marks === "letter";
// Keep the whole leading emoji in the avatar (same rule in spaces and picker).
const EMOJI = /^(?:[#*0-9]\uFE0F?\u20E3|\p{Regional_Indicator}{2}|(?:\p{Emoji_Presentation}|(?=[\u{1F000}-\u{1FFFF}])\p{Extended_Pictographic}|\p{Extended_Pictographic}(?=\uFE0F)|\p{Emoji_Modifier_Base}(?=\p{Emoji_Modifier}))\uFE0F?[\p{Emoji_Modifier}\u{E0020}-\u{E007F}]*(?:\u200D\p{Extended_Pictographic}\uFE0F?\p{Emoji_Modifier}?)*)(?![\p{Grapheme_Extend}\p{Emoji_Modifier}\u200D])/u;
const spaceEmoji = (name) => EMOJI.exec(name)?.[0];

// A space speaks up only when something in it needs you.
export function glyph(status) {
  return status === "blocked" || status === "done" ? "●" : "·";
}

export function tone(t, status) {
  return t[status] ?? t.unknown;
}

// A machine's CPU and memory, drawn under its heading like herdr-gui's sidebar: CPU as a graph
// of recent samples, memory as a bar, colored white, yellow from 50% and red from 80%. Hover for
// details. Reads /proc (here, or over ssh with `on`), so a machine shows only when it runs Linux.

const SAMPLES = 16;

class Load {
  constructor(machine) {
    this.on = machine; // null: this computer
    this.cpu = [];
    this.prev = null;
    this.info = null;
  }

  async sample() {
    // One command prints everything, here or on another machine.
    const r = await exec("sh", ["-c", "cat /proc/stat; echo @@; cat /proc/meminfo; echo @@; cat /proc/loadavg; " +
      "echo @@; cat /proc/uptime; echo @@; df -B1 --output=size,avail /"], { on: this.on }).catch(() => null);
    const [stat, mem, load, up, disk] = (r?.stdout ?? "").split("@@\n");
    if (!stat || !mem) return this.down();

    const t = stat.split("\n")[0].trim().split(/\s+/).slice(1).map(Number);
    const idle = t[3] + (t[4] || 0);
    const total = t.reduce((a, b) => a + b, 0);
    if (this.prev) {
      const dt = total - this.prev.total;
      const pct = dt > 0 ? Math.round(100 * (1 - (idle - this.prev.idle) / dt)) : 0;
      this.cpu = [...this.cpu, pct].slice(-SAMPLES);
    }
    this.prev = { idle, total };

    const kb = (k) => Number((mem.match(new RegExp(`^${k}:\\s+(\\d+)`, "m")) || [])[1] || 0) * 1024;
    const memTotal = kb("MemTotal"), memUsed = memTotal - kb("MemAvailable");
    const [size, avail] = ((disk || "").trim().split("\n")[1] || "").trim().split(/\s+/).map(Number);
    this.info = {
      cores: (stat.match(/^cpu\d+ /gm) || []).length,
      load: (load || "").split(" ").slice(0, 3).join(" "),
      memTotal, memUsed,
      diskSize: size || 0, diskFree: avail || 0,
      uptime: Number((up || "0").split(" ")[0]),
    };
  }

  // Unreachable: CPU and memory read 0 until it answers again.
  down() {
    this.cpu = [...this.cpu, 0].slice(-SAMPLES);
    this.prev = null;
    if (this.info) this.info = { ...this.info, memUsed: 0 };
  }

  tooltip() {
    const i = this.info;
    const title = this.on ?? "This machine";
    if (!i) return title;
    const gb = (b) => (b / 2 ** 30).toFixed(1);
    const h = Math.floor(i.uptime / 3600), m = Math.floor((i.uptime % 3600) / 60);
    const up = h >= 24 ? `${Math.floor(h / 24)}d ${h % 24}h` : `${h}h ${m}m`;
    const lines = [
      title,
      `CPU ${this.cpu.at(-1) ?? 0}% of ${i.cores} cores · load ${i.load}`,
      `Memory ${gb(i.memUsed)} GB of ${gb(i.memTotal)} GB (${Math.round(100 * i.memUsed / i.memTotal)}%)`,
    ];
    if (i.diskSize) {
      lines.push(`Disk ${Math.round(i.diskFree / 1e9)} GB free of ${Math.round(i.diskSize / 1e9)} GB ` +
        `(${Math.round(100 * (1 - i.diskFree / i.diskSize))}% used)`);
    }
    lines.push(`Up ${up}`);
    return lines.join("\n");
  }

  // mode: "line" (one line), "stack" (MEM under CPU) or "rail" (a letter and the percentage).
  view(t, mode) {
    if (!this.info) return null;
    const level = (v) => (v >= 80 ? t.ansi1 : v >= 50 ? t.ansi3 : t.foreground);
    const cpu = this.cpu.at(-1) ?? 0;
    const memPct = Math.round(100 * this.info.memUsed / this.info.memTotal);
    const key = this.on ?? "local";
    const samples = [...Array(SAMPLES - this.cpu.length).fill(0), ...this.cpu];
    const graph = h_flex().flex_1().min_w(0).h(10).gap(1).items_end().children(
      samples.map((v, n) => div().id(`cpu-${key}-${n}`).flex_1().h(Math.max(1, Math.round(v / 10))).bg(level(v))));
    const bar = div().flex_1().min_w(0).h(4).rounded(2).bg(t.raised).child(
      div().h_full().w(`${memPct}%`).rounded(2).bg(level(memPct)));
    // Fixed width, right-aligned: the percentages end at the same edge on every machine.
    const pct = (v) => h_flex().w(32).flex_none().justify_end().text_color(level(v)).child(`${v}%`);
    const label = (s) => div().w(28).flex_none().text_color(t.foreground).child(s);
    const cpuRow = [label("CPU"), graph, pct(cpu)];
    const memRow = [label("MEM"), bar, pct(memPct)];

    let inner;
    if (mode === "rail") {
      const short = (s, v) => h_flex().gap(2).children([div().text_color(t.foreground).child(s), pct(v).w("auto")]);
      inner = v_flex().gap(2).py(3).items_center().text_size(10).children([short("C", cpu), short("M", memPct)]);
    } else if (mode === "stack") {
      inner = v_flex().gap(2).py(3).children([h_flex().gap(4).items_center().children(cpuRow),
        h_flex().gap(4).items_center().children(memRow)]);
    } else {
      inner = h_flex().h(22).gap(4).items_center().children([...cpuRow, ...memRow]);
    }
    // The tooltip sits on an inner row with a hover style, like the shipped mods' tooltips.
    return h_flex().flex_none().px(mode === "rail" ? 2 : 6).items_center().child(
      inner.id(`load-${key}`).flex_1().px(mode === "rail" ? 0 : 6).rounded(6)
        .when(mode !== "rail", (el) => el.text_size(12))
        .hover((s) => s.bg(t.hover)).tooltip(this.tooltip()));
  }
}

export default class Spaces extends View {
  init(_props, cx) {
    this.git = {}; // where() -> { name, branch, ahead, behind, repo, linked }, null: not a repo
    this.checked = {}; // where() -> when it was last looked at
    this.unsure = new Set(); // where()s git couldn't answer for (a machine away)
    this.pending = new Set(); // where()s to look at next
    this.busy = {}; // pane -> an agent working or a program in front of its shell
    this.ready = {}; // machine -> its layout was readable at the last look
    this.at = {}; // space -> its where() at the last look
    this.watching = new Set(); // local repos' git folders
    // Spaces made while this runs wait (at most a moment) for their git, so a
    // worktree appears under its repo instead of jumping there.
    this.shown = new Set(spaces().map((s) => s.id));
    this.born = {};
    this.pressed = null;
    this.over = null;
    this.scroll = ScrollHandle.new();
    this.bar = { visible: false, hover: false, top: 0, height: 0, overflow: false, offset: null, at: 0 };
    this.machines = [];
    this.folded = new Set(JSON.parse(localStorage.getItem("machines.folded") ?? "[]"));
    this.refreshMachines(cx);
    cx.timer.every(15000, cx => this.refreshMachines(cx));
    // `git status` walks the whole tree, on another machine a process there:
    // only when its answer could have changed (see `due`).
    cx.timer.every(250, (cx) => this.checkNew(cx));
    // CPU/MEM per machine: this computer every 2s, connected machines (over ssh) every 5s.
    this.loads = {};
    const sample = (names, cx) => cx.spawn(async (cx) => {
      await Promise.all(names.map((m) => (this.loads[m ?? "local"] ??= new Load(m)).sample()));
      cx.notify();
    });
    cx.timer.every(2000, (cx) => sample([null], cx));
    cx.timer.every(100, (cx) => this.scrollBar(cx));
    cx.timer.every(5000, (cx) => {
      for (const m of this.machines) if (m.state !== "connected") this.loads[m.name]?.down();
      sample(this.machines.filter((m) => m.state === "connected").map((m) => m.name), cx);
    });
  }

  scrollBar(cx) {
    let off, ch, vh;
    try {
      off = this.scroll.offset().y;
      ch = this.scroll.content_size().height;
      vh = this.scroll.viewport_size().height;
    } catch { return; }
    const now = Date.now();
    const b = this.bar;
    if (b.offset !== null && off !== b.offset) b.at = now;
    b.offset = off;
    const overflow = ch > vh + 1;
    const show = overflow && (b.hover || now - b.at < 1200);
    const thumb = overflow ? Math.max(24, Math.min(vh, vh * (vh / Math.max(ch, 1)))) : 0;
    const max = Math.max(1, ch - vh);
    const top = overflow ? Math.max(0, Math.min(vh - thumb, (off / max) * (vh - thumb))) : 0;
    const changed = overflow !== b.overflow || show !== b.visible || Math.abs(thumb - b.height) > 0.5 || Math.abs(top - b.top) > 0.5;
    b.overflow = overflow;
    b.visible = show;
    b.height = thumb;
    b.top = top;
    if (changed) cx.notify();
  }

  hoverBar(on, cx) {
    if (this.bar.hover === on) return;
    this.bar.hover = on;
    this.scrollBar(cx);
  }

  checkNew(cx) {
    const now = Date.now();
    const sp = spaces();
    for (const s of sp) if (!this.shown.has(s.id)) this.born[s.id] ??= now;
    const due = this.due(now, sp, panes());
    if (due.size) this.refreshGit(due, cx);
    if (sp.some((s) => !this.shown.has(s.id))) cx.notify();
  }

  // Places whose git could have changed: new ones (a new space, a cd), where a
  // command or an agent's turn just ended (a checkout, a commit, edits), those on
  // a machine that is back, and repos in view whose fallback is due.
  due(now, sp, ps) {
    // Moved there: what it knew of that place may be old.
    const at = {};
    for (const s of sp) at[s.id] = where(s, ps);
    const keys = new Set(Object.values(at).filter((k) => JSON.parse(k)[1]));
    const due = new Set([...keys].filter((k) => !(k in this.git)));
    for (const [id, k] of Object.entries(at)) if (this.at[id] && this.at[id] !== k && keys.has(k)) due.add(k);
    this.at = at;
    const spaceOf = {};
    for (const s of sp) for (const t of s.tabs ?? []) spaceOf[t.id] = s;
    const busy = {};
    for (const p of ps) {
      if (!p.terminal || !spaceOf[p.tab]) continue;
      busy[p.pane] = p.status === "working" || !(p.program?.shell || p.program?.agent);
      if (this.busy[p.pane] && !busy[p.pane]) this.sameRepo(at[spaceOf[p.tab].id], keys).forEach((k) => due.add(k));
    }
    this.busy = busy;
    for (const m of machines()) {
      const ready = m.layout === "ready";
      if (ready && this.ready[m.name] === false) for (const k of keys) if (JSON.parse(k)[0] === m.name) due.add(k);
      this.ready[m.name] = ready;
    }
    if (window().active) {
      for (const k of keys) {
        const asks = this.git[k] || this.unsure.has(k);
        if (asks && !this.folded.has(JSON.parse(k)[0]) && now - (this.checked[k] ?? 0) > FALLBACK) due.add(k);
      }
    }
    return due;
  }

  // `key` and the other places in its repo (a commit there moves their ahead/behind).
  sameRepo(key, keys) {
    const repo = this.git[key]?.repo;
    return [key, ...(repo ? [...keys].filter((k) => this.git[k]?.repo === repo) : [])];
  }

  refreshMachines(cx) {
    cx.spawn(async cx => {
      try { const r = await hc(["machine", "ls", "--json"]); if (r.code === 0) this.machines = (JSON.parse(r.stdout).machines ?? []).filter((m) => !m.temporary); } catch {}
      cx.notify();
    });
  }

  // One look at a time, each place once however often it was asked for meanwhile.
  refreshGit(keys, cx) {
    for (const k of keys) this.pending.add(k);
    if (this.refreshing) return;
    this.refreshing = true;
    cx.spawn(async (cx) => {
      while (this.pending.size) {
        const keys = [...this.pending];
        this.pending.clear();
        for (const key of keys) await this.check(key, cx);
      }
      const used = new Set(Object.values(this.git).filter(Boolean).map((g) => JSON.parse(g.repo)).filter(([on]) => !on).map(([, repo]) => repo));
      for (const repo of this.watching) if (!used.has(repo)) this.watching.delete(repo);
      this.refreshing = false;
      cx.notify();
    });
  }

  // One place's git: branch, ahead/behind, its repo.
  async check(key, cx) {
    const [on, cwd] = JSON.parse(key);
    this.checked[key] = Date.now();
    this.unsure.delete(key);
    try {
      // No optional locks: a status that touched the index would wake the watch again.
      // Writes nothing under .git (index lock, fsmonitor cookie): watch() would wake on it.
      const r = await exec("git", ["--no-optional-locks", "-c", "core.fsmonitor=false", "status", "--porcelain=v2", "--branch"], { cwd, on });
      if (r.code !== 0) {
        // Only git's own "no" is remembered as no repo; anything else is asked again.
        if (!/not a git repository/i.test(r.stderr)) this.unsure.add(key);
        this.git[key] = null;
        return;
      }
      // The repo's own .git folder names it; a worktree's top differs from it.
      const top = await exec("git", ["rev-parse", "--show-toplevel"], { cwd, on });
      const common = await exec("git", ["rev-parse", "--path-format=absolute", "--git-common-dir"], { cwd, on });
      const repo = common.stdout.trim();
      const name = repo.endsWith("/.git") ? base(repo.slice(0, -5)) : base(repo).replace(/\.git$/, "");
      const info = { name, branch: null, ahead: 0, behind: 0, repo: JSON.stringify([on, repo]), linked: repo !== `${top.stdout.trim()}/.git` };
      for (const line of r.stdout.split("\n")) {
        if (line.startsWith("# branch.head ")) info.branch = line.slice(14);
        else if (line.startsWith("# branch.ab ")) {
          const [a, b] = line.slice(12).split(" ");
          info.ahead = Math.abs(parseInt(a, 10)) || 0;
          info.behind = Math.abs(parseInt(b, 10)) || 0;
        }
      }
      this.git[key] = info;
      if (!on) this.watch(repo, cx);
    } catch {
      // Couldn't ask (the machine is away): keep what it showed, look again later.
      this.git[key] ??= null;
      this.unsure.add(key);
    }
  }

  watch(repo, cx) {
    if (this.watching.has(repo)) return;
    this.watching.add(repo);
    cx.spawn(async (cx) => {
      try {
        while (this.watching.has(repo)) {
          await watchFolder(repo);
          const mine = JSON.stringify([null, repo]);
          if (this.watching.has(repo)) this.refreshGit(Object.keys(this.git).filter((k) => this.git[k]?.repo === mine), cx);
        }
      } catch { this.watching.delete(repo); }
    });
  }

  menu(w) {
    // A popup is as tall as its items; height is only the most.
    openOverlay({ mod: "menu", kind: "popup", width: 200, height: 260, props: { tab: "space", target: { id: w.id } } });
  }

  // Spaces in order, each worktree space moved under its main checkout's.
  ordered() {
    const sp = spaces(), ps = panes();
    const ready = (w) => this.shown.has(w.id) || where(w, ps) in this.git || Date.now() - (this.born[w.id] ??= Date.now()) > 1500;
    for (const w of sp) if (!this.shown.has(w.id) && ready(w)) this.shown.add(w.id);
    const list = sp.map((w, i) => ({ w, i, g: this.git[where(w, ps)] ?? null })).filter((r) => this.shown.has(r.w.id));
    const mains = new Set(list.filter((r) => r.g && !r.g.linked).map((r) => r.g.repo));
    const nested = (r) => r.g?.linked && mains.has(r.g.repo);
    const out = [];
    const placed = new Set(); // repos whose worktrees are listed (under the first of its spaces)
    for (const r of list) {
      if (nested(r)) continue;
      out.push({ ...r, tree: null });
      if (!r.g || r.g.linked || placed.has(r.g.repo)) continue;
      placed.add(r.g.repo);
      const kids = list.filter((k) => nested(k) && k.g.repo === r.g.repo);
      kids.forEach((k, n) => out.push({ ...k, tree: n === kids.length - 1 ? "└─" : "├─" }));
    }
    return out;
  }

  // The rows, under a header per machine once one isn't this computer.
  grouped(t, collapsed) {
    const rows = this.ordered();
    const draw = (r) => (collapsed ? this.compact(r, t) : this.row(r, t));
    const remote = [...new Set([...rows.map(r => r.w.machine).filter(Boolean), ...this.machines.map(m => m.name)])].sort();
    const loading = m => {
      const layout = machines().find(k => k.name === m)?.layout;
      return layout === "loading" || (!layout && this.machines.some(k => k.name === m && k.state === "connected"))
        || spaces().some(s => (s.machine ?? null) === m && !this.shown.has(s.id));
    };
    const loadingRow = m => div().id(`machine-loading-${m ?? "local"}`).h(28).flex_none().px(8).text_size(12).text_color(t.dim).child(collapsed ? "…" : "Loading…");
    const load = (m) => this.loads[m ?? "local"]?.view(t, loadMode());
    if (!remote.length) return [load(null), ...(loading(null) && !rows.length ? [loadingRow(null)] : rows.map(draw))].filter(Boolean);
    const machineNames = [null, ...remote];
    return machineNames.flatMap((m) => {
      const mine = rows.filter((r) => (r.w.machine ?? null) === m);
      const machine = this.machines.find(k => k.name === m);
      const connected = !m || machine?.state === "connected";
      const folded = this.folded.has(m);
      const head = h_flex().id(`machine-${m ?? "local"}`).h(26).flex_none().px(collapsed ? 2 : 8).gap(7).items_center().text_size(11).text_color(t.dim)
        .cursor_pointer().hover(s => s.bg(t.hover))
        .on_click((_e, cx) => {
          folded ? this.folded.delete(m) : this.folded.add(m);
          localStorage.setItem("machines.folded", JSON.stringify([...this.folded]));
          cx.notify();
        })
        .child(svg(`mods/workspace-chrome/${m ? "server" : "monitor"}.svg`).size(13).flex_none())
        .when(!collapsed, el => el.child(div().flex_1().truncate().child(m ?? "This computer"))
          .when(!connected, el => el.child(div().flex_none().child((machine?.state ?? "asleep").replace(/_/g, " "))))
          .when(connected, el => el.child(div().id(`machine-add-${m ?? "local"}`).flex_none().px(4).rounded(4).hover(s => s.bg(t.hover).text_color(t.foreground))
            .on_click((_e, cx) => { cx.stop_propagation(); run("space.new", m ? { machine: m } : {}); }).child("+")))
          .child(div().size(6).rounded(3).flex_none().bg(connected ? t.ansi2 : t.dim))
          .child(svg(`mods/workspace-chrome/chevron-${folded ? "right" : "down"}.svg`).size(11).flex_none()));
      const empty = h_flex().id(`machine-new-${m ?? "local"}`).h(28).flex_none().px(8).gap(7).items_center().rounded(7)
        .text_size(12).text_color(t.dim).hover(s => s.bg(t.hover).text_color(t.foreground))
        .on_click(() => run("space.new", m ? { machine: m } : {}))
        .child(svg("mods/workspace-chrome/plus.svg").size(12)).when(!collapsed, el => el.child("New space there"));
      return [head, load(m), ...(folded ? [] : mine.length ? mine.map(draw) : [loading(m) ? loadingRow(m) : empty])].filter(Boolean);
    });
  }

  // Only what's unusual, after the name: "herdr \u00b7 spike \u21912 \u21931". The repo or
  // branch goes when the name already says it (a worktree is named after its branch),
  // and master/main go: nearly every space is on one.
  gitTail(g, tree, name, t) {
    const raw = g.branch ?? "detached";
    const same = (a) => a.toLowerCase() === name.toLowerCase();
    const branch = same(raw) || raw === "master" || raw === "main" ? "" : raw;
    const repo = tree || same(g.name) ? "" : g.name;
    const where = [repo, branch].filter(Boolean).join(" \u00b7 ");
    return h_flex()
      .flex_1()
      .min_w(0)
      .gap(5)
      .justify_end()
      .items_center()
      .text_size(11.5)
      .text_color(t.dim)
      .when(Boolean(where), (el) => el.child(div().min_w(0).truncate().child(where)))
      .when(g.ahead > 0, (el) => el.child(div().flex_none().text_color(t.ansi2).child(`\u2191${g.ahead}`)))
      .when(g.behind > 0, (el) => el.child(div().flex_none().text_color(t.ansi1).child(`\u2193${g.behind}`)));
  }

  row({ w, i, g, tree }, t) {
    const on = w.active;
    const colors = shared("space.colors") ?? {};
    const color = colors[w.id] ?? "ansi6";
    const fill = color.startsWith("#") ? color : (MARK[color] ?? t[color]);
    const emoji = spaceEmoji(w.name);
    const letters = lettersOn();
    return v_flex()
      .relative()
      .id(`space-${w.id}`)
      .px(8)
      .h(rowHeight({ tree }))
      .flex_none()
      .justify_center()
      .rounded(8)
      .when(on, (el) => el.bg(t.selected))
      .when(!on, (el) => el.hover((s) => s.bg(t.hover)))
      .when(this.pressed === i && this.over !== i, (el) => el.opacity(0.5))
      .when(this.pressed !== null && this.over === i && this.pressed !== i, (el) => el.child(
        div().absolute().left(0).right(0).h(2).bg(t.accent)
          .when(this.pressed < i, line => line.bottom(0))
          .when(this.pressed > i, line => line.top(0)),
      ))
      .on_mouse_down("left", () => {
        this.pressed = i;
        this.over = i;
      })
      .on_mouse_move((_e, cx) => {
        const source = spaces()[this.pressed];
        const over = source && (source.machine ?? null) === (w.machine ?? null) ? i : null;
        if (this.pressed !== null && this.over !== over) {
          this.over = over;
          cx.notify();
        }
      })
      .on_mouse_up("left", (_e, cx) => {
        const from = this.pressed;
        const over = this.over;
        this.pressed = null;
        this.over = null;
        if (from !== null && over === i && from !== i) run("space.move", { id: spaces()[from].id, index: i + 1 });
        else if (from === i) run("space.select", { id: w.id });
        cx.notify();
      })
      .on_mouse_down("right", () => this.menu(w))
      .child(
        h_flex()
          .gap(6)
          .items_center()
          // The space's number, as in the collapsed rail: what alt-N selects. A fixed column, also for worktree rows.
          .child(div().w(12).flex_none().whitespace_nowrap().text_center().text_size(12).text_color(on ? t.foreground : t.muted).child(String(i + 1)))
          .when(Boolean(tree), el => el.child(div().w(13).flex_none()).child(svg("mods/workspace-chrome/branch.svg").size(13).text_color(t.dim)))
          .when(!tree && letters, el => el.child(h_flex().size(18).flex_none().rounded(5).bg(fill).items_center().justify_center().text_size(10.5).font_bold().text_color("#ffffff").child([...w.name][0]?.toUpperCase() ?? "?")))
          .when(!tree && !letters, el => el.child(h_flex().w(emoji ? 13 : 9).flex_none().items_center().justify_center()
            .child(emoji ? div().text_size(13).child(emoji) : div().size(9).rounded(3).bg(fill))))
          .child(div().flex_shrink(0).max_w(150).truncate().text_color(t.foreground).child(w.name))
          .child(g ? this.gitTail(g, tree, w.name, t) : div().flex_1()),
      );
  }

  compact({ w, i, tree }, t) {
    const color = (shared("space.colors") ?? {})[w.id] ?? "ansi6";
    const fill = color.startsWith("#") ? color : (MARK[color] ?? t[color]);
    const emoji = spaceEmoji(w.name);
    return h_flex()
      .id(`space-${w.id}`)
      .h(26)
      .flex_none()
      .when(named(), (el) => el.px(8)).when(!named(), (el) => el.justify_center())
      .gap(6)
      .when(w.active, (el) => el.bg(t.raised))
      .hover((s) => s.bg(t.hover))
      .on_click(() => run("space.select", { id: w.id }))
      // Roomy rail: number before the mark, like the wide list (badge 16, number 12, status 14).
      // A worktree space shows the tree line in the badge slot, under its repo's badge.
      .when(numbered(), (el) => el.child(div().when(roomy(), (n) => n.w(12).flex_none().whitespace_nowrap().text_center())
        .text_color(w.active ? t.foreground : t.muted).child(String(i + 1))))
      .when(roomy() && !tree, (el) => el.items_center()
        .child(lettersOn()
          ? h_flex().size(16).flex_none().rounded(4).bg(fill).items_center().justify_center()
            .text_size(10).font_bold().text_color("#ffffff").child([...w.name][0]?.toUpperCase() ?? "?")
          : h_flex().size(16).flex_none().items_center().justify_center()
            .child(emoji ? div().text_size(13).child(emoji) : div().size(10).rounded(3).bg(fill))))
      .when(roomy() && Boolean(tree), (el) => el.items_center()
        .child(v_flex().w(16).h_full().flex_none()
          .child(div().w(8).h(13).ml(7).border_l(1.5).border_b(1.5).border_color(t.input)
            .when(tree === "\u2514\u2500", (line) => line.rounded_bl(6)))
          .when(tree !== "\u2514\u2500", (col) => col.child(div().w(8).h(13).ml(7).border_l(1.5).border_color(t.input)))))
      .when(named(), (el) => el.child(div().flex_1().min_w(0).truncate()
        .text_color(w.active ? t.foreground : t.muted).child(w.name)))
      .child(div().when(roomy(), (el) => el.w(14).flex_none().text_center())
        .text_color(tone(t, w.status)).child(glyph(w.status)));
  }

  render() {
    const t = theme();
    const collapsed = narrow();
    const palette = ["ansi6", "ansi3", "ansi4", "ansi5", "ansi2", "ansi1"];
    const sp = spaces();
    const ids = new Set(sp.map(p => p.id));
    const kept = Object.fromEntries(Object.entries(shared("space.colors") ?? {}).filter(([id]) => ids.has(id)));
    let changed = Object.keys(kept).length !== Object.keys(shared("space.colors") ?? {}).length;
    for (const p of sp) {
      if (kept[p.id] || p.name === "~") continue;
      const uses = c => Object.values(kept).filter(v => v === c).length;
      kept[p.id] = palette.reduce((best, c) => uses(c) < uses(best) ? c : best);
      changed = true;
    }
    if (changed) setShared("space.colors", kept);
    return v_flex().size_full().min_h(0).bg(t.chrome).text_size(13)
      .child(h_flex().h(31).pl(16).pr(10).items_center().justify_between().text_size(11.5).text_color(t.dim)
        .when(!collapsed, el => el.child("Spaces"))
        .child(div().id("space-new").size(26).flex_none().flex().items_center().justify_center().rounded(6).hover(s => s.bg(t.hover).text_color(t.foreground))
          .on_click(() => run("space.new")).child(svg("mods/workspace-chrome/plus.svg").size(14))))
      .child(v_flex().flex_1().min_h(0).relative()
        .on_hover((on, cx) => this.hoverBar(on, cx))
        .child(v_flex().id("spaces-scroll").size_full().px(8).pb(14).overflow_y_scroll().track_scroll(this.scroll)
          .on_mouse_up("left", (_e, cx) => { this.pressed = null; cx.notify(); })
          .children(this.grouped(t, collapsed)))
        .when(this.bar.visible, (el) => el.child(
          div().absolute().top(0).bottom(0).right(0).w(8)
            .child(div().absolute().top(0).bottom(0).left(3.5).w(1).bg(t.muted + "59"))
            .child(div().absolute().left(2).w(4).top(this.bar.top).h(this.bar.height).rounded_full().bg(t.muted)))));
  }
}
