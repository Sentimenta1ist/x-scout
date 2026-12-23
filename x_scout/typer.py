"""Server side of the "type" button. The typing itself happens in the owner's own Chrome (main X account) through the
extension in `extension/`: the button stores the draft here and opens the post in a new tab next to x-scout; the
extension takes the draft, types it into the reply box one key at a time and reports back. The owner reads it and
presses Reply himself: nothing clicks Reply or Post. The scout's browser profile is another X account and is never used
for writing.

Opening the post: with "open": true (auto runs, and anything that can't open a tab itself) the URL also goes to an
open queue; the extension's background polls GET /api/type/open and opens it as the active tab of its own window (window not raised; X renders no reply box in a background tab)
with chrome.tabs.create, one per poll, so it lands
in the Chrome profile that has the extension, not in whatever window was last active (2026-12-19: `open -a` put auto
posts into the work profile, where the extension isn't installed, and nothing was typed).

Own posts (content.py, POST /api/own): item["job"] is schedule | article | list, the tab gets #xscout=<id>. schedule goes
through X's own scheduler, article only fills a draft (Publish is the owner's button), list reads the scheduled posts.

Flow: POST /api/type (draft) → extension GET /api/type/next/{id} → status updates POST /api/type/status →
Reply click POST /api/type/sent → `sent` table, card ticked.
"""
from . import db

STATUSES = ("queued", "typing", "waiting", "sent", "already", "error")


class Typer:
    def __init__(self):
        self.pending = {}  # post id → item waiting for its tab
        self.state = {"status": "idle"}
        self.to_open = []  # URLs (with #xscout) for the extension to open in its own profile


    def queue(self, item):
        self.pending[item["id"]] = item
        self.state = {"status": "queued", "id": item["id"], "key": item.get("key")}
        if item.get("open"):
            url = item["url"].split("#")[0] + ("#xscout=" + item["id"] if item.get("job") else "#xscout")
            if url not in self.to_open:
                self.to_open.append(url)

    def next_open(self):
        """The extension polls this; one URL per call. → url or None."""
        return self.to_open.pop(0) if self.to_open else None

    def take(self, post_id):
        """The extension asks for the draft of the post its tab opened. → item or None."""
        return self.pending.get(post_id)

    def report(self, post_id, status, typed=None, error=None, alarm=False, result=None):
        if status not in STATUSES:
            return
        it = self.pending.get(post_id) or {}
        self.state = {"status": status, "id": post_id, "key": it.get("key")}
        if typed is not None:
            self.state["typed"] = typed
            self.state["exact"] = typed.strip() == (it.get("draft") or "").strip()
        if error:
            self.state["error"] = str(error)[:200]
        if alarm:
            self.state["alarm"] = True
        if it.get("job"):  # own posts (content.py): scheduled post, article draft, list. Not replies: nothing goes to `sent`.
            if result is not None:
                self.state["result"] = str(result)[:4000]
            if status in ("sent", "error"):
                self.pending.pop(post_id, None)
            return
        if status == "already" and it:
            db.log_sent(it["run_id"], it, None, "already")
            if it.get("key"):
                db.set_check(it["run_id"], it["key"], True)
            self.pending.pop(post_id, None)

    def sent(self, post_id, text):
        it = self.pending.pop(post_id, None)
        if not it:
            return False
        db.log_sent(it["run_id"], it, text, "sent")
        if it.get("key"):
            db.set_check(it["run_id"], it["key"], True)
        self.state = {"status": "sent", "id": post_id, "key": it.get("key")}
        return True


typer = Typer()
