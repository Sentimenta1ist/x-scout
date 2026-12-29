# x-scout on a new mac

Everything needed lives in two repos and this file. Logs: `~/Library/Logs/x-scout/`.

| What | Where |
|---|---|
| code, extension, launchd templates | `x-scout` (this repo) |
| prompts, settings, profile, `x-scout.db`, run folders | `x-scout-data` (private) cloned into `data/` |
| scout X session | `data/browser-profile/` (not in git: log in again, step 5) |
| background jobs | `deploy/launchd/*.plist` → `scripts/install-mac.sh` |

## Move to another mac (short way)

1. Old mac: `~/dev/x-scout/scripts/handoff.sh` — stops auto replies there, pushes data and code.
2. New mac, one command:
   ```
   [ -d ~/dev/x-scout ] && git -C ~/dev/x-scout pull -q || git clone -q git@github.com:Sentimenta1ist/x-scout.git ~/dev/x-scout; ~/dev/x-scout/scripts/bootstrap.sh
   ```
   It pulls x-scout, x-scout-data and x-viral-radar, installs deps and launchd, makes this mac the send host (`data/auto/HOST`: only that mac sends, so two macs never double-post) and checks everything, scout login and extension versions included. `scripts/bootstrap.sh --check` repeats only the checks.
3. In Chrome by hand, once: main X account logged in; extensions loaded (or ↻ once). From typer 0.5.0 / radar 0.4.0 on, both reload themselves within a minute after a git pull.

## Steps (what bootstrap does, by hand)

1. Tools: Google Chrome, `brew install uv`, Claude Code CLI (`npm i -g @anthropic-ai/claude-code`) and `claude` once to log in. Auto runs call `claude -p` on Opus.
2. Code and data:
   ```
   git clone git@github.com:Sentimenta1ist/x-scout.git ~/dev/x-scout
   git clone git@github.com:Sentimenta1ist/x-scout-data.git ~/dev/x-scout/data
   ```
3. Timezone: System Settings → General → Date & Time must already show the local zone. Set it before step 6; if it changes later, reboot once (launchd's calendar timer keeps the zone it started with).
4. Extensions in the main Chrome (the one logged into the main X account): `chrome://extensions` → Developer mode → Load unpacked → `~/dev/x-scout/extension` (typer, sends auto replies) and `~/dev/x-viral-radar` (feed radar). After any change in `extension/`, bump `version` in its manifest and press ↻.
5. Scout account: `cd ~/dev/x-scout && uv run python scripts/login_scout.py`, log in to the scout (left) account. Never the main one.
6. Background jobs: `~/dev/x-scout/scripts/install-mac.sh` — server on localhost:8765 (always on) and auto replies at 12:00, 18:00 and 23:00 (start 0–20 min later, 4–5 posts to the writer, cap 14 a day), own stats at 19:30, own posts and the article (published at once) at 20:00. The jobs run through `~/dev/flows/x.py`, which starts the same commands and reports every step to the flows page.
7. Check: `uv run python -m x_scout.auto --replies 2-2` (dry run: searches, writes, nothing sent) → the log shows `search …: 20 posts`, then the drafts.

## Change the schedule or limits
Edit `deploy/launchd/com.xscout.autoreply.plist` (hours, `--replies`, `--cap`), run `scripts/install-mac.sh` again, commit.

## Stop sending
`touch data/auto/PAUSED` (the run also writes it itself after an X warning or 2 send errors); delete the file to resume. `data/auto/PAUSED_POSTS` stops only own posts; posts already in X's scheduler still go out (delete them there).
