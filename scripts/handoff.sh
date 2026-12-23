#!/bin/zsh
# On the OLD mac before moving: stop auto replies and own posts here and push all data, so bootstrap.sh on the new mac starts from it.
set -euo pipefail
REPO=${0:A:h:h}
for j in autoreply content; do
  P=$HOME/Library/LaunchAgents/com.xscout.$j.plist
  [[ -f $P ]] && { launchctl bootout "gui/$(id -u)" "$P" 2>/dev/null || true; mv "$P" "$P.off"; echo "$j stopped on this mac"; }
done
pgrep -f "x_scout.(auto|content)" >/dev/null && echo "warning: an auto run is still going, wait for it to end and run this again" && exit 1
(cd "$REPO" && uv run python -c "from x_scout import auto; auto.sync_data('auto: handoff from this mac')")
for d in "$REPO" "$REPO/data" "$HOME/dev/x-viral-radar"; do
  [[ -d $d/.git ]] || continue
  if [[ -n $(git -C "$d" status --porcelain --untracked-files=no) ]]; then echo "uncommitted changes in $d, commit them first"; exit 1; fi
  git -C "$d" push -q 2>/dev/null; echo "pushed $(basename $d): $(git -C "$d" log --oneline -1)"
done
echo "done. On the new mac:"
echo '  [ -d ~/dev/x-scout ] && git -C ~/dev/x-scout pull -q || git clone -q git@github.com:Sentimenta1ist/x-scout.git ~/dev/x-scout; ~/dev/x-scout/scripts/bootstrap.sh'
