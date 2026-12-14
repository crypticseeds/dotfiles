# omp status line (Claude Code style)

`claude-statusline.ts` is an omp extension that draws the same three rows as
`claude/.claude/statusline-command.sh` under the composer (omp's own status line is one row):

```
 agents-pi ·  dotfiles ·  feat/omp-claude-statusline +1 ~2
󰚩 GPT 6.2 Sol · High · ▓▓░░░░░░░░ 27% ·  nono
 $1.23 ·  2m 5s
```

The icons use the same Nerd Font glyphs in OpenMono Nerd and JetBrainsMono Nerd
Font. Set either font as the terminal font or configure a Nerd Font fallback.
The same omp configuration works with both choices.

The 5h/7d rate limits are not shown.

## Install (per machine)

```
omp config set extensions '["/home/ai/dotfiles/templates/omp-statusline/claude-statusline.ts"]'
```

Use your own absolute path to the file. Restart omp: extensions and settings are read at startup. The three
rows appear under the prompt next to omp's own bar. Only once you see them, blank omp's own bar so there is
no duplicate (do not do this before: with no extension drawing, omp then has no status line at all):

```
omp config set statusLine.preset custom
omp config set statusLine.leftSegments '[]'
omp config set statusLine.rightSegments '["session_name"]'
```

In the `claude` composer shape the left segments draw as the bar under the prompt and the right segments as a chip
on the top rule, so `session_name` there reproduces the name at the top right of the prompt box (blank for an
unnamed session). To go back: `omp config set statusLine.preset full` and `omp config reset statusLine.leftSegments` / `rightSegments`
(and `omp config reset extensions` to unload the rows).
