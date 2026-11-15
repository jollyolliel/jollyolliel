"""Render the profile card (dark_mode.svg / light_mode.svg) with live GitHub stats.

Env: GH_TOKEN (any token that can call the GraphQL API), USER_NAME.
Run: python build.py
"""
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from html import escape

USER = os.environ.get("USER_NAME", "jollyolliel")
TOKEN = os.environ["GH_TOKEN"]
W = 985
LEFT, RIGHT = 15, 390
COLS = 58  # width of the right-hand column in characters

THEMES = {
    "dark_mode": dict(bg="#161b22", text="#c9d1d9", key="#ffa657", value="#a5d6ff", cc="#616e7f"),
    "light_mode": dict(bg="#f6f8fa", text="#24292f", key="#953800", value="#0a3069", cc="#a3b1c2"),
}

def load_profile():
    """profile.json: {"sections": [{"title": str, "rows": [[key, value], ...]}]}.
    An empty key draws a blank line; values may use {uptime} {repos} {stars}
    {followers} {commits} {loc} {adds} {dels}."""
    with open("profile.json", encoding="utf-8") as f:
        return json.load(f)["sections"]


def gql(query, variables):
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {TOKEN}", "User-Agent": "profile-card"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    if "errors" in data:
        raise RuntimeError(data["errors"])
    return data["data"]


def count_loc(repos):
    """Sum my additions/deletions over every repo the token can see (private included)."""
    adds = dels = 0
    for name in repos:
        url = f"https://api.github.com/repos/{name}/stats/contributors"
        for _ in range(6):  # GitHub answers 202 while it computes the stats
            req = urllib.request.Request(url, headers={"Authorization": f"bearer {TOKEN}", "User-Agent": "profile-card"})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    if r.status == 202:
                        time.sleep(3)
                        continue
                    data = json.load(r) if r.status == 200 else []
            except urllib.error.HTTPError:
                data = []
            for c in data or []:
                if (c.get("author") or {}).get("login", "").lower() == USER.lower():
                    for w in c["weeks"]:
                        adds += w["a"]
                        dels += w["d"]
            break
    return adds, dels


def fetch_stats():
    base = gql(
        """query($l:String!){user(login:$l){createdAt followers{totalCount}
        repositories(ownerAffiliations:OWNER,first:100){totalCount nodes{nameWithOwner stargazerCount}}}}""",
        {"l": USER},
    )["user"]
    created = datetime.fromisoformat(base["createdAt"].replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    commits = 0
    for year in range(created.year, now.year + 1):
        start = max(created, datetime(year, 1, 1, tzinfo=timezone.utc))
        end = min(now, datetime(year, 12, 31, 23, 59, 59, tzinfo=timezone.utc))
        d = gql(
            """query($l:String!,$f:DateTime!,$t:DateTime!){user(login:$l){
            contributionsCollection(from:$f,to:$t){contributionCalendar{totalContributions}}}}""",
            {"l": USER, "f": start.isoformat(), "t": end.isoformat()},
        )
        commits += d["user"]["contributionsCollection"]["contributionCalendar"]["totalContributions"]
    months = (now.year - created.year) * 12 + now.month - created.month - (now.day < created.day)
    adds, dels = count_loc([n["nameWithOwner"] for n in base["repositories"]["nodes"]])
    return {
        "loc": f"{adds - dels:,}",
        "adds": f"{adds:,}",
        "dels": f"{dels:,}",
        "uptime": f"{months // 12} years, {months % 12} months on GitHub",
        "repos": str(base["repositories"]["totalCount"]),
        "stars": str(sum(n["stargazerCount"] for n in base["repositories"]["nodes"])),
        "followers": str(base["followers"]["totalCount"]),
        "commits": f"{commits:,}",
    }


def card_height(art, profile):
    last_row = 30 + sum(20 * len(s["rows"]) + 40 for s in profile) - 40
    return max(last_row, 30 + 20 * (len(art) - 1)) + 60


def render(c, stats, art, profile):
    H = card_height(art, profile)
    out = [
        "<?xml version='1.0' encoding='UTF-8'?>",
        f'<svg xmlns="http://www.w3.org/2000/svg" font-family="ConsolasFallback,Consolas,monospace" '
        f'width="{W}px" height="{H}px" font-size="16px">',
        "<style>",
        "@font-face {src: local('Consolas'), local('Consolas Bold'); font-family: 'ConsolasFallback'; "
        "font-display: swap; -webkit-size-adjust: 109%; size-adjust: 109%;}",
        f".key {{fill: {c['key']};}} .value {{fill: {c['value']};}} .cc {{fill: {c['cc']};}}",
        "text, tspan {white-space: pre;}",
        "</style>",
        f'<rect width="{W}px" height="{H}px" fill="{c["bg"]}" rx="15"/>',
        f'<text x="{LEFT}" y="30" fill="{c["text"]}">',
    ]
    for i, line in enumerate(art):
        out.append(f'<tspan x="{LEFT}" y="{30 + 20 * i}">{escape(line)}</tspan>')
    out.append("</text>")
    out.append(f'<text x="{RIGHT}" y="30" fill="{c["text"]}">')
    y = 30
    for n, sec in enumerate(profile):
        title, rows = sec["title"], sec["rows"]
        head = title if n == 0 else f"- {title}"
        out.append(f'<tspan x="{RIGHT}" y="{y}">{escape(head)}</tspan> '
                   f'{"—" * max(2, COLS - len(head) - 1)}')
        for key, val in rows:
            y += 20
            if not key:
                out.append(f'<tspan x="{RIGHT}" y="{y}" class="cc">. </tspan>')
                continue
            val = val.format(**stats)
            dots = max(3, COLS - 2 - len(key) - 1 - len(val) - 2)
            parts = key.split(".")
            kparts = ".".join(f'<tspan class="key">{escape(p)}</tspan>' for p in parts)
            out.append(f'<tspan x="{RIGHT}" y="{y}" class="cc">. </tspan>{kparts}:'
                       f'<tspan class="cc"> {"." * dots} </tspan><tspan class="value">{escape(val)}</tspan>')
        y += 40
    out.append("</text>")
    out.append("</svg>")
    return "\n".join(out) + "\n"


def main():
    stats = fetch_stats()
    profile = load_profile()
    art = open("art.txt", encoding="utf-8").read().splitlines()
    for name, colors in THEMES.items():
        with open(f"{name}.svg", "w", encoding="utf-8") as f:
            f.write(render(colors, stats, art, profile))
    print(stats)


if __name__ == "__main__":
    main()
