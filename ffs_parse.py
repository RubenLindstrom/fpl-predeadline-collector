"""Fantasy Football Scout team-news page parser (copied from the private project, phase 28)."""
import html as H
import re

import pandas as pd

UA = {"User-Agent": "Mozilla/5.0 (fpl-xp research)"}


def _txt(s: str) -> str:
    return re.sub(r"\s+", " ", H.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def parse(page: str) -> pd.DataFrame:
    """Båda sidformaten: nytt (data-team-code, foto med FPL-kod) och äldre (team-disc-klass, bara namn)."""
    rows = []
    blocks = re.split(r'<li class="team-news-item"|<li>\s*<div class="story-wrap">', page)[1:]
    for b in blocks:
        tm = re.search(r'data-team-code="(\w+)"', b) or re.search(r'team-disc (\w+)-light', b)
        if not tm:
            continue
        team = tm.group(1)
        nm = re.search(r'<div class="next-match">(.*?)</div>', b, flags=re.S)
        nxt = _txt(nm.group(1)).replace("Next Match:", "").strip() if nm else ""
        pitch = re.search(r'<div class="(?:scout-picks|formation)[^"]*">(.*?)</div>', b, flags=re.S)
        for li in re.findall(r'<li[^>]*title="([^"]*)"[^>]*>(.*?)</li>', pitch.group(1) if pitch else "", flags=re.S):
            c = re.search(r"/(\d+)\.png", li[1])
            pn = re.search(r'<span class="player-name">(.*?)</span>', li[1], flags=re.S)
            name = H.unescape(li[0]) or (_txt(pn.group(1)) if pn else "")
            rows.append({"team": team, "next_match": nxt, "kind": "xi", "code": int(c.group(1)) if c else None,
                         "name": name, "pct": None})
        for kind in ("Out", "Doubts", "Banned"):
            sec = re.search(rf"<strong>{kind}:</strong>(.*?)(?:<strong>|</ul>\s*</li>\s*</ul>)", b, flags=re.S | re.I)
            for p in re.findall(r"<li>(.*?)</li>", sec.group(1) if sec else "", flags=re.S):
                pc = re.search(r"(\d+)%", p)
                rows.append({"team": team, "next_match": nxt, "kind": kind.lower().rstrip("s"), "code": None,
                             "name": _txt(re.sub(r'<span class="doubt-percent">.*?</span>', "", p, flags=re.S)),
                             "pct": int(pc.group(1)) if pc else None})
    return pd.DataFrame(rows, columns=["team", "next_match", "kind", "code", "name", "pct"])
