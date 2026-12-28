"""Render the profile cards in assets/ from this year's commit history.

Adapted from CoderDayton/CoderDayton's generator: same cards, with a
language-share panel, a compact Discord presence strip, and a lighter palette
lifted from this desktop (NordCustom / kitty surfaces, Nord accents, the
ocean-blue avatar and the bar accent).

Needs GH_TOKEN for the stats cards. With a token that can read private repos,
their commits count toward the totals; private repo names never appear on a
card. Discord presence comes from Lanyard and is cached in data/discord.json.
"""
from __future__ import annotations

import argparse
import base64
import collections
import datetime as dt
import html
import json
import math
import os
import pathlib
import re
import statistics
import sys
import time
import tomllib
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parent.parent
W = 840
P = dict(bg="#121821", pane="#1a222e", line="#334052", grid="#232d3b",
         ink="#eceff4", dim="#98a6bc", faint="#5e6d85",
         teal="#88c0d0", blue="#81a1c1", amber="#ebcb8b",
         pink="#d68fa6", violet="#b48ead", lime="#a3be8c")
LANG_COLORS = {"TypeScript": P["blue"], "CSS": P["teal"], "HTML": P["amber"],
               "Rust": P["pink"], "JavaScript": P["lime"], "Python": P["violet"],
               "Shell": P["teal"], "C++": P["blue"], "other": P["faint"]}
LANG_FALLBACK = [P["blue"], P["teal"], P["amber"], P["pink"], P["lime"], P["violet"]]
DAYS = ["Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays"]
STATUS_TEXT = {"online": "online", "idle": "idle", "dnd": "do not disturb", "offline": "offline"}
STATUS_COLOR = {"online": P["lime"], "idle": P["amber"], "dnd": P["pink"], "offline": P["faint"]}
e = html.escape


def gql(query: str, **variables) -> dict:
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {os.environ['GH_TOKEN']}", "Content-Type": "application/json"},
    )
    # GitHub's GraphQL endpoint intermittently returns 502/503/504; retry with backoff.
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                body = json.load(r)
            break
        except urllib.error.HTTPError as err:
            if err.code < 500 or attempt == 4:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == 4:
                raise
        time.sleep(2 ** attempt * 3)
    if body.get("errors"):
        raise RuntimeError(body["errors"])
    return body["data"]


REPOS_Q = """query($c:String){viewer{id login repositories(first:100,after:$c,ownerAffiliations:OWNER,isArchived:false){
pageInfo{hasNextPage endCursor} nodes{name isPrivate isEmpty primaryLanguage{name}
languages(first:100,orderBy:{field:SIZE,direction:DESC}){edges{size node{name}}}}}}}"""
HIST_Q = """query($o:String!,$r:String!,$a:ID!,$s:GitTimestamp!,$c:String){repository(owner:$o,name:$r){
defaultBranchRef{target{... on Commit{history(first:100,after:$c,since:$s,author:{id:$a}){
pageInfo{hasNextPage endCursor} nodes{committedDate messageHeadline additions deletions}}}}}}}"""


def fetch_commits(since: dt.datetime) -> tuple[list[dict], collections.Counter]:
    repos, cur, login, viewer_id = [], None, None, None
    lang_bytes: collections.Counter = collections.Counter()
    while True:
        v = gql(REPOS_Q, c=cur)["viewer"]
        login, viewer_id = v["login"], v["id"]
        nodes = v["repositories"]["nodes"]
        repos += nodes
        for repo in nodes:
            if repo["name"].lower() == login.lower():
                continue
            for edge in (repo.get("languages") or {}).get("edges", []):
                lang_bytes[edge["node"]["name"]] += edge["size"]
        if not v["repositories"]["pageInfo"]["hasNextPage"]:
            break
        cur = v["repositories"]["pageInfo"]["endCursor"]
    out = []
    for repo in repos:
        if repo["name"].lower() == login.lower():
            continue
        cur = None
        while True:
            ref = gql(HIST_Q, o=login, r=repo["name"], a=viewer_id, s=since.isoformat(), c=cur)["repository"]["defaultBranchRef"]
            if not ref:
                break
            h = ref["target"]["history"]
            lang = (repo["primaryLanguage"] or {}).get("name")
            out += [{**n, "lang": lang} for n in h["nodes"]]
            if not h["pageInfo"]["hasNextPage"]:
                break
            cur = h["pageInfo"]["endCursor"]
    return out, lang_bytes


def streaks(days: set[dt.date], today: dt.date) -> tuple[int, int]:
    """(longest, current). The current streak survives a quiet today."""
    best = run = 0
    prev = None
    for d in sorted(days):
        run = run + 1 if prev and (d - prev).days == 1 else 1
        best, prev = max(best, run), d
    cur, d = 0, today if today in days else today - dt.timedelta(days=1)
    while d in days:
        cur, d = cur + 1, d - dt.timedelta(days=1)
    return best, cur


def language_shares(lang_bytes: dict, top: int = 6) -> list[dict]:
    """Whole-percent byte shares for the top languages, remainder as 'other'."""
    items = sorted(lang_bytes.items(), key=lambda kv: (-kv[1], kv[0]))
    total = sum(v for _, v in items)
    if not total:
        return []
    raw = [(name, v * 100 / total) for name, v in items[:top]]
    rest = 100 - sum(p for _, p in raw)
    if rest > 0:
        raw.append(("other", rest))
    floors = [int(math.floor(p)) for _, p in raw]
    remaining = 100 - sum(floors)
    order = sorted(range(len(raw)), key=lambda i: (-(raw[i][1] - floors[i]), i))
    for k in range(remaining):
        floors[order[k % len(order)]] += 1
    return [dict(name=name, pct=floors[i]) for i, (name, _) in enumerate(raw)]


def lang_color(name: str, i: int = 0) -> str:
    return LANG_COLORS.get(name, LANG_FALLBACK[i % len(LANG_FALLBACK)])


def compute(commits: list[dict], now: dt.datetime, lang_bytes: dict | None = None) -> dict:
    tz = now.tzinfo
    for c in commits:
        c["t"] = dt.datetime.fromisoformat(c["committedDate"].replace("Z", "+00:00")).astimezone(tz)
    today = now.date()
    days = {c["t"].date() for c in commits}
    best, cur = streaks(days, today)
    hours = [0] * 24
    grid = [[0] * 24 for _ in range(7)]
    months: dict[str, list[int]] = {dt.date(now.year, m, 1).strftime("%b"): [0, 0] for m in range(1, now.month + 1)}
    for c in commits:
        hours[c["t"].hour] += 1
        grid[c["t"].weekday()][c["t"].hour] += 1
        mo = months[c["t"].strftime("%b")]
        mo[0] += c["additions"]
        mo[1] += c["deletions"]
    n = len(commits) or 1
    off = int((now.utcoffset() or dt.timedelta()).total_seconds() // 60)
    sign = "+" if off >= 0 else "-"
    tz_label = f"UTC{sign}{abs(off) // 60}" + (f":{abs(off) % 60:02d}" if off % 60 else "")
    shares = language_shares(lang_bytes or {})
    return dict(
        year=now.year, n=len(commits), active=len(days), span=(today - dt.date(now.year, 1, 1)).days + 1,
        best=best, cur=cur, week=sum(1 for c in commits if (today - c["t"].date()).days < 7),
        hours=hours, grid=grid, months=months,
        langs=[s["name"] for s in shares if s["name"] != "other"], shares=shares,
        add=sum(c["additions"] for c in commits), dele=sum(c["deletions"] for c in commits),
        median=statistics.median([c["additions"] + c["deletions"] for c in commits]) if commits else 0,
        night=sum(1 for c in commits if c["t"].hour >= 22 or c["t"].hour < 6) / n,
        last=max((c["t"] for c in commits), default=None), tz=tz_label,
    )


def font_css() -> str:
    f = lambda n: base64.b64encode((ROOT / "fonts" / n).read_bytes()).decode()
    return (f"@font-face{{font-family:SG;font-weight:600;src:url(data:font/woff2;base64,{f('space-grotesk-600.woff2')}) format('woff2')}}"
            f"@font-face{{font-family:JBM;src:url(data:font/woff2;base64,{f('jetbrains-mono-400.woff2')}) format('woff2')}}")


MONO = "font-family:JBM,'JetBrains Mono',ui-monospace,monospace"
DISP = "font-family:SG,'Space Grotesk',system-ui,sans-serif"
BASE = (f".d{{{MONO};fill:{P['dim']};font-size:11px}}.k{{{MONO};fill:{P['ink']};font-size:12px}}"
        f".n{{{DISP};fill:{P['ink']};font-weight:600}}.lbl{{{MONO};font-size:11px;letter-spacing:.08em}}"
        ".fu{animation:fu .7s cubic-bezier(.2,.8,.2,1) both}@keyframes fu{from{opacity:0;transform:translateY(5px)}}"
        "@media (prefers-reduced-motion: reduce){*{animation:none!important}}")


def svg(h: int, body: str, style: str, label: str, fonts: str) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{h}" viewBox="0 0 {W} {h}" role="img" '
            f'aria-label="{e(label)}"><title>{e(label)}</title><style>{fonts}{BASE}{style}</style>'
            f'<rect width="{W}" height="{h}" rx="14" fill="{P["bg"]}"/>{body}</svg>\n')


def pane(x, y, w, h, title, active=False, note=""):
    t = f" {title} ".upper()
    out = (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="9" fill="{P["pane"]}" stroke="{P["line"]}"/>'
           f'<rect x="{x+14}" y="{y-7}" width="{len(t)*6.9+4:.0f}" height="14" fill="{P["bg"]}"/>'
           f'<text x="{x+16}" y="{y+4}" class="lbl" fill="{P["teal"] if active else P["dim"]}">{e(t)}</text>')
    if note:
        out += (f'<rect x="{x+w-14-len(note)*6.6-8:.0f}" y="{y-7}" width="{len(note)*6.6+8:.0f}" height="14" fill="{P["bg"]}"/>'
                f'<text x="{x+w-18}" y="{y+4}" text-anchor="end" class="d">{e(note)}</text>')
    return out


def kv(x, y, v, k, size=26, col=None):
    return (f'<text x="{x}" y="{y}" class="n" style="font-size:{size}px" fill="{col or P["ink"]}">{e(v)}</text>'
            f'<text x="{x}" y="{y+17}" class="d">{e(k)}</text>')


def short(n: int) -> str:
    return f"{n/1e6:.1f}M" if n >= 1e6 else f"{n/1e3:.1f}k" if n >= 1e4 else f"{n:,}"


def header(S, cfg, fonts):
    last = f"last commit {S['last'].strftime('%b %-d').lower()}" if S["last"] else "no commits yet"
    cells = [(f'{S["n"]:,}', f"commits in {S['year']}"), (f'{S["active"]}/{S["span"]}', "days with a commit"),
             (f'{S["best"]}d', "longest streak"), (str(S["week"]), "commits, last 7 days")]
    tiles = "".join(f'<g class="fu" style="animation-delay:{150 + i*110}ms">'
                    f'{kv(372 + (i % 2) * 220, 92 + (i // 2) * 66, v, k, 26, P["amber"] if i == 0 else None)}</g>'
                    for i, (v, k) in enumerate(cells))
    bio = e(cfg["bio"]).replace("(totally)", f'<tspan fill="{P["teal"]}">(totally)</tspan>')
    st = (".rip{transform-box:fill-box;transform-origin:center;animation:rp 2.4s ease-out infinite}"
          "@keyframes rp{from{transform:scale(1);opacity:.6}to{transform:scale(3.2);opacity:0}}")
    body = f'''{pane(20, 24, 320, 186, "id", True)}{pane(352, 24, 468, 186, str(S["year"]), False, "updated hourly")}
<text x="44" y="110" class="n" style="font-size:64px;letter-spacing:-.03em">{e(cfg["name"])}</text>
<text x="46" y="142" class="k">{bio}</text>
<circle class="rip" cx="50" cy="174" r="4" fill="none" stroke="{P["teal"]}"/><circle cx="50" cy="174" r="4" fill="{P["teal"]}"/>
<text x="62" y="178" class="d">{e(last)}</text>{tiles}'''
    return svg(230, body, st, f'{cfg["name"]}: {cfg["bio"]}', fonts)


def clock(S, fonts):
    cx, cy, r0, r1 = 150, 176, 42, 104
    hrs = S["hours"]
    peak = max(hrs) or 1
    ph = hrs.index(max(hrs))
    bars, ticks = [], []
    for h, n in enumerate(hrs):
        a = h / 24 * 2 * math.pi - math.pi / 2
        a0, a1 = a - 0.11, a + 0.11
        rr = r0 + (r1 - r0) * n / peak
        col = P["amber"] if h == ph else (P["teal"] if h >= 22 or h < 6 else P["faint"])
        p = lambda r, ang: f"{cx + r*math.cos(ang):.1f},{cy + r*math.sin(ang):.1f}"
        bars.append(f'<path class="cb{" pk" if h == ph else ""}" style="animation-delay:{h*35}ms" fill="{col}" '
                    f'd="M{p(r0,a0)}L{p(rr,a0)}A{rr:.1f},{rr:.1f} 0 0 1 {p(rr,a1)}L{p(r0,a1)}A{r0},{r0} 0 0 0 {p(r0,a0)}Z"/>')
        if h % 6 == 0:
            ticks.append(f'<text x="{cx + (r1+14)*math.cos(a):.0f}" y="{cy + (r1+14)*math.sin(a) + 4:.0f}" text-anchor="middle" class="d">{h:02d}</text>')
    hand = (f'<g class="hand"><line x1="{cx}" y1="{cy-r0+2}" x2="{cx}" y2="{cy-r1-6}" stroke="{P["ink"]}" stroke-opacity=".45" '
            f'stroke-linecap="round"/><circle cx="{cx}" cy="{cy-r1-6}" r="2.5" fill="{P["ink"]}"/></g>')
    center = (f'<text x="{cx}" y="{cy-2}" text-anchor="middle" class="n" style="font-size:20px" fill="{P["amber"]}">{ph:02d}:00</text>'
              f'<text x="{cx}" y="{cy+14}" text-anchor="middle" class="d">peak hour</text>')
    gx, gy, cs = 330, 70, 19
    gmax = max(max(r) for r in S["grid"]) or 1
    cells = []
    for d, row in enumerate(S["grid"]):
        cells.append(f'<text x="{gx-14}" y="{gy + d*cs + 13}" class="d" text-anchor="middle">{"MTWTFSS"[d]}</text>')
        for h, n in enumerate(row):
            fill = f'fill="{P["teal"]}" fill-opacity="{0.08 + 0.92 * (n / gmax) ** 0.7:.2f}"' if n else f'fill="{P["grid"]}"'
            cells.append(f'<rect class="hc" style="animation-delay:{(d+h)*22}ms" x="{gx + h*cs}" y="{gy + d*cs}" '
                         f'width="{cs-3}" height="{cs-3}" rx="3" {fill}/>')
    cells.append(f'<rect class="ph" x="{gx-2}" y="{gy-2}" width="{cs+1}" height="{7*cs+1}" rx="4" fill="{P["ink"]}" '
                 f'fill-opacity=".05" stroke="{P["ink"]}" stroke-opacity=".35"/>')
    cells += [f'<text x="{gx + h*cs + 8}" y="{gy + 7*cs + 14}" text-anchor="middle" class="d">{h:02d}</text>' for h in (0, 6, 12, 18, 23)]
    wd = [sum(r) for r in S["grid"]]
    facts = (f'<text x="{gx}" y="{gy + 7*cs + 50}" class="k"><tspan fill="{P["amber"]}">{S["night"]*100:.0f}%</tspan>'
             f'<tspan fill="{P["dim"]}"> of commits land between 22:00 and 06:00 · busiest on </tspan>{DAYS[wd.index(max(wd))]}</text>')
    st = (f".cb{{transform-origin:{cx}px {cy}px;animation:cg .8s cubic-bezier(.2,.8,.2,1) both}}@keyframes cg{{from{{transform:scale(.4);opacity:0}}}}"
          ".pk{animation:cg .8s cubic-bezier(.2,.8,.2,1) both,gl 3s ease-in-out 1s infinite}@keyframes gl{50%{opacity:.6}}"
          f".hand{{transform-origin:{cx}px {cy}px;animation:rot 24s linear infinite}}@keyframes rot{{to{{transform:rotate(360deg)}}}}"
          ".hc{animation:hf .5s ease-out both}@keyframes hf{from{opacity:0}}"
          f".ph{{animation:ph 24s steps(24) infinite}}@keyframes ph{{to{{transform:translateX({24*cs}px)}}}}")
    body = f'''{pane(20, 24, 260, 300, "commit clock", True, S["tz"])}{pane(292, 24, 528, 300, "when", False, f'{S["n"]:,} commits')}
<circle cx="{cx}" cy="{cy}" r="{r1}" fill="none" stroke="{P["grid"]}"/>
{"".join(bars)}{hand}{"".join(ticks)}{center}{"".join(cells)}{facts}'''
    return svg(344, body, st, "When I commit", fonts)


def shape(S, fonts):
    shares = S["shares"]
    bar, leg, lx, ly, x = [], [], 44, 128, 44
    for i, item in enumerate(shares):
        k, v = item["name"], item["pct"]
        col = lang_color(k, i)
        w = 732 * v / 100
        bar.append(f'<rect class="hb" style="animation-delay:{i*70}ms" x="{x:.1f}" y="70" width="{max(w-3, 1):.1f}" height="22" rx="3" fill="{col}"/>')
        label = f"{k.lower()} {v}%"
        if lx + len(label) * 7.2 + 18 > 790:
            lx, ly = 44, ly + 20
        leg.append(f'<g class="fu" style="animation-delay:{400 + i*60}ms"><rect x="{lx:.1f}" y="{ly-9}" width="9" height="9" rx="2" fill="{col}"/>'
                   f'<text x="{lx+14:.1f}" y="{ly}" class="k">{e(label)}</text></g>')
        lx += len(label) * 7.2 + 30
        x += w
    mo = S["months"]
    peak = max((max(a, d) for a, d in mo.values()), default=0) or 1
    by, hh = 282, 70
    bw = min(50, (656 - 10 * (len(mo) - 1)) / max(len(mo), 1))
    ch = []
    for i, (m, (a, d)) in enumerate(mo.items()):
        ha, hd = max(hh * a / peak, 1.5), max(hh * d / peak, 1.5)
        x0 = 44 + i * (bw + 10)
        ch.append(f'<rect class="vb up" style="animation-delay:{i*50}ms" x="{x0:.1f}" y="{by-ha:.1f}" width="{bw:.1f}" height="{ha:.1f}" rx="2" fill="{P["teal"]}"/>'
                  f'<rect class="vb dn" style="animation-delay:{i*50}ms" x="{x0:.1f}" y="{by+2}" width="{bw:.1f}" height="{hd:.1f}" rx="2" fill="{P["pink"]}" fill-opacity=".8"/>'
                  f'<text x="{x0+bw/2:.1f}" y="{by+hh+18}" text-anchor="middle" class="d">{m.lower()}</text>')
    nums = "".join(kv(716, 222 + i * 54, v, k, 20, c) for i, (v, k, c) in enumerate([
        (f'+{short(S["add"])}', "lines added", P["teal"]), (f'-{short(S["dele"])}', "lines removed", P["pink"]),
        (f'{S["median"]:.0f}', "median diff", None)]))
    st = (".hb{transform-box:fill-box;animation:gx .9s cubic-bezier(.2,.8,.2,1) both}@keyframes gx{from{transform:scaleX(0)}}"
          ".vb{transform-box:fill-box;animation:gy .7s ease-out both}.up{transform-origin:bottom}.dn{transform-origin:top}"
          "@keyframes gy{from{transform:scaleY(0)}}")
    body = f'''{pane(20, 24, 800, 136, "languages", True, "share across owned repos")}
{"".join(bar)}{"".join(leg)}
{pane(20, 176, 800, 222, "churn by month", False, "added ↑  removed ↓")}
<line x1="44" y1="{by+1}" x2="700" y2="{by+1}" stroke="{P["line"]}"/>{"".join(ch)}{nums}'''
    return svg(418, body, st, "Languages and churn by month", fonts)


# --------------------------------------------------------------------------
# Discord presence (Lanyard)
# --------------------------------------------------------------------------


def http_bytes(url: str, headers: dict | None = None, timeout: int = 20, attempts: int = 3) -> tuple[bytes, str]:
    merged = {"User-Agent": "omaiirr-profile-readme", "Accept": "application/json, image/*;q=0.8", **(headers or {})}
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=merged), timeout=timeout) as r:
                return r.read(), (r.headers.get("Content-Type") or "")
        except urllib.error.HTTPError as err:
            if err.code not in (429, 500, 502, 503, 504) or attempt == attempts - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == attempts - 1:
                raise
        time.sleep(1.5 * (attempt + 1) ** 2)
    raise RuntimeError(f"Could not fetch {url}")


def image_data_uri(url: str | None, fallback_type: str = "image/png", attempts: int = 2) -> str | None:
    if not url:
        return None
    try:
        raw, ctype = http_bytes(url, {"Accept": "image/*"}, timeout=20, attempts=attempts)
    except Exception:
        return None
    if not raw or len(raw) > 450_000:
        return None
    mime = (ctype.split(";")[0] or fallback_type).strip()
    if not mime.startswith("image/"):
        mime = fallback_type
    return f"data:{mime};base64,{base64.b64encode(raw).decode()}"


def refresh_presence(cfg: dict):
    """Fetch Lanyard and return a render-ready record, caching it on disk."""
    path = ROOT / "data" / "discord.json"
    prev = None
    if path.exists():
        try:
            prev = json.loads(path.read_text())
        except Exception:
            prev = None
    uid = str(cfg["discord_user_id"])
    try:
        raw, _ = http_bytes(f"https://api.lanyard.rest/v1/users/{uid}")
        body = json.loads(raw)
    except Exception as err:
        print(f"Discord presence unavailable ({err}); using cached snapshot.", file=sys.stderr)
        return prev
    if not (isinstance(body, dict) and body.get("success") and body.get("data")):
        print("Unexpected Lanyard response; using cached snapshot.", file=sys.stderr)
        return prev

    d = body["data"]
    user = d.get("discord_user") or {}
    status = d.get("discord_status") if d.get("discord_status") in STATUS_TEXT else "offline"
    display = user.get("global_name") or user.get("display_name") or user.get("username") or cfg.get("name") or "omairr"
    username = user.get("username") or cfg.get("name") or "omairr"
    avatar_url = (f"https://cdn.discordapp.com/avatars/{user.get('id') or uid}/{user['avatar']}.png?size=64"
                  if user.get("avatar") else None)

    acts = d.get("activities") if isinstance(d.get("activities"), list) else []
    custom_act = next((a for a in acts if a.get("type") == 4), None)
    custom = None
    if custom_act:
        if custom_act.get("state"):
            custom = str(custom_act["state"]).strip() or None
        elif (custom_act.get("emoji") or {}).get("name"):
            custom = f":{custom_act['emoji']['name']}:"

    spotify = None
    if d.get("listening_to_spotify") and d.get("spotify"):
        s = d["spotify"]
        spotify = {"song": s.get("song") or "Unknown track", "artist": s.get("artist") or "Unknown artist",
                   "album": s.get("album") or "", "trackId": s.get("track_id"), "albumArtUrl": s.get("album_art_url")}

    other = next((a for a in acts if a.get("type") != 4
                  and not (a.get("name") == "Spotify" or str(a.get("id") or "").startswith("spotify:"))
                  and a.get("name")), None)
    activity = None
    if other and not spotify:
        app_id = other.get("application_id")
        large = (other.get("assets") or {}).get("large_image")
        image_url = (f"https://cdn.discordapp.com/app-assets/{app_id}/{large}.png"
                     if app_id and large and re.fullmatch(r"[A-Za-z0-9_]+", str(large)) else None)
        activity = {"name": other.get("name"), "details": other.get("details"), "state": other.get("state"),
                    "imageUrl": image_url}

    signature_obj = {
        "displayName": display, "username": username, "status": status,
        "spotify": [spotify["song"], spotify["artist"], spotify["album"], spotify["trackId"], spotify["albumArtUrl"]]
        if spotify else None,
        "customStatus": custom,
        "activity": [activity["name"], activity["details"], activity["state"], activity["imageUrl"]]
        if activity else None,
        "avatarUrl": avatar_url,
    }
    signature = json.dumps(signature_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if prev and prev.get("signature") == signature:
        return prev

    avatar = (prev.get("avatar") if prev and prev.get("avatarUrl") == avatar_url and prev.get("avatar")
              else image_data_uri(avatar_url, "image/png"))
    if spotify:
        art_url = spotify.get("albumArtUrl")
        small = art_url.replace("/ab67616d0000b273", "/ab67616d00004851") if art_url else None
        reuse = (prev.get("spotify") or {}).get("art") if prev and (prev.get("spotify") or {}).get("albumArtUrl") == art_url else None
        art = reuse or image_data_uri(small, "image/jpeg")
        if not art and small != art_url:
            art = image_data_uri(art_url, "image/jpeg")
        spotify["art"] = art
    if activity:
        img_url = activity.get("imageUrl")
        reuse = (prev.get("activity") or {}).get("image") if prev and (prev.get("activity") or {}).get("imageUrl") == img_url else None
        activity["image"] = reuse or image_data_uri(img_url, "image/png")

    now = dt.datetime.now(dt.timezone.utc)
    last_seen = None
    if status == "offline":
        if prev and prev.get("status") != "offline" and prev.get("fetchedAt"):
            # fetchedAt only moves when the visible presence changes, so it is a
            # trustworthy "last seen" time only if that change was recent.
            try:
                prev_at = dt.datetime.fromisoformat(prev["fetchedAt"].replace("Z", "+00:00"))
                age = (now - prev_at).total_seconds()
                last_seen = prev["fetchedAt"] if 0 <= age <= 6 * 3600 else None
            except ValueError:
                last_seen = None
        else:
            last_seen = (prev or {}).get("lastSeenAt")

    record = {
        "fetchedAt": now.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "id": user.get("id") or uid,
        "displayName": display, "username": username, "status": status, "lastSeenAt": last_seen,
        "avatarUrl": avatar_url, "avatar": avatar, "spotify": spotify,
        "customStatus": custom, "activity": activity, "signature": signature,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    return record


def short_date_in_tz(value, tz) -> str:
    if not value:
        return ""
    try:
        t = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        if tz is not None:
            t = t.astimezone(tz)
    except (ValueError, TypeError):
        return ""
    return f"{t.strftime('%b')} {t.day}"


def truncate(value, limit: int) -> str:
    s = " ".join(str(value or "").split())
    return s if len(s) <= limit else s[: limit - 3].rstrip() + "..."


def discord(presence, fonts, tz=None) -> str:
    H = 116
    d = presence or {}
    status = d.get("status") if d.get("status") in STATUS_TEXT else "offline"
    offline = status == "offline"
    status_text = STATUS_TEXT[status]
    status_color = STATUS_COLOR[status]
    spotify = (d.get("spotify") or None) if not offline else None
    activity = (d.get("activity") or None) if not offline and not spotify else None
    custom = (d.get("customStatus") or None) if not offline and not spotify and not activity else None
    display = d.get("displayName") or "omairr"

    art, active, parts, artist = None, False, None, ""
    if offline:
        mode, title = "offline", display
        when = short_date_in_tz(d.get("lastSeenAt"), tz) if d.get("lastSeenAt") else ""
        subtitle = f"offline · last seen {when}" if when else "offline · not around right now"
    elif spotify:
        mode, active = "spotify", True
        title = spotify.get("song") or "Unknown track"
        art = spotify.get("art")
        artist = truncate(spotify.get("artist") or "Unknown artist", 28)
        album = truncate(spotify.get("album") or "", 36)
        subtitle = " · ".join(x for x in (artist, album) if x)
        parts = (artist, album)
    elif activity:
        mode, active = "activity", True
        title = activity.get("name") or "Activity"
        art = activity.get("image")
        subtitle = " · ".join(x for x in (activity.get("details"), activity.get("state")) if x) or "activity"
    elif custom:
        mode, active = "status", True
        title = custom
        subtitle = f"custom status · {status_text}"
    else:
        mode = "quiet"
        title = display
        subtitle = f"{status_text} · no activity right now"

    title = truncate(title, 58)
    if parts:
        sub_markup = f'<tspan fill="{P["dim"]}">{e(parts[0])}</tspan>'
        if parts[1]:
            sub_markup += f'<tspan fill="{P["faint"]}"> · </tspan><tspan fill="{P["dim"]}">{e(parts[1])}</tspan>'
    else:
        subtitle = truncate(subtitle, 86)
        sub_markup = e(subtitle)

    if offline:
        label = f"{display} on Discord: {subtitle}"
    elif mode == "spotify":
        label = f"{display} on Discord: listening to {title} by {artist}"
    elif mode == "activity":
        label = f"{display} on Discord: {title} ({subtitle})"
    elif mode == "status":
        label = f"{display} on Discord: {title} ({subtitle})"
    else:
        label = f"{display} on Discord: {subtitle}"

    st = (".eq{transform-box:fill-box;transform-origin:center bottom;animation:eq 1.05s ease-in-out infinite}"
          "@keyframes eq{0%,100%{transform:scaleY(.28)}50%{transform:scaleY(1)}}")
    defs = []
    if d.get("avatar"):
        defs.append('<clipPath id="dcAv"><rect x="38" y="36" width="44" height="44" rx="9"/></clipPath>')
    if art:
        defs.append('<clipPath id="dcArt"><rect x="760" y="36" width="44" height="44" rx="9"/></clipPath>')

    body = [pane(20, 16, 800, 84, "on discord", True, status_text)]
    # avatar + status pip
    body.append('<g class="fu" style="animation-delay:40ms">')
    body.append(f'<rect x="38" y="36" width="44" height="44" rx="9" fill="{P["grid"]}"/>')
    if d.get("avatar"):
        fade = ' opacity=".5"' if offline else ""
        body.append(f'<image href="{d["avatar"]}" x="38" y="36" width="44" height="44" preserveAspectRatio="xMidYMid slice" clip-path="url(#dcAv)"{fade}/>')
    else:
        initial = (str(display).strip()[:1] or "o").upper()
        body.append(f'<text x="60" y="66" text-anchor="middle" style="{DISP}" font-size="20" font-weight="600" fill="{P["teal"]}">{e(initial)}</text>')
    body.append(f'<rect x="38" y="36" width="44" height="44" rx="9" fill="none" stroke="{P["line"]}"/>')
    body.append(f'<circle cx="79.5" cy="76.5" r="5.2" fill="{status_color}" stroke="{P["pane"]}" stroke-width="2.4"/>')
    body.append('</g>')

    # title + subtitle (+ equalizer while listening)
    has_eq = mode == "spotify"
    body.append('<g class="fu" style="animation-delay:100ms">')
    if has_eq:
        heights = [8, 12, 7, 11]
        delays = [-0.2, -0.55, -0.35, -0.75]
        durations = [0.95, 1.15, 0.85, 1.05]
        for i, h in enumerate(heights):
            bx = 96 + i * 4.2
            body.append(f'<rect class="eq" x="{bx:.1f}" y="{74 - h:.1f}" width="2.4" height="{h}" rx="1.2" '
                        f'fill="{P["teal"]}" style="animation-delay:{delays[i]}s;animation-duration:{durations[i]}s"/>')
    sub_x = 117 if has_eq else 96
    body.append(f'<text x="96" y="54" class="n" style="font-size:17px">{e(title)}</text>')
    body.append(f'<text x="{sub_x}" y="73" style="{MONO};font-size:11.5px" fill="{P["dim"]}">{sub_markup}</text>')
    body.append('</g>')

    # right-hand artwork / signal tile
    tx, ty, tile = 760, 36, 44
    body.append('<g class="fu" style="animation-delay:180ms">')
    body.append(f'<rect x="{tx}" y="{ty}" width="{tile}" height="{tile}" rx="9" fill="{P["grid"]}"/>')
    if art:
        body.append(f'<image href="{art}" x="{tx}" y="{ty}" width="{tile}" height="{tile}" preserveAspectRatio="xMidYMid slice" clip-path="url(#dcArt)"/>')
    else:
        heights = [10, 16, 22, 12, 18] if active else [4, 6, 8, 5, 7]
        base_y = 68 if active else 65.5
        delays = [-0.15, -0.6, -0.4, -0.8, -0.05]
        durations = [0.95, 1.2, 0.85, 1.1, 1.0]
        color = P["teal"] if active else (P["faint"] if offline else P["dim"])
        for i, h in enumerate(heights):
            bx = 765.7 + i * 7.4
            if active:
                body.append(f'<rect class="eq" x="{bx:.1f}" y="{base_y - h:.1f}" width="3" height="{h}" rx="1.5" '
                            f'fill="{color}" style="animation-delay:{delays[i]}s;animation-duration:{durations[i]}s"/>')
            else:
                body.append(f'<rect x="{bx:.1f}" y="{base_y - h:.1f}" width="3" height="{h}" rx="1.5" fill="{color}"/>')
    body.append(f'<rect x="{tx}" y="{ty}" width="{tile}" height="{tile}" rx="9" fill="none" stroke="{P["line"]}"/>')
    body.append('</g>')

    prefix = f"<defs>{''.join(defs)}</defs>" if defs else ""
    return svg(H, prefix + "".join(body), st, label, fonts)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--discord-only", action="store_true", help="refresh only assets/discord.svg (no GitHub API)")
    parser.add_argument("--no-discord", action="store_true", help="refresh only the stats cards (no Lanyard call)")
    args = parser.parse_args(argv)
    if args.discord_only and args.no_discord:
        parser.error("--discord-only and --no-discord cannot be combined")
    cfg = tomllib.loads((ROOT / "profile.toml").read_text())
    tz = ZoneInfo(cfg["timezone"])
    fonts = font_css()
    out = ROOT / "assets"
    out.mkdir(exist_ok=True)
    presence = None if args.no_discord else refresh_presence(cfg)
    if args.discord_only:
        (out / "discord.svg").write_text(discord(presence, fonts, tz))
        print("Refreshed assets/discord.svg", file=sys.stderr)
        return
    if not os.environ.get("GH_TOKEN"):
        raise SystemExit("GH_TOKEN is required to refresh stats (or run with --discord-only).")
    now = dt.datetime.now(tz)
    since = dt.datetime(now.year, 1, 1, tzinfo=tz).astimezone(dt.timezone.utc)
    commits, lang_bytes = fetch_commits(since)
    S = compute(commits, now, lang_bytes)
    cards = {"header.svg": header(S, cfg, fonts), "clock.svg": clock(S, fonts),
             "shape.svg": shape(S, fonts)}
    if not args.no_discord:
        cards["discord.svg"] = discord(presence, fonts, tz)
    for name, text in cards.items():
        (out / name).write_text(text)
    print(f"{S['n']} commits, {S['active']} active days, {len(lang_bytes)} languages", file=sys.stderr)


if __name__ == "__main__":
    main()
