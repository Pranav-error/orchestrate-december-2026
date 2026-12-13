"""Read-only access to the dataset/ files. Every query respects the case's as_of cutoff."""
import csv
import sqlite3
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "dataset"


def _rows(db, sql, args=()):
    con = sqlite3.connect(f"file:{DATA / db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    out = [dict(r) for r in con.execute(sql, args)]
    con.close()
    return out


@lru_cache(None)
def table(name):
    return _rows(f"{name}.sqlite", f"select * from {name}")


def requests(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


@lru_cache(None)
def brief(campaign_id):
    ad = next((a for a in table("ads") if a["campaign_id"] == campaign_id and a["ad_source"] == "campaign"), None)
    for p in (DATA / "campaign_briefs").glob("*.md"):
        t = p.read_text(encoding="utf-8")
        if campaign_id in t:
            return {"path": f"campaign_briefs/{p.name}", "text": t}
    return {"path": None, "text": "", "brand": ad and ad["brand"]}


def by(name, key):
    idx = {}
    for r in table(name):
        idx.setdefault(r[key], []).append(r)
    return idx


INDEX = {}


def idx(name, key):
    if (name, key) not in INDEX:
        INDEX[(name, key)] = by(name, key)
    return INDEX[(name, key)]


def scopes(case_id):
    return idx("case_scopes", "case_id").get(case_id, [])


def deliveries(scope_id):
    return idx("delivery_report", "scope_id").get(scope_id, [])


def outcomes(delivery_id):
    return idx("outcome_reports", "delivery_id").get(delivery_id, [])


def secondaries(delivery_id):
    return idx("secondary_reports", "delivery_id").get(delivery_id, [])


def limits(scope_id):
    return idx("ad_limits", "scope_id").get(scope_id, [])


def ad(ad_id):
    return next((a for a in table("ads") if a["ad_id"] == ad_id), None)


def tests_for(delivery_id):
    return [t for t in table("ab_tests") if t["delivery_id"] == delivery_id]


def segments(delivery_id):
    return idx("video_segment_metrics", "delivery_id").get(delivery_id, [])
