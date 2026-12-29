#!/bin/zsh
# Set up x-scout's background jobs on this mac: the server (always on) and auto replies (12:00, 18:00, 23:00 local time), own stats (19:30), own posts (20:00).
# Run from anywhere after cloning x-scout and x-scout-data (see docs/setup-mac.md). Safe to run again: it reloads the jobs.
set -euo pipefail
REPO=${0:A:h:h}
UV=$(command -v uv) || { echo "uv not found: brew install uv"; exit 1; }
command -v claude >/dev/null || echo "warning: claude CLI not on PATH, auto runs need it (npm i -g @anthropic-ai/claude-code, then claude login)"
[[ -d "$REPO/data/prompts" ]] || { echo "data/ missing: git clone git@github.com:Sentimenta1ist/x-scout-data.git $REPO/data"; exit 1; }
[[ -f "$HOME/dev/flows/x.py" ]] || { echo "~/dev/flows missing: git clone git@github.com:Sentimenta1ist/flows.git ~/dev/flows (the jobs run through its x.py, which reports to the flows page)"; exit 1; }
(cd "$REPO" && "$UV" sync -q)
mkdir -p "$HOME/Library/Logs/x-scout" "$HOME/Library/LaunchAgents"
for name in com.xscout.server com.xscout.autoreply com.xscout.content com.xscout.stats; do
  dst="$HOME/Library/LaunchAgents/$name.plist"
  sed -e "s#__REPO__#$REPO#g; s#__HOME__#$HOME#g; s#__UV__#$UV#g" "$REPO/deploy/launchd/$name.plist" > "$dst"
  launchctl bootout "gui/$(id -u)" "$dst" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$dst"
  echo "loaded $name"
done
echo "timezone: $(readlink /etc/localtime | sed 's#.*/zoneinfo/##')  (the schedule follows it; if you changed it after login, reboot once)"
