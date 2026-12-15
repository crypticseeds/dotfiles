# Dotfiles

Personal configuration for macOS and Linux, deployed with GNU Stow. One
source of truth for shell, editor, terminal, and AI harness config (Claude
Code, Codex, Cursor, opencode, pi).

## Fresh machine

```sh
# macOS
xcode-select --install
git clone git@github.com:crypticseeds/dotfiles.git ~/dotfiles
cd ~/dotfiles && sh scripts/bootstrap.sh

# Ubuntu / Debian / Fedora
sudo apt install -y git   # or: sudo dnf install -y git
git clone git@github.com:crypticseeds/dotfiles.git ~/dotfiles
cd ~/dotfiles && sh scripts/bootstrap.sh
```

`bootstrap.sh` detects the OS, installs packages (`packages/Brewfile` on
macOS, `packages/apt.txt` / `packages/dnf.txt` on Linux), on Fedora also the niri
desktop (`scripts/niri.sh`), installs herdr and any missing AI harnesses
(`packages/harnesses.sh`), backs up conflicting distro defaults, and runs
`make install`.

If stow hits a conflict it aborts safely without changing anything: move the
conflicting file out of the way and rerun `make install`.

Already provisioned? Just run:

```sh
make install    # auto-detects OS, stows everything, runs health check
```

## Make targets

| Target | What it does |
|---|---|
| `make install` | Stow everything for this OS + `agents-sync` (fetch + link) + `doctor` |
| `make restow` | Re-stow after adding/removing files in packages |
| `make delete` | Remove all managed symlinks (safe; only touches links) |
| `make skills` | Regenerate per-skill links for claude/codex/hermes |
| `make agents-sync` | Fetch and link pinned skills, sync the shared MCPHub connections, and install missing Claude plugins |
| `make doctor` | Health check: links, skills, agents, credential scan, plus a drift report (`WARN drift:` lines, never changes the exit code) |
| `make niri` | Fedora: install the niri desktop (`packages/niri.txt`, Zed, Strata, Herdr UI) and stow its configs. See [docs/niri.md](docs/niri.md) |

Related files and commands:

- `agents-update` updates supported coding agent CLIs on `PATH`. Use `agents-update --dry-run` to preview the commands or `agents-update codex claude` to update selected agents.
- `agents/.agents/manifest.json` - source of truth for pinned skills, Claude plugins and MCP servers.
- `mcp_hub` in the manifest is the active user MCP list. Sync configures `mcphub-dev` and `mcphub-web` in each supported harness using a runtime reference to `MCPHUB_DEFAULT_KEY`. The `mcp` section still supplies explicit project opt-ins and retains old user entries for reference. Hermes sync uses PyYAML, which is also required by the agent-host installer.
- `python3 scripts/agents-sync.py --dry-run all` - show what a sync would change, write nothing.
- `python3 scripts/agents-sync.py check` - read-only drift report (same output as the doctor section). It lists: (a) skills in `~/.agents/skills` that are neither committed nor in the manifest, (b) manifest skills missing on this host or at a different pin, (c) manifest MCPs missing or different in an installed harness, (d) manifest-enabled Claude plugins that are not installed.

MCP rule: every MCP name in the manifest is managed in each harness it applies to - created if missing, updated to the manifest definition if different, left alone if equal. Names that are not in the manifest are never touched, and nothing is removed automatically: if you drop an entry from the manifest, delete the existing copies by hand.

## Layout

Each top-level directory is a stow package mirroring `$HOME`:

| Package | Deploys to | Notes |
|---|---|---|
| `agents/` | `~/.agents` | AI source of truth: AGENTS.md, skills, subagents |
| `claude/` `codex/` `cursor/` `opencode/` `omp/` `pi/` `hermes/` | `~/.claude`, `~/.omp` etc. | Harness configs; stowed `--no-folding` so runtime state stays out of the repo |
| `zsh/` `nvim/` `starship/` `wezterm/` `herdr/` | `~/.zshrc`, `~/.config/...` | Cross-platform |
| `herdr-app/` | `~/.config/herdr-app` | Herdr desktop app (keys, settings); stowed `--no-folding` so the app's runtime state stays out of the repo |
| `sheprd/` | `~/.config/sheprd/config-gpui.local.toml`, `~/.config/sheprd/themes` | Sheprd overrides and its color theme; the managed config-gpui.toml stays out of the repo |
| `hammerspoon/` `aerospace/` `sketchybar/` `ghostty-mac/` | | macOS only (`ghostty-mac/` deploys `~/.config/ghostty/config`) |
| `niri/` `ghostty/` `noctalia/` | `~/.config/niri` `~/.config/ghostty` `~/.config/noctalia` | Linux only: niri desktop with the Noctalia shell, see [docs/niri.md](docs/niri.md); stowed `--no-folding` so Noctalia's generated theme files stay out of the repo |
| `packages/` `scripts/` | not stowed | Provisioning lists + bootstrap/doctor |
| `docs/` | not stowed | Reference notes, e.g. [local Kubernetes](docs/kubernetes/README.md) |
| `templates/` | not stowed | Per-project starter files to copy, e.g. [agent permissions](templates/agent-permissions/README.md) (secret hygiene + write boundary for Claude Code, opencode, omp) |
| `tmux/` | `~/.config/tmux` | Opt-in, not stowed by default: `make tmux-on` / `make tmux-off` (herdr is the daily multiplexer) |
| `cursor-themes/` `zed/` | not stowed | Reference copies |
| `corne-keymap/` | not stowed | Corne keyboard layout for Vial, cheat sheet and build script, see [corne-keymap/README.md](corne-keymap/README.md) |

## AI harness config (one source of truth)

`agents/.agents/AGENTS.md` is the single global instruction file. Every
harness reads it through symlinks committed to this repo:

```
~/.claude/CLAUDE.md ─┐
~/.codex/AGENTS.md ──┤
~/.cursor/AGENTS.md ─┼──> agents/.agents/AGENTS.md
~/.config/opencode/AGENTS.md ─┤
~/.pi/agent/AGENTS.md ────────┘
```

- **Skills** live in `agents/.agents/skills/` (Agent Skills standard). pi and
  opencode read `~/.agents/skills` natively; `make skills` links them into
  claude/codex/hermes. Installing a new skill (e.g. `npx skills add ...`) writes
  through `~/.agents` straight into the repo - commit it.
- **Subagents**: `agents/.agents/subagents/` is shared by Claude Code and
  Cursor (same format). opencode agents live in
  `opencode/.config/opencode/agent/` (different frontmatter schema).
- **Per-project instructions** belong in each project's own `AGENTS.md`, not
  here - every harness picks those up natively.

## Adding things

- **An app config**: create `<pkg>/.config/<app>/...`, add `<pkg>` to the
  right group in the `Makefile` (`COMMON`, `TOOLS`, `MACONLY`, or
  `LINUXONLY`), run `make restow`.
- **A macOS app**: add a line to `packages/Brewfile`.
- **A Linux package**: add a line to `packages/apt.txt` / `packages/dnf.txt`
  (`packages/niri.txt` for the Fedora desktop). Fedora packages from a COPR also
  need the repo enabled in `scripts/bootstrap.sh` (lazygit) or `scripts/niri.sh`
  (ghostty).
- **A herdr plugin**: add its GitHub `owner/repo` to `packages/herdr-plugins.txt`.
- **A file to an existing package**: just add it, then `make restow`.

## Harness: Claude Code with Moonshot Kimi

After installing the Claude Code CLI, mark onboarding as complete:

```bash
node --eval "
   const homeDir = os.homedir();
   const filePath = path.join(homeDir, '.claude.json');
   if (fs.existsSync(filePath)) {
      const content = JSON.parse(fs.readFileSync(filePath, 'utf-8'));
      fs.writeFileSync(filePath,JSON.stringify({ ...content, hasCompletedOnboarding: true }, 2), 'utf-8');
   } else {
      fs.writeFileSync(filePath,JSON.stringify({ hasCompletedOnboarding: true }), null, 'utf-8');
   }"
```
