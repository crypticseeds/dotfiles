# Agent broker (superseded)

Status: superseded on 2026-12-31. Kept as a historical note only; nothing below applies to a current install.

## What replaced it

Agents on agents-pi use Herdr Core (`hc`) and Rex (`rex`) directly. The broker daemon, its client `agent-hc`, the
broker unit and socket grant, the job profile and the guard's `hc_broker` refusal were removed from the dotfiles:

- `templates/agent-permissions/bin/agent-hc`, `bin/agent-brokerd`, `agent-broker.service` and `agent-job.json` are
  gone. `hc *` and `rex *` are Claude `excludedCommands` entries again, and the guard checks what they start
  (`hc run|exec|file|put`, `rex run|split|window new|cp`) instead of refusing plain `hc`.
- `zsh/.config/nono/profiles/pi-agent-host.json` no longer grants `$XDG_RUNTIME_DIR/agent-broker.sock`; it grants the
  Herdr Core socket subtree and the Rex server socket.
- `templates/agent-permissions/bin/agent-delegate` is the standalone Pi resource-admission queue, installed
  root-owned at `/usr/local/bin/agent-delegate` and calling `hc` directly. Only `agent-delegate.service` remains.

The owner accepted the reduced isolation this brings on the dedicated dev server (see the decision in the
cross-agent routing plan). The current design and its trade-offs are in `templates/agent-permissions/README.md`
("The agent guard" and its trade-off list) and in the canonical owner runbook
`docs/runbooks/cross-agent-routing.md`.

## Historical note

The broker was approved and built on 2026-12-03 (building on agent-delegate in #44, #45 and #51). It ran as a systemd
user service on agents-pi, outside every sandbox, listened on `$XDG_RUNTIME_DIR/agent-broker.sock`, and was the only
thing that talked to the Core socket on agents' behalf. Agents used the root-owned client `agent-hc`, installed as
`/usr/local/bin/agent-hc` (an excluded command in Claude, a socket grant in nono). It offered a fixed set of
operations: jobs started in a job sandbox (the nono profile `agent-job`), owner-approved commands run outside it,
agent workers through the placement rules of `agent-delegate`, an agents-box resource read, and the `hc` verbs on the
caller's own terminals only. Its goal was that no agent could run an arbitrary program outside a sandbox through
Herdr.

## Removing the legacy files

The removal from the dotfiles does not remove anything on agents-pi. If the broker was installed there, the owner
inspects `/etc/agent-broker` and removes the old files and services by hand, in the order given in
`templates/agent-permissions/README.md`, section "Two-stage owner runbook" (stage 2). Nothing in this repository
deletes or stops them automatically.
