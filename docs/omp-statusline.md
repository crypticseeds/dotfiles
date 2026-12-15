# omp status line (Claude Code style)

The `omp` stow package installs `claude-statusline.ts` as
`~/.omp/agent/extensions/claude-statusline.ts` and enables it in
`~/.omp/agent/config.yml`. The extension draws three rows under the composer:

```
agents-pi ·  dotfiles ·  feat/omp-claude-statusline +1 ~2
󰚩 GPT 6.2 Sol · High · ▓▓░░░░░░░░ 27% ·  nono
 $1.23 ·  2m 5s
```

The icons use the same Nerd Font glyphs in OpenMono Nerd and JetBrainsMono Nerd
Font. Set either font as the terminal font or configure a Nerd Font fallback.
The same omp configuration works with both choices.

The 5h/7d rate limits are not shown.

`statusLine.preset = custom` and empty left segments suppress omp's own bar;
`rightSegments = [session_name]` keeps the session name at the top right of the
prompt box. Restart omp after deploying: extensions and settings are read at
startup.

To restore omp's built-in status line, remove the extension from `extensions`,
set `statusLine.preset` to `full`, and remove the custom `leftSegments` and
`rightSegments` overrides.
