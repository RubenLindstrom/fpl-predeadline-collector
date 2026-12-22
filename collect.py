"""Pre-deadline information collector (FPL players/news/transfers, predicted XIs, BBC RSS, team odds, scorer odds).

Each source decides itself whether a snapshot is due (config.yaml: denser closer to the deadline); every source is
isolated, one failing source never stops the others. status.json holds the last success/error per source.
Layout: <root>/data/raw/predeadline/<season>/gw<NN>/<source>/<UTC %Y%m%dT%H%M%SZ>.<ext>

  python collect.py --root DIR                 # one pass
  python collect.py --root DIR --loop --push   # GitHub Actions: loop through the window, git-push after each pass
  python collect.py --root DIR --force         # snapshot every source now (test)
Exit code 3 from --loop = stopped at max_minutes while still inside the window (the workflow starts a new run).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests
import yaml

from ffs_parse import UA, parse

HERE = Path(__file__).resolve().parent
C = yaml.safe_load((HERE / "config.yaml").read_text())
S = requests.Session()
S.headers["User-Agent"] = C["user_agent"]
FMT = "%Y%m%dT%H%M%SZ"


def get(url, **kw):
    r = S.get(url, timeout=C["timeout_s"], **kw)
    r.raise_for_status()
    return r


class Pass:
    """One collection pass at time `now`."""

    def __init__(self, root: Path, force: bool):
        self.root, self.force = root, force
        self.now = datetime.now(timezone.utc)
        self.stamp = self.now.strftime(FMT)

    # ---- helpers
    def write(self, d: Path, name: str, data: bytes):
        d.mkdir(parents=True, exist_ok=True)
        with gzip.open(d / name, "wb") as z:
            z.write(data)

    @staticmethod
    def last_ts(d: Path):
        fs = sorted(d.glob("*.gz")) if d.exists() else []
        return datetime.strptime(fs[-1].name.split(".")[0], FMT).replace(tzinfo=timezone.utc) if fs else None

    @staticmethod
    def interval(h: float) -> float:
        for lim, mins in sorted(C["interval_min"]):
            if 0 <= h <= lim:
                return mins
        return 10 ** 6

    def due(self, d: Path, h: float, min_interval: float = 0) -> bool:
        if self.force:
            return True
        lt = self.last_ts(d)
        if h < 0:  # after the deadline: one snapshot if none was taken after it yet
            return lt is None or lt < self.now - pd.Timedelta(hours=-h).to_pytimedelta()
        return lt is None or (self.now - lt).total_seconds() / 60 >= max(self.interval(h), min_interval) - 1

    @staticmethod
    def changed(d: Path, data: bytes) -> bool:
        fs = sorted(d.glob("*.gz")) if d.exists() else []
        if not fs:
            return True
        with gzip.open(fs[-1], "rb") as z:
            return hashlib.sha1(z.read()).digest() != hashlib.sha1(data).digest()

    # ---- sources
    def fpl(self, boot, base, h, st):
        d = base / "fpl"
        if not self.due(d, h):
            return "not due"
        el = pd.DataFrame(boot["elements"])
        cols = [c for c in C["sources"]["fpl"]["fields"] if c in el]
        self.write(d, f"{self.stamp}.csv.gz", el[cols].to_csv(index=False).encode())
        rd = base / "raw" / "fpl"                      # full payload once below each key horizon
        done = set(st.setdefault("raw_done", {}).get(base.name, []))
        todo = [x for x in C["raw_full_at_h"] if h <= x and x not in done]
        if todo and h >= 0:
            self.write(rd, f"{self.stamp}.json.gz", json.dumps(boot).encode())
            st["raw_done"][base.name] = sorted(done | set(todo))
        fx = get(C["sources"]["fpl"]["fixtures_url"].format(gw=int(base.name[2:]))).json()
        data = json.dumps(fx, sort_keys=True).encode()
        if self.changed(base / "fpl_fixtures", data):
            self.write(base / "fpl_fixtures", f"{self.stamp}.json.gz", data)
        return f"{len(el)} players"

    def ffs(self, boot, base, h, st):
        d = base / "ffs"
        if h < 0 or not self.due(d, h, C["sources"]["ffs"]["min_interval_min"]):
            return "not due"
        r = requests.get(C["sources"]["ffs"]["url"], headers=UA, timeout=C["timeout_s"])
        r.raise_for_status()
        df = parse(r.text)
        n = int((df["kind"] == "xi").sum()) if len(df) else 0
        if n < 200:  # the page changed format: keep the raw page so it can be re-parsed later
            self.write(base / "raw" / "ffs", f"{self.stamp}.html.gz", r.text.encode())
            raise RuntimeError(f"parse failed ({len(df)} rows, {n} in XIs) - raw page stored")
        data = df.to_csv(index=False).encode()
        if self.changed(d, data):
            self.write(d, f"{self.stamp}.csv.gz", data)
            self.write(base / "raw" / "ffs", f"{self.stamp}.html.gz", r.text.encode())
            return f"new snapshot, {n} in XIs"
        return "unchanged"

    def bbc(self, boot, base, h, st):
        d = base / "bbc"
        if h < 0 or not self.due(d, h, C["sources"]["bbc"]["min_interval_min"]):
            return "not due"
        data = get(C["sources"]["bbc"]["url"]).content
        if self.changed(d, data):
            self.write(d, f"{self.stamp}.xml.gz", data)
            return "new"
        return "unchanged"

    def odds(self, boot, base, h, st):
        oc = C["sources"]["odds"]
        done = set(st.setdefault("odds_done", {}).get(base.name, []))
        todo = [x for x in oc["at_h"] if h <= x and x not in done]
        if h < 0 or (not todo and not self.force):
            return "not due"
        key = os.environ.get("THE_ODDS_API_KEY")
        if not key:
            return "no API key"
        rem = st.get("odds_remaining")
        if rem is not None and int(rem) < oc["min_remaining"] and not self.force:
            return f"skipped: {rem} credits left"
        r = get(oc["url"], params={"apiKey": key, "regions": oc["regions"], "markets": oc["markets"],
                                   "oddsFormat": "decimal"})
        self.write(base / "odds", f"{self.stamp}.json.gz", r.content)
        st["odds_remaining"] = r.headers.get("x-requests-remaining")
        st["odds_done"][base.name] = sorted(done | set(todo))
        return f"{len(r.json())} events, {st['odds_remaining']} credits left"

    def props(self, boot, base, h, st):
        """Anytime-scorer odds, one request per match. Matches without quotes are free and retried on the next pass."""
        pc = C["sources"]["props"]
        slot = min((x for x in pc["at_h"] if pc["cutoff_min"] / 60 < h <= x), default=None)
        if slot is None and not self.force:
            return "not due"
        key = os.environ.get("THE_ODDS_API_KEY")
        if not key:
            return "no API key"
        done = st.setdefault("props_done", {}).setdefault(base.name, {}).setdefault(str(slot), [])
        if "all" in done:
            return "not due"
        end = min((pd.Timestamp(e["deadline_time"]) for e in boot["events"] if e["id"] == int(base.name[2:]) + 1), default=None)
        dl = self.now + pd.Timedelta(hours=h)
        r = get(pc["url"] + "/events", params={"apiKey": key})                              # free
        left = int(r.headers["x-requests-remaining"])
        ev = [e for e in r.json() if dl < pd.Timestamp(e["commence_time"]) and (end is None or pd.Timestamp(e["commence_time"]) < end)]
        todo = [e for e in ev if e["id"] not in done]
        if slot is None:                                                                    # --force: test with a single match
            todo = todo[:1]
        got, cost = [], len(pc["regions"].split(","))
        for e in todo:
            if left - cost < pc["min_remaining"]:
                break
            try:
                q = get(f"{pc['url']}/events/{e['id']}/odds", params={"apiKey": key, "regions": pc["regions"], "markets": pc["market"],
                                                                     "oddsFormat": "decimal"})
            except requests.RequestException:
                continue
            left = int(q.headers.get("x-requests-remaining", left))
            if q.json().get("bookmakers"):
                got.append(dict(q.json(), fetched_at=datetime.now(timezone.utc).isoformat()))
                done.append(e["id"])
        if got:
            self.write(base / "props", f"{self.stamp}.json.gz", json.dumps({"slot_h": slot, "events": got}).encode())
        if slot is not None and ev and all(e["id"] in done for e in ev):
            done.append("all")
        return f"{len(got)} of {len(todo)} matches, {left} credits left"

    # ---- one pass -> hours to the deadline (None: no upcoming deadline)
    def run(self):
        out = self.root / C["out_dir"]
        sf = self.root / C["status_file"]
        st = json.loads(sf.read_text()) if sf.exists() else {}
        st["last_run"] = self.now.isoformat(timespec="seconds")
        out.mkdir(parents=True, exist_ok=True)
        try:
            boot = get(C["sources"]["fpl"]["url"]).json()
        except Exception as e:  # noqa: BLE001
            st.setdefault("errors", {})["bootstrap"] = f"{self.now:%Y-%m-%dT%H:%MZ} {e}"
            sf.write_text(json.dumps(st, indent=1))
            print("bootstrap failed:", e, flush=True)
            return 0.0  # unknown: keep looping
        st.get("errors", {}).pop("bootstrap", None)
        gw = dl = h = None
        for e in boot["events"]:
            d = pd.Timestamp(e["deadline_time"]).to_pydatetime()
            hh = (d - self.now).total_seconds() / 3600
            if hh >= -C["post_deadline_min"] / 60:
                gw, dl, h = e["id"], d, hh
                break
        st["next"] = {"gw": gw, "deadline": str(dl), "hours": None if h is None else round(h, 2)}
        if gw is None or (h > C["window_h"] and not self.force):
            sf.write_text(json.dumps(st, indent=1))
            print(f"nothing to do (next deadline in {h:.1f} h)" if h is not None else "no upcoming deadline", flush=True)
            return h
        y = pd.Timestamp(boot["events"][0]["deadline_time"]).year
        base = out / f"{y}-{str(y + 1)[2:]}" / f"gw{gw:02d}"
        for name in ("fpl", "ffs", "bbc", "odds", "props"):
            if not C["sources"][name]["enabled"]:
                continue
            try:
                msg = getattr(self, name)(boot, base, h, st)
                if msg != "not due":
                    st.setdefault("ok", {})[name] = f"{self.now:%Y-%m-%dT%H:%MZ} {msg}"
                    st.get("errors", {}).pop(name, None)
            except Exception as e:  # noqa: BLE001
                hide = lambda t: re.sub(r"apiKey=[^&\s'\")]+", "apiKey=***", t)  # noqa: E731  request errors contain the URL
                msg = f"ERROR {hide(str(e))}"
                st.setdefault("errors", {})[name] = f"{self.now:%Y-%m-%dT%H:%MZ} {hide(str(e))} | {hide(traceback.format_exc(limit=1))[-200:]}"
            print(f"{self.now:%H:%M} gw{gw} h={h:.2f} {name}: {msg}", flush=True)
        sf.write_text(json.dumps(st, indent=1))
        return h


def push(root: Path):
    """Commit and push new snapshots (retry on a concurrent push)."""
    g = lambda *a: subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True)  # noqa: E731
    g("add", "-A")
    if g("diff", "--cached", "--quiet").returncode == 0:
        return
    g("commit", "-q", "-m", f"snapshots {datetime.now(timezone.utc):%Y-%m-%dT%H:%MZ}")
    for _ in range(5):
        if g("push", "-q").returncode == 0:
            return
        g("pull", "-q", "--rebase")
        time.sleep(5)
    print("push failed", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--push", action="store_true")
    a = ap.parse_args()
    root = Path(a.root).resolve()
    t0 = time.time()
    L = dict(C["loop"])
    for k in ("window_h", "tick_min", "max_minutes"):  # test overrides (workflow input test_loop)
        if os.environ.get(f"LOOP_{k.upper()}"):
            L[k] = float(os.environ[f"LOOP_{k.upper()}"])
    while True:
        h = Pass(root, a.force).run()
        if a.push:
            push(root)
        if not a.loop or h is None or h > L["window_h"] or h < -C["post_deadline_min"] / 60:
            return 0
        if (time.time() - t0) / 60 > L["max_minutes"]:
            print("max_minutes reached inside the window: hand over to a new run", flush=True)
            return 3
        a.force = False
        time.sleep(L["tick_min"] * 60)


if __name__ == "__main__":
    sys.exit(main())
