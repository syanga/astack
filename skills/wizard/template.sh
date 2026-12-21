#!/usr/bin/env bash

set -euo pipefail

if [[ -t 1 ]] && command -v tput >/dev/null 2>&1 && [[ "$(tput colors 2>/dev/null || echo 0)" -ge 8 ]]; then
  BOLD=$(tput bold || true); DIM=$(tput dim || printf '\033[2m'); RESET=$(tput sgr0 || true)
  BLUE=$(tput setaf 4 || true); GREEN=$(tput setaf 2 || true); YELLOW=$(tput setaf 3 || true)
else
  BOLD=""; DIM=""; RESET=""; BLUE=""; GREEN=""; YELLOW=""
fi

TOTAL_STAGES=0

_STAGE_INDEX=0
ENV_FILE="${ENV_FILE:-.env}"
WRITTEN_ENV=()
WRITTEN_SECRET=()
SKIPPED=()

_clear() {
  [[ -t 1 ]] || return 0
  if command -v tput >/dev/null 2>&1 && tput clear 2>/dev/null; then return 0; fi
  printf '\033[2J\033[3J\033[H'
}

# banner "Title" shows the opening frame: what this wizard does.
banner() {
  _clear
  printf '\n%s%s  %s%s\n' "$BOLD" "$BLUE" "$1" "$RESET"
  printf '%s  %s stages%s\n\n' "$DIM" "$TOTAL_STAGES" "$RESET"
  printf '%s  You drive the browser; this wizard tells you exactly what to do and\n' "$DIM"
  printf '  captures the values you copy back. Stop any time with Ctrl-C and re-run\n'
  printf '  later, since it remembers values already saved.%s\n' "$RESET"
  pause "Ready to start?"
}

# stage "Name" clears the screen, then announces a stage and shows progress.
stage() {
  _clear
  _STAGE_INDEX=$((_STAGE_INDEX + 1))
  printf '\n%s%s▸ Stage %s/%s · %s%s\n' \
    "$BOLD" "$BLUE" "$_STAGE_INDEX" "$TOTAL_STAGES" "$1" "$RESET"
}

# say "..." prints a plain instruction line.
say()  { printf '  %s\n' "$1"; }
# step "..." is a numbered-feeling action the human takes in the browser.
step() { printf '  %s•%s %s\n' "$BLUE" "$RESET" "$1"; }
note() { printf '  %s%s%s\n' "$DIM" "$1" "$RESET"; }
warn() { printf '  %s⚠ %s%s\n' "$YELLOW" "$1" "$RESET"; }

# open_url URL opens it in the human's browser, cross-platform incl. WSL.
open_url() {
  local url="$1"
  printf '  %s↗ opening%s %s\n' "$GREEN" "$RESET" "$url"
  { if   command -v wslview     >/dev/null 2>&1; then wslview "$url"
    elif command -v explorer.exe >/dev/null 2>&1; then explorer.exe "$url"
    elif command -v xdg-open    >/dev/null 2>&1; then xdg-open "$url"
    elif command -v open        >/dev/null 2>&1; then open "$url"
    else false; fi
  } >/dev/null 2>&1 || warn "couldn't open a browser, so visit it manually: $url"
}

_input_ended() {
  printf '\nInput ended; wizard stopped.\n' >&2
  exit 1
}

# pause "msg" waits for the human to confirm they've done the manual part.
pause() {
  printf '  %s%s%s ' "$DIM" "${1:-Press Enter to continue}" "$RESET"
  IFS= read -r _ || _input_ended
}

# confirm "question" is a y/N gate; returns success on yes.
confirm() {
  local reply=""
  printf '  %s? %s [y/N] ' "$YELLOW" "$1"
  IFS= read -r reply || _input_ended
  [[ "$reply" =~ ^[Yy] ]]
}

_quote_env() {
  local value="$1"
  case "$value" in
    *\\*|*\$*|*$'\n'*|*$'\r'*)
      printf 'Unsupported .env value; use the project configuration tooling.\n' >&2
      return 2 ;;
  esac
  if [[ "$value" =~ ^[a-zA-Z0-9_./:@%+=,-]*$ ]]; then
    printf '%s' "$value"
  elif [[ "$value" != *"'"* ]]; then
    printf "'%s'" "$value"
  elif [[ "$value" != *'"'* ]]; then
    printf '"%s"' "$value"
  else
    printf 'Unsupported .env value; use the project configuration tooling.\n' >&2
    return 2
  fi
}

_existing() {
  [[ -f "$ENV_FILE" ]] || return 0
  local lines line value single double last="" last_rc=0
  lines=$(grep -E "^${1}=" "$ENV_FILE") || {
    [[ $? == 1 ]] && return 0
    return 2
  }
  single="^[[:blank:]]*'([^']*)'[[:blank:]]*(#.*)?$"
  double='^[[:blank:]]*"([^"]*)"[[:blank:]]*(#.*)?$'
  while IFS= read -r line; do
    line=${line%$'\r'}
    value=${line#*=}
    if [[ "$value" =~ $single || "$value" =~ $double ]]; then
      value=${BASH_REMATCH[1]}
    else
      value=${value%%#*}
      value="${value#"${value%%[![:space:]]*}"}"
      value="${value%"${value##*[![:space:]]}"}"
      if [[ "$value" == *\'* || "$value" == *\"* ]]; then
        printf 'Unsupported .env quoting; use the project configuration tooling.\n' >&2
        return 2
      fi
    fi
    if [[ "$value" == *\\ ]]; then
      printf 'Unsupported .env quoting; use the project configuration tooling.\n' >&2
      return 2
    fi
    if _quote_env "$value" >/dev/null 2>&1; then
      last=$value
      last_rc=0
    else
      last=""
      last_rc=3
    fi
  done <<< "$lines"
  (( last_rc )) && return "$last_rc"
  printf '%s' "$last"
}

_current() {
  local rc=0
  current=$(_existing "$1") || rc=$?
  case $rc in
    0) ;;
    3) current=$'\n' ;;
    *) exit "$rc" ;;
  esac
}

_reask() {
  [[ "$current" == $'\n' && -z "$input" ]] || return 1
  warn "couldn't read the saved $1 in $ENV_FILE, so enter it again"
}

# ask KEY "Prompt" reads a value into $KEY. Offers the existing .env value as
# a default on re-runs (Enter keeps it). Visible input (non-secret), edited with Readline at a terminal.
# A single-line saved value it can't decode must be typed again: a bare Enter re-prompts.
ask() {
  local key="$1" prompt="$2" current input p s=$'\001' e=$'\002' inputrc="" user_inputrc
  _current "$key"
  if [[ -t 0 ]]; then
    # Readline needs the colour codes wrapped in \001..\002 to place the cursor.
    p="  $s$BOLD$e$prompt$s$RESET$e "
    [[ -n "$current" && "$current" != $'\n' ]] && p+="$s$DIM$e[Enter keeps current]$s$RESET$e "
    # Tab completion would splice file names into the value; bash 3.2 ignores bind here.
    inputrc=$(mktemp) user_inputrc=${INPUTRC:-${HOME:-}/.inputrc}
    [[ -n "${INPUTRC:-}" || -r "$user_inputrc" ]] || user_inputrc=/etc/inputrc
    printf '$include %s\nset disable-completion on\n' "$user_inputrc" > "$inputrc"
    local INPUTRC="$inputrc"
  fi
  while :; do
    if [[ -n "$inputrc" ]]; then
      IFS= read -e -r -p "$p" input || { rm -f "$inputrc"; _input_ended; }
    else
      if [[ -n "$current" && "$current" != $'\n' ]]; then
        printf '  %s%s%s %s[Enter keeps current]%s ' "$BOLD" "$prompt" "$RESET" "$DIM" "$RESET"
      else
        printf '  %s%s%s ' "$BOLD" "$prompt" "$RESET"
      fi
      IFS= read -r input || _input_ended
    fi
    _reask "$key" || break
  done
  [[ -z "$inputrc" ]] || rm -f "$inputrc"
  [[ -z "$input" && -n "$current" && "$current" != $'\n' ]] && input="$current"
  printf -v "$key" '%s' "$input"
}

# ask_secret KEY "Prompt" is like ask, but input is hidden.
ask_secret() {
  local key="$1" prompt="$2" current input
  _current "$key"
  while :; do
    if [[ -n "$current" && "$current" != $'\n' ]]; then
      printf '  %s%s%s %s[Enter keeps current]%s ' "$BOLD" "$prompt" "$RESET" "$DIM" "$RESET"
    else
      printf '  %s%s%s ' "$BOLD" "$prompt" "$RESET"
    fi
    IFS= read -rs input || _input_ended
    printf '\n'
    _reask "$key" || break
  done
  [[ -z "$input" && -n "$current" && "$current" != $'\n' ]] && input="$current"
  printf -v "$key" '%s' "$input"
}

# write_env KEY VALUE upserts KEY=VALUE into ENV_FILE (replaces any existing
# line). Idempotent. Creates ENV_FILE at mode 0600; writes through a symlink and
# keeps an existing file's mode.
write_env() {
  local key="$1" value="$2" target="$ENV_FILE" link hops=0 tmp encoded
  encoded=$(_quote_env "$value") || exit $?
  while [[ -L "$target" ]]; do
    (( ++hops <= 40 )) || { printf '%s: too many levels of symbolic links\n' "$ENV_FILE" >&2; exit 1; }
    link=$(readlink "$target")
    [[ "$link" == /* ]] || link="$(dirname "$target")/$link"
    target="$link"
  done
  [[ -e "$target" ]] || (umask 077 && : > "$target")
  tmp=$(mktemp "$target.XXXXXX")
  trap 'rm -f "$tmp"; exit 130' INT
  trap 'rm -f "$tmp"; exit 143' TERM
  trap 'rm -f "$tmp"; exit 129' HUP
  if ! { cp -p "$target" "$tmp" &&
         { grep -vE "^${key}=" "$target" || true; printf '%s=%s\n' "$key" "$encoded"; } > "$tmp" &&
         mv "$tmp" "$target"; }; then
    rm -f "$tmp"
    exit 1
  fi
  trap - INT TERM HUP
  WRITTEN_ENV+=("$key")
  printf '  %s✓ wrote%s %s → %s\n' "$GREEN" "$RESET" "$key" "$ENV_FILE"
}

# set_secret NAME VALUE sets a GitHub Actions repo secret via gh. Falls back
# to a warning (and records it) if gh is unavailable or unauthenticated.
set_secret() {
  local name="$1" value="$2"
  if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
    if printf '%s' "$value" | gh secret set "$name" >/dev/null 2>&1; then
      WRITTEN_SECRET+=("$name")
      printf '  %s✓ set%s GitHub secret %s\n' "$GREEN" "$RESET" "$name"
      return
    fi
  fi
  SKIPPED+=("GitHub secret $name (set it manually: gh secret set $name)")
  warn "skipped GitHub secret $name: gh not ready; set it later"
}

# set_var NAME VALUE sets a GitHub Actions repo variable (non-secret).
set_var() {
  local name="$1" value="$2"
  if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
    if gh variable set "$name" --body "$value" >/dev/null 2>&1; then
      printf '  %s✓ set%s GitHub variable %s\n' "$GREEN" "$RESET" "$name"
      return
    fi
  fi
  SKIPPED+=("GitHub variable $name")
  warn "skipped GitHub variable $name, gh not ready; set it later"
}

# finish clears, then shows a closing summary of everything configured.
finish() {
  _clear
  printf '\n%s%s  ✓ Setup complete%s\n' "$BOLD" "$GREEN" "$RESET"
  (( ${#WRITTEN_ENV[@]} ))    && note "wrote ${#WRITTEN_ENV[@]} value(s) to $ENV_FILE: ${WRITTEN_ENV[*]}"
  (( ${#WRITTEN_SECRET[@]} )) && note "set ${#WRITTEN_SECRET[@]} GitHub secret(s): ${WRITTEN_SECRET[*]}"
  if (( ${#SKIPPED[@]} )); then
    printf '\n'; warn "still to do by hand:"
    for s in "${SKIPPED[@]}"; do note "  - $s"; done
  fi
  printf '\n'
}

# STAGES: author this section. One stage() per step the human takes.
# Keep every stage inside run_wizard and the last line as is: bash then parses
# the whole file before the first prompt, so an edit mid-run can't break it.

run_wizard() {

TOTAL_STAGES=1

banner "Stripe setup"

stage "Stripe: API keys"
say "We'll grab your Stripe test keys and store them for local dev + CI."
open_url "https://dashboard.stripe.com/test/apikeys"
step "On the API keys page, copy the Publishable key (starts pk_test_)."
ask STRIPE_PUBLISHABLE_KEY "Paste the publishable key:"
step "Click 'Reveal test key' on the Secret key row, then copy it."
ask_secret STRIPE_SECRET_KEY "Paste the secret key:"
write_env STRIPE_PUBLISHABLE_KEY "$STRIPE_PUBLISHABLE_KEY"
write_env STRIPE_SECRET_KEY "$STRIPE_SECRET_KEY"
set_secret STRIPE_SECRET_KEY "$STRIPE_SECRET_KEY"

finish
}

run_wizard "$@"; exit
