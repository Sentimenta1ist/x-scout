"""Hand-drawn covers and small charts for own posts: a spec from the writer → PNG. Same look as the owner's articles (paper,
ink, red marker). Assets (rough.js, lib.js, fonts) live in data/visual/. No image generators."""
import json
import subprocess
import tempfile
from pathlib import Path

from . import config

ASSETS = config.DATA / "visual"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def fit(text, size, width, factor=0.56):
    """Font size that keeps the text inside width (rough average glyph width of the hand font)."""
    return int(min(size, width / max(len(text) * factor, 1)))


def js(spec):
    """→ (width, height, script) or None when the spec is not one we can draw."""
    q = json.dumps
    kind = (spec or {}).get("type")
    if kind == "cover":
        a, b = str(spec.get("line1") or "").strip(), str(spec.get("line2") or "").strip()
        if not a or len(a) > 26 or len(b) > 26:
            return None
        s1, s2 = fit(a, 190, 1500), fit(b or "x", 190, 1500)
        out = f"init(2000,800);T(1000,{215 if b else 300},{q(a)},{{s:{s1},a:'middle',w:800}});"
        if b:  # x 200-1800, y 60-440: X covers the lower part with a gradient
            out += f"T(1000,410,{q(b)},{{s:{s2},a:'middle',w:800,c:P.red}});"
        return 2000, 800, out
    title = str((spec or {}).get("title") or "")
    head = f"T(70,115,{q(title)},{{s:{fit(title, 84, 1440)},w:700}});" if title else ""
    if kind == "bars":
        rows = spec.get("rows") or []
        if not 2 <= len(rows) <= 4 or not all(isinstance(r.get("value"), (int, float)) and r["value"] >= 0 for r in rows):
            return None
        top = max(r["value"] for r in rows) or 1
        step = 680 // len(rows)
        out = "init(1600,900);" + head
        for i, r in enumerate(rows):
            y, w, h = 230 + i * step, max(r["value"] / top * 1050, 8), int(step * 0.42)
            c = "P.red" if i == len(rows) - 1 else "P.gray"
            label, show = str(r.get("label") or ""), str(r.get("show") or r["value"])
            out += (f"T(80,{y},{q(label)},{{s:{fit(label, 60, 1400)}}});R(80,{y + 24},{w:.0f},{h},{{fill:{c},fillStyle:'hachure',hachureGap:16,"
                    f"fillWeight:4,stroke:{c}}});T({w + 110:.0f},{y + 24 + h * 0.72:.0f},{q(show)},{{s:{fit(show, 80, 330)},w:800,c:{c}}});")
        return 1600, 900, out
    if kind == "table":
        cols, rows = spec.get("cols") or [], spec.get("rows") or []
        if not 2 <= len(cols) <= 3 or not 1 <= len(rows) <= 5 or any(len(r) != len(cols) for r in rows):
            return None
        y0 = 250 if title else 130
        wide = 1460 // len(cols)
        step = (860 - y0) // (len(rows) + 1) if len(rows) > 2 else 170
        cell = lambda t, x, y, s, extra="": f"T({x},{y},{q(str(t))},{{s:{fit(str(t), s, wide - 40)}{extra}}});"
        out = "init(1600,900);" + head + "".join(cell(c, 70 + k * wide, y0, 54, ",c:P.gray") for k, c in enumerate(cols))
        out += f"L(60,{y0 + 30},1540,{y0 + 30});"
        for i, r in enumerate(rows):
            y = y0 + 30 + step * i + int(step * 0.65)
            out += "".join(cell(t, 70 + k * wide, y, 62, ",w:800,c:P.red" if k == len(cols) - 1 else "") for k, t in enumerate(r))
        return 1600, 900, out
    if kind == "terminal":
        lines = [str(x) for x in spec.get("lines") or []]
        if not 1 <= len(lines) <= 9 or max(map(len, lines)) > 60:
            return None
        s = min(60, int(1430 / (max(map(len, lines)) * 0.6)))
        out = "init(1600,900,'#17181a');"
        y0 = 450 - (len(lines) - 1) * s * 0.85
        for i, t in enumerate(lines):
            c = "#8f8d88" if t.startswith(("$", "#")) else "#f1efe9"
            out += f"T(90,{y0 + i * s * 1.7:.0f},{q(t)},{{s:{s},f:'Mono',w:500,c:'{c}'}});"
        return 1600, 900, out
    return None


def render(spec, out):
    """→ Path of the PNG, or None when there is nothing to draw (then the post goes out without a picture)."""
    page = js(spec)
    if not page:
        return None
    w, h, script = page
    base = ASSETS.as_uri()
    html = (f"<!DOCTYPE html><meta charset=utf-8><style>@font-face{{font-family:Hand;src:url({base}/Shantell.ttf);font-weight:300 800}}"
            f"@font-face{{font-family:Mono;src:url({base}/JBM.ttf);font-weight:100 800}}</style><body>"
            f"<script src={base}/rough.js></script><script src={base}/lib.js></script><script>{script.replace('</', '<\\/')}</script>")
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "p.html"
        src.write_text(html)
        subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--allow-file-access-from-files",
                        f"--user-data-dir={d}/chrome", "--force-device-scale-factor=1", "--virtual-time-budget=3000",
                        f"--window-size={w},{h}", f"--screenshot={out}", src.as_uri()],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    return Path(out) if Path(out).exists() else None


WALLHAVEN = "https://wallhaven.cc/api/v1/search"


def wallhaven(query, out, pick=5, ratio=(5, 2), size=(2000, 800)):
    """A wallpaper from wallhaven.cc for an article cover (5:2, 2000x800) or a post (16:9, 1600x900): SFW only, landscape,
    centre-cropped to the ratio and scaled.
    → Path or None (no hit, network down): the caller falls back to the drawn cover."""
    import random
    import urllib.parse
    import urllib.request

    q = " ".join(str(query or "").split()[:4])
    if not q:
        return None
    url = lambda w: WALLHAVEN + "?" + urllib.parse.urlencode({"q": w, "categories": "100", "purity": "100", "atleast": "1920x1080",
                                                               "ratios": "16x9,16x10,21x9,32x9", "sorting": "relevance"})
    get = lambda u: urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "x-scout/1.0"}), timeout=30).read()
    try:
        hits = []
        for w in dict.fromkeys([q, *(x for x in q.split() if len(x) > 2)]):  # "chess pieces" finds nothing, "chess" finds 108
            hits = json.loads(get(url(w))).get("data") or []
            if hits:
                q = w
                break
        if not hits:
            return None
        h = random.choice(hits[:pick])
        raw = Path(out).with_suffix(Path(h["path"]).suffix)
        raw.write_bytes(get(h["path"]))
        w, hgt = map(int, h["resolution"].split("x"))
        rw, rh = ratio
        cw, ch = (w, w * rh // rw) if w * rh // rw <= hgt else (hgt * rw // rh, hgt)
        dst = Path(out).with_suffix(".jpg")
        for cmd in (["sips", "-s", "format", "jpeg", str(raw), "--out", str(dst)],
                    ["sips", "--cropToHeightWidth", str(ch), str(cw), str(dst)],
                    ["sips", "-z", str(size[1]), str(size[0]), str(dst)]):
            subprocess.run(cmd, check=True, capture_output=True)
        (dst.parent / (dst.stem + ".source.txt")).write_text(f"{q}\n{h.get('url')}\n{h['path']}\n")
        return dst
    except Exception:  # noqa: BLE001  a missing photo is not worth losing the article
        return None


def wallhaven_best(queries, out, ratio=(5, 2), size=(2000, 800), pick=6):
    """The article cover: the first query that has good photos wins. "Good" = the most favourited SFW landscape photos at
    2560 px wide or more, so a cover is never a random low-effort hit (the owner 2026-12-26). → Path or None."""
    import random
    import urllib.parse
    import urllib.request

    get = lambda u: urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "x-scout/1.0"}), timeout=30).read()
    for q in dict.fromkeys(" ".join(str(x).split()[:3]) for x in queries if str(x or "").strip()):
        try:
            u = WALLHAVEN + "?" + urllib.parse.urlencode({"q": q, "categories": "100", "purity": "100", "atleast": "2560x1080",
                                                          "ratios": "16x9,16x10,21x9,32x9", "sorting": "favorites", "order": "desc"})
            hits = [h for h in json.loads(get(u)).get("data") or [] if (h.get("favorites") or 0) >= 20]
        except Exception:  # noqa: BLE001
            continue
        if not hits:
            continue
        h = random.choice(hits[:pick])
        try:
            raw = Path(out).with_suffix(Path(h["path"]).suffix)
            raw.write_bytes(get(h["path"]))
            w, hgt = map(int, h["resolution"].split("x"))
            rw, rh = ratio
            cw, ch = (w, w * rh // rw) if w * rh // rw <= hgt else (hgt * rw // rh, hgt)
            dst = Path(out).with_suffix(".jpg")
            for cmd in (["sips", "-s", "format", "jpeg", "-s", "formatOptions", "90", str(raw), "--out", str(dst)],
                        ["sips", "--cropToHeightWidth", str(ch), str(cw), str(dst)],
                        ["sips", "-z", str(size[1]), str(size[0]), str(dst)]):
                subprocess.run(cmd, check=True, capture_output=True)
            (dst.parent / (dst.stem + ".source.txt")).write_text(f"{q}\n{h.get('url')}\n{h['path']}\nfavorites {h.get('favorites')}\n")
            return dst
        except Exception:  # noqa: BLE001
            continue
    return None
