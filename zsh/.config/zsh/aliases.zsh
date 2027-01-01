# ~/.config/zsh/aliases.zsh - managed in ~/dotfiles (stow package: zsh)
# Sourced from ~/.zshrc. Kept separate so .zshrc stays environment + init only.
#
# Note: the bat/fzf aliases below depend on $BAT, which .zshrc sets just
# before sourcing this file (bat is `batcat` on Ubuntu).

# Eza
alias ls='eza --icons=always'
alias ll='eza --icons=always -lg'
alias la='eza --icons=always -lag'

# Zoxide. Not in Claude Code: its shell snapshot copies this alias and `z` but not
# zoxide's chpwd hook, so every `cd` printed the zoxide doctor warning, and `z` to a
# missing path jumps to a frecency match instead of failing.
[ -z "${CLAUDECODE:-}" ] && alias cd='z'

# NeoVim
alias nv='nvim'

# bat / fzf previews
if [ -n "${BAT:-}" ]; then
  alias cat="$BAT"
  # f: fuzzy-find files with a preview; Enter opens the selection in nvim
  # (Tab marks several, Esc cancels). Filenames are quoted by fzf.
  alias f="fzf -m --preview=\"$BAT --color=always --style=numbers {}\" --bind 'enter:become(nvim {+})'"
  alias fnv="nvim \$(fzf -m --preview=\"$BAT --color=always --style=numbers {}\")"
  alias fv="vim \$(fzf -m --preview=\"$BAT --color=always --style=numbers {}\")"
fi

# Tmux (kept although herdr is the daily multiplexer - see `make tmux-on`)
alias tn='tmux new-session -s'
alias ta='tmux attach-session'
alias tl='tmux list-sessions'
alias tat='tmux attach-session -t'
alias td='tmux detach'
alias tk='tmux kill-session -t'
alias tw='tmux new-window -n'
alias tkw='tmux kill-window -t'

# Git (note: gs = git switch, gst = git status)
alias gst='git status'
alias gs='git switch'
alias ga='git add'
alias gc='git commit -m'
alias gac='git add . && git commit -m'
alias gco='git checkout'
alias gb='git branch'
alias gu='git pull'
alias gp='git push'
alias gi='git init'
alias gcl='git clone'

# Graphite - stacked PR workflow
alias gtb='gt branch create'
alias gts='gt stack'
alias gtsy='gt sync'
alias gtsb='gt submit'
alias gtst='gt status'
alias gtd='gt doctor'
alias gtu='gt branch up'
alias gtdn='gt branch down'

# Pnpm
alias pf='pnpm format'
alias pl='pnpm lint'
alias plf='pnpm lint:fix'
alias ptc='pnpm type-check'

# Ruff
alias rc='ruff check .'
alias rcf='ruff check --fix .'
alias rf='ruff format .'

# Doppler
alias dc='doppler run -- docker-compose'
alias dcu='doppler run -- docker-compose up'
alias dcd='doppler run -- docker-compose down'
alias drd='doppler run -- npm run dev'

# Coderabbit
alias cr='coderabbit'
alias crp='coderabbit --prompt-only'

# Herdr
alias hr='herdr'
alias hrs='herdr status'
alias hru='herdr update'
alias hrwl='herdr workspace list'
alias hrwc='herdr workspace create'
alias hrtl='herdr tab list'
alias hrns='herdr --session'
alias hrsl='herdr session list'
alias hrsa='herdr session attach'
alias hrss='herdr session stop'
alias hrsd='herdr session delete'

# Kubectl (completion is set up in the tool init section above)
alias k='kubectl'
alias kg='kubectl get'
alias kgp='kubectl get pods'
alias kgs='kubectl get svc'
alias kgd='kubectl get deploy'
alias kgn='kubectl get nodes'
alias kga='kubectl get all'
alias kd='kubectl describe'
alias kl='kubectl logs'
alias klf='kubectl logs -f'
alias kex='kubectl exec -it'
alias kaf='kubectl apply -f'
alias kdf='kubectl delete -f'
alias kpf='kubectl port-forward'
alias kev='kubectl get events --sort-by=.lastTimestamp'
# Context and namespace (plain kubectl - no kubectx/kubens dependency)
alias kctx='kubectl config use-context'
alias kctxl='kubectl config get-contexts'
alias kns='kubectl config set-context --current --namespace'

# AWS SSO (profiles: platform-admin = owner, agent-readonly = AI agent)
# The agent login never opens a browser: open the printed link in a PRIVATE
# window signed in as seeds-agent, so it can't pick up the admin session.
alias aws-admin-login='aws sso login --profile platform-admin --color on'
alias aws-agent-login='aws sso login --profile agent-readonly --no-browser --color on'
alias aws-admin-identity='aws sts get-caller-identity --profile platform-admin'
alias aws-agent-identity='aws sts get-caller-identity --profile agent-readonly'
alias aws-checkip='curl -s https://checkip.amazonaws.com'   # public IP AWS sees (for IP allowlists)
# Log out the admin only. `aws sso logout` clears every SSO session (agent
# too), so this removes just the seeds-admin token (cache file = sha1 of the
# sso-session name) plus derived role credentials, which the agent's still
# valid session re-creates on demand.
aws-admin-logout() {
  rm -f "$HOME/.aws/sso/cache/$(printf seeds-admin | shasum | cut -d' ' -f1).json"
  rm -f "$HOME"/.aws/cli/cache/*.json(N)
  unset AWS_PROFILE
  echo "platform-admin logged out (agent session untouched)"
}

# Terraform (no destroy alias on purpose: type it in full)
alias tf='terraform'
alias tfi='terraform init'
alias tfv='terraform validate'
alias tff='terraform fmt -recursive'
alias tfp='terraform plan'
alias tfa='terraform apply'
alias tfo='terraform output'
alias tfsl='terraform state list'

# Kind - local clusters (never alias `kind` itself; it shadows the binary)
alias kindc='kind create cluster'
alias kindd='kind delete cluster'
alias kindl='kind get clusters'
alias kindi='kind load docker-image'

# Harnesses
# oc: opencode --auto everywhere, so agents don't block on approvals.
if [[ "$OSTYPE" == darwin* ]]; then
  alias oc='opencode --auto'
  alias omp='omp --approval-mode=yolo'
else
  # Linux (the agent host): start every harness through `agent-env`, which pins Doppler to
  # harness/dev_maghub and injects only the maghub secrets. The pin matters: a repo with its own
  # `doppler setup` (e.g. ~/REPOS/aws-platform -> agents-pi/aws-platform) would otherwise hand the
  # agent that project's secrets. See docs/doppler-agent-env.md.
  alias oc='agent-env opencode --auto'
  alias opencode='agent-env opencode'
  alias claude='agent-env claude'
  # cc: the same Claude Code with the Magpie gateway and the model routing policy (gateway-settings.json).
  alias cc='agent-env --gateway claude --settings "$HOME/.claude/gateway-settings.json"'
  alias omp='agent-env omp --approval-mode=yolo'
  alias codex='agent-env codex'
fi
alias oca='doppler run --only-secrets OPENCODE_SERVER_PASSWORD,OPENCODE_SERVER_USERNAME -- opencode attach https://opencode.internal.devopsfoundry.com'

# General
alias ds='docker stats -a --format "table {{.ID}}\t{{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.MemPerc}}"'
alias cls='clear'
