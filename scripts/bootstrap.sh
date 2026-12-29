#!/bin/zsh
# One command on a new (or second) mac: pull everything, install, make this mac the one that sends auto replies, check it all.
#   [ -d ~/dev/x-scout ] && git -C ~/dev/x-scout pull -q || git clone -q git@github.com:Sentimenta1ist/x-scout.git ~/dev/x-scout; ~/dev/x-scout/scripts/bootstrap.sh
# --check: only the checks. Safe to run again. On the old mac first: scripts/handoff.sh
set -uo pipefail
GH=git@github.com:Sentimenta1ist
DEV=$HOME/dev
REPO=$DEV/x-scout
ok=(); bad=()
pass() { ok+=("$1"); print -P "%F{green}✓%f $1"; }
fail() { bad+=("$1"); print -P "%F{red}✗%f $1"; }
step() { print -P "\n%B$1%b"; }

if [[ ${1:-} != --check ]]; then
  step "1. tools"
  xcode-select -p >/dev/null 2>&1 || { echo "installing Xcode command line tools, run this script again when done"; xcode-select --install; exit 1; }
  if ! command -v uv >/dev/null; then
    if command -v brew >/dev/null; then brew install uv; else curl -LsSf https://astral.sh/uv/install.sh | sh; export PATH=$HOME/.local/bin:$PATH; fi
  fi
  [[ -d "/Applications/Google Chrome.app" ]] || { echo "install Google Chrome first: https://www.google.com/chrome/"; exit 1; }
  command -v claude >/dev/null || { echo "install Claude Code (npm i -g @anthropic-ai/claude-code or https://claude.com/claude-code), run claude once to log in, then run this again"; exit 1; }
  # github's ssh -T always exits 1, so with pipefail check its output, not the pipe status
  gh_ssh=$(ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -T git@github.com 2>&1)
  [[ $gh_ssh == *"successfully authenticated"* ]] \
    || { echo "no GitHub ssh access: add this mac's key (ssh-keygen -t ed25519, then github.com/settings/keys)"; exit 1; }

  step "2. code and data"
  mkdir -p "$DEV"
  for pair in "x-scout:$REPO" "x-scout-data:$REPO/data" "x-viral-radar:$DEV/x-viral-radar" "flows:$DEV/flows"; do
    name=${pair%%:*}; dir=${pair#*:}
    if [[ -d $dir/.git ]]; then git -C "$dir" pull -q --rebase --autostash && echo "updated $name"
    else git clone -q "$GH/$name.git" "$dir" && echo "cloned $name"; fi
  done
  (cd "$REPO" && uv sync -q) && echo "python deps ok"

  step "3. this mac sends auto replies"
  (cd "$REPO" && uv run python -c "
import subprocess
from x_scout import auto
name = subprocess.run(['scutil', '--get', 'ComputerName'], capture_output=True, text=True).stdout.strip()
auto.HOST.parent.mkdir(parents=True, exist_ok=True)
auto.HOST.write_text(f'{auto.mac_id()} {name}\n')
auto.sync_data(f'auto: send host is now {name}')
print('send host:', auto.HOST.read_text().strip())")

  step "4. background jobs"
  "$REPO/scripts/install-mac.sh"
fi

step "checks"
cd "$REPO"
tz=$(readlink /etc/localtime | sed 's#.*/zoneinfo/##')
[[ $tz == Europe/Dublin ]] && pass "timezone $tz" || fail "timezone is $tz, set Europe/Dublin in System Settings, then reboot and run with --check"
for j in com.xscout.server com.xscout.autoreply com.xscout.content com.xscout.stats; do
  launchctl print "gui/$(id -u)/$j" >/dev/null 2>&1 && pass "launchd $j loaded" || fail "launchd $j not loaded (scripts/install-mac.sh)"
done
for i in {1..15}; do curl -s -o /dev/null localhost:8765 && break; sleep 1; done
curl -s -o /dev/null localhost:8765 && pass "server on localhost:8765" || fail "server not answering (~/Library/Logs/x-scout/server.log)"
uv run python -c "from x_scout import auto; raise SystemExit(0 if auto.is_send_host() else 1)" && pass "this mac is the send host" || fail "this mac is not the send host (run without --check)"
[[ -d data/prompts && -f data/x-scout.db && -f data/settings.json ]] && pass "data: prompts, db, settings" || fail "data/ incomplete (git -C data status)"
[[ $(claude -p "reply with the single word ok" --model haiku 2>/dev/null | tr -d '[:space:].' | tr A-Z a-z) == ok ]] && pass "claude CLI answers" || fail "claude CLI does not answer: run claude and log in"

search() { uv run python -c "
import asyncio
from x_scout import auto
auto.log = lambda m: None
try:
    n = len(asyncio.run(auto.search(['viralaccounts'], scrolls=(0, 0))))
except RuntimeError as e:
    print('LOGIN'); raise SystemExit(0)
print(n)" 2>/dev/null | tail -1; }
n=$(search)
if [[ $n == LOGIN || -z $n ]]; then
  echo "scout account is not logged in on this mac: a Chrome window opens, log in to the SCOUT (left) account, never the main one"
  uv run python scripts/login_scout.py && n=$(search)
fi
[[ $n =~ ^[0-9]+$ && $n -gt 0 ]] && pass "scout search finds posts ($n)" || fail "scout search found ${n:-nothing} (logged out, or X changed its format again)"

ext() { curl -s localhost:8765/api/ext | python3 -c "
import json, sys
d = json.load(sys.stdin)
print(' '.join(f\"{n}:{v.get('version', '-')}:{v.get('disk')}\" for n, v in d.items()))"; }
for i in {1..14}; do st=$(ext); [[ -n $st && $(echo $st | tr ' ' '\n' | awk -F: '$2!=$3' | wc -l) -eq 0 ]] && break; sleep 5; done
for e in ${=st}; do
  n=${e%%:*}; rest=${e#*:}; run=${rest%%:*}; disk=${rest#*:}
  if [[ $run == $disk ]]; then pass "extension $n $run running in Chrome"
  elif [[ $run == - ]]; then fail "extension $n not seen: Chrome closed, or not loaded yet (steps below)"
  else fail "extension $n runs $run, disk has $disk: press ↻ on it once (versions before typer 0.5.0 / radar 0.4.0 can't update themselves)"; fi
done

step "by hand in Chrome (main account), once per mac"
echo "  1. x.com: logged in to the MAIN account"
echo "  2. chrome://extensions → Developer mode → Load unpacked:"
echo "       $REPO/extension            (x-scout typer: sends auto replies; version $(grep -o '"version": "[^"]*"' $REPO/extension/manifest.json | cut -d'"' -f4))"
echo "       $DEV/x-viral-radar         (feed radar)"
echo "     already loaded → ↻ once on both; from typer 0.5.0 / radar 0.4.0 on they reload themselves after git pull"
[[ ${1:-} != --check ]] && open -R "$REPO/extension/manifest.json" 2>/dev/null

step "result: ${#ok} ok, ${#bad} failed"
(( ${#bad} )) && { for b in "${bad[@]}"; do echo "  ✗ $b"; done; exit 1; }
echo "all set: auto replies at 12:00, 18:00, 23:00, own stats at 19:30, own posts at 20:00 (logs ~/Library/Logs/x-scout/)"
