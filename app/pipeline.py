"""Search pipeline for one task.  Rules enforced here:

* 統編 is the permanent key; CRM column A + imported history + every earlier delivery are
  excluded, and concurrent tasks reserve 統編 atomically so two members never get the same one.
* A company is only delivered after official registration verification (GCIS) succeeded and
  the registration is active.  Unverifiable -> not delivered (reported, never faked).
* Email / phone come only from traceable public sources (directory rows with source URL or the
  company's official site).  Internal placeholders are rejected.  Missing -> marked missing.
* Results ordered Email+電話 > Email > 電話; no fabricated padding to reach the target.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from urllib.parse import urlsplit

from . import db
from .normalize import keywords, normalize_email, normalize_phone, city_of
from .sources import directory, fia_registry, postal, website
from .sources.gcis import GcisClient
from .sources.http import PoliteClient, SourceUnavailable
from .sources.search import SearchDisabled, SearchQuotaReached, WebsiteFinder

FREEMAIL = {"gmail.com", "yahoo.com.tw", "yahoo.com", "hotmail.com", "outlook.com",
            "msn.com", "seed.net.tw", "ms1.hinet.net", "hinet.net"}


def _is_freemail(domain: str) -> bool:
    return domain in FREEMAIL or domain.endswith(".hinet.net") or domain.endswith(".seed.net.tw") \
        or domain.endswith("url.com.tw")


@dataclass
class Context:
    http: PoliteClient
    gcis: GcisClient
    finder: WebsiteFinder
    max_candidates: int = 600
    max_consecutive_source_errors: int = 8


@dataclass
class Record:
    ubn: str
    name: str = ""
    city: str = ""
    address: str = ""
    zip: str = ""
    zip_precision: str = "無"
    phone: str = ""
    email: str = ""
    contact_person: str = ""
    responsible_person: str = ""
    industry: str = ""
    status: str = ""
    website: str = ""
    registered_address: str = ""
    capital: str = ""
    setup_date: str = ""
    sources: dict = field(default_factory=dict)
    checked_date: str = ""
    completeness: int = 0
    tier: str = ""
    missing: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def tier_of(r: Record) -> str:
    if r.email and r.phone:
        return "A"
    if r.email:
        return "B"
    if r.phone:
        return "C"
    return "D"


def completeness(r: Record) -> int:
    pts = sum([bool(r.name), bool(r.ubn), bool(r.email), bool(r.phone), bool(r.address)])
    pts += 1 if r.zip_precision == "6碼" else 0.5 if r.zip_precision == "3碼" else 0
    return round(pts / 6 * 100)


# ---------------------------------------------------------------- dedup / reservation

def excluded_reason(conn: sqlite3.Connection, ubn: str, task_id: int) -> str | None:
    if conn.execute("SELECT 1 FROM crm_ubns WHERE ubn=?", (ubn,)).fetchone():
        return "crm"
    if conn.execute("SELECT 1 FROM history_ubns WHERE ubn=?", (ubn,)).fetchone():
        return "history"
    if conn.execute("SELECT 1 FROM delivered WHERE ubn=?", (ubn,)).fetchone():
        return "delivered"
    row = conn.execute("SELECT task_id FROM reservations WHERE ubn=?", (ubn,)).fetchone()
    if row and row["task_id"] != task_id:
        return "reserved"
    return None


def reserve(ubn: str, task_id: int) -> bool:
    with db.tx() as c:
        if excluded_reason(c, ubn, task_id):
            return False
        c.execute("INSERT OR IGNORE INTO reservations(ubn, task_id) VALUES(?,?)", (ubn, task_id))
        row = c.execute("SELECT task_id FROM reservations WHERE ubn=?", (ubn,)).fetchone()
        return row["task_id"] == task_id


def release(ubn: str, task_id: int) -> None:
    with db.tx() as c:
        c.execute("DELETE FROM reservations WHERE ubn=? AND task_id=?", (ubn, task_id))


def dedup_scope() -> dict:
    conn = db.connect()
    crm = json.loads(db.kv_get("crm_sync") or "{}")
    return {
        "crm_ubns": conn.execute("SELECT COUNT(*) FROM crm_ubns").fetchone()[0],
        "crm_synced_at": crm.get("at"),
        "history_ubns": conn.execute("SELECT COUNT(*) FROM history_ubns").fetchone()[0],
        "platform_delivered": conn.execute("SELECT COUNT(*) FROM delivered").fetchone()[0],
    }


# ---------------------------------------------------------------- enrichment

def enrich(cand: dict, ctx: Context, cities: list[str]) -> tuple[Record | None, str]:
    """Return (record, reason). record None => rejected with reason."""
    today = date.today().isoformat()
    r = Record(ubn=cand["ubn"], name=cand["name"], address=cand.get("address") or "",
               city=cand.get("city") or "", industry=(cand.get("industry_names") or "").replace("|", "、"),
               checked_date=today)
    r.sources["候選來源"] = fia_registry.SOURCE_NAME + (f"（快照 {cand.get('snapshot')}）" if cand.get("snapshot") else "")
    r.sources["營業地址"] = fia_registry.SOURCE_NAME

    official = ctx.gcis.lookup(r.ubn)  # may raise SourceUnavailable -> handled by caller
    if official is None:
        return None, "商工登記查無（非公司/商業登記）"
    if official["status_ok"] is False:
        return None, f"登記狀態：{official['status_desc']}"
    r.name = official["official_name"] or r.name
    r.status = official["status_desc"] or "未載明"
    r.responsible_person = official["responsible_person"]
    r.registered_address = official["registered_address"]
    r.capital = str(official.get("capital") or cand.get("capital") or "")
    r.setup_date = official.get("setup_date") or ""
    r.sources["正式名稱/統編/登記狀態"] = official["source_url"]
    if official["status_ok"] is None:
        r.notes.append(f"登記狀態未明確（{official['status_desc'] or '空白'}），請人工確認")
    if not r.address:
        r.address = r.registered_address
        r.sources["營業地址"] = official["source_url"]
    r.city = city_of(r.address) or r.city
    if r.city not in cities:
        return None, f"地址不在選定區域（{r.city or '未知'}）"
    if r.registered_address and r.registered_address != r.address:
        r.notes.append("登記地址與營業地址不同")

    # --- contacts: directories first (traceable rows), then official website
    site = ""
    for d in directory.contacts_for(r.ubn, r.name):
        if d.get("email") and not r.email:
            r.email = d["email"]
            r.sources["Email"] = d["source_url"]
        if d.get("phone") and not r.phone:
            r.phone = d["phone"]
            r.sources["電話"] = d["source_url"]
        if d.get("website") and not site:
            site = d["website"]
            r.sources["官網"] = d["source_url"]
    if not site and not (r.email and r.phone):
        try:
            site = ctx.finder.find(r.name, r.city) or ""
            if site:
                r.sources["官網"] = "搜尋API→" + site
        except SearchQuotaReached as e:
            r.notes.append(str(e))
        except SearchDisabled:
            pass
        except SourceUnavailable as e:
            r.notes.append(f"官網搜尋失敗：{e}")
    if site:
        r.website = site
        if not (r.email and r.phone):
            try:
                found = website.fetch_contacts(ctx.http, site)
                host = urlsplit(site if site.startswith("http") else "http://" + site).netloc
                for e, page in found["emails"]:
                    dom = e.split("@", 1)[1]
                    if website._registrable(dom) == website._registrable(host) or _is_freemail(dom):
                        if not r.email and normalize_email(e):
                            r.email = e
                            r.sources["Email"] = page
                    else:
                        r.notes.append(f"官網另見非同網域Email {e}（未採用，需人工確認）")
                for p, page in found["phones"]:
                    if not r.phone and normalize_phone(p):
                        r.phone = p
                        r.sources["電話"] = page
            except SourceUnavailable as e:
                r.notes.append(f"官網讀取失敗：{e}")

    # --- postal code from address
    z, prec = postal.lookup(r.address)
    r.zip, r.zip_precision = z or "", prec
    if z:
        r.sources["郵遞區號"] = postal.SOURCE_NAME + ("" if prec == "6碼" else "（僅三碼）")

    for f_, label in (("email", "Email"), ("phone", "電話"), ("zip", "郵遞區號")):
        if not getattr(r, f_):
            r.missing.append(label)
    if r.zip_precision == "3碼":
        r.missing.append("郵遞區號後三碼")
    r.tier = tier_of(r)
    r.completeness = completeness(r)
    if r.tier == "D":
        return r, "無可查證公開Email/電話"
    return r, ""


# ---------------------------------------------------------------- task runner

def _task(task_id: int) -> sqlite3.Row:
    return db.connect().execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()


def _update(task_id: int, **kw) -> None:
    cols = ", ".join(f"{k}=?" for k in kw)
    with db.tx() as c:
        c.execute(f"UPDATE tasks SET {cols} WHERE id=?", (*kw.values(), task_id))


def _counts(task_id: int) -> dict:
    conn = db.connect()
    rows = conn.execute("SELECT state, record FROM task_items WHERE task_id=?", (task_id,)).fetchall()
    tiers = {"A": 0, "B": 0, "C": 0}
    for r in rows:
        if r["state"] == "accepted":
            tiers[json.loads(r["record"])["tier"]] += 1
    return tiers


def run_task(task_id: int, ctx: Context) -> str:
    t = _task(task_id)
    cities = json.loads(t["cities"])
    terms = keywords(t["industry"])
    target = int(t["target"])
    _update(task_id, status="running", started_at=t["started_at"] or datetime.now().isoformat(timespec="seconds"),
            dedup_scope=json.dumps(dedup_scope(), ensure_ascii=False), message="搜尋中")
    conn = db.connect()
    done = {r["ubn"] for r in conn.execute("SELECT ubn FROM task_items WHERE task_id=?", (task_id,))}
    seq = len(done)
    stats = json.loads(t["stats"] or "{}") or {"excluded": {}, "rejected": {}, "source_errors": 0}
    stats.setdefault("excluded", {})
    stats.setdefault("rejected", {})
    cands = fia_registry.find_candidates(cities, terms, limit=max(ctx.max_candidates * 20, 5000))
    stats["candidate_pool"] = len(cands)
    if not cands:
        _update(task_id, status="completed", finished_at=datetime.now().isoformat(timespec="seconds"),
                message="候選池為空：本地登記快照中無符合區域與產業關鍵字的企業（或尚未匯入快照）",
                stats=json.dumps(stats, ensure_ascii=False))
        return "completed"
    consecutive_err = 0
    final_status, message = "completed", ""
    for cand in cands:
        if _task(task_id)["cancel_requested"]:
            final_status, message = "cancelled", "使用者中止"
            break
        tiers = _counts(task_id)
        if tiers["A"] >= target:
            break
        if seq >= ctx.max_candidates:
            message = f"已達單次查核上限 {ctx.max_candidates} 家"
            break
        ubn = cand["ubn"]
        if ubn in done:
            continue
        reason = excluded_reason(conn, ubn, task_id)
        if reason:
            stats["excluded"][reason] = stats["excluded"].get(reason, 0) + 1
            continue
        if not reserve(ubn, task_id):
            stats["excluded"]["reserved"] = stats["excluded"].get("reserved", 0) + 1
            continue
        try:
            rec, why = enrich(cand, ctx, cities)
            consecutive_err = 0
        except SourceUnavailable as e:
            release(ubn, task_id)
            consecutive_err += 1
            stats["source_errors"] = stats.get("source_errors", 0) + 1
            if consecutive_err >= ctx.max_consecutive_source_errors:
                final_status = "partial"
                message = f"官方查核來源連續失敗，任務暫停，可稍後續跑：{e}"
                break
            continue
        seq += 1
        done.add(ubn)
        state = "accepted" if rec is not None and not why else "rejected"
        if state == "rejected":
            stats["rejected"][why] = stats["rejected"].get(why, 0) + 1
            release(ubn, task_id)
        with db.tx() as c:
            c.execute("INSERT OR REPLACE INTO task_items(task_id,ubn,state,reason,record,completeness,seq) "
                      "VALUES(?,?,?,?,?,?,?)",
                      (task_id, ubn, state, why, json.dumps(rec.to_dict(), ensure_ascii=False) if rec else None,
                       rec.completeness if rec else None, seq))
        tiers = _counts(task_id)
        _update(task_id, progress_examined=seq,
                progress_done=min(target, sum(tiers.values())),
                stats=json.dumps(stats, ensure_ascii=False))
    return finalize(task_id, final_status, message, stats)


def selected_records(task_id: int, target: int) -> list[dict]:
    rows = db.connect().execute(
        "SELECT record FROM task_items WHERE task_id=? AND state='accepted' ORDER BY seq", (task_id,)).fetchall()
    recs = [json.loads(r["record"]) for r in rows]
    order = {"A": 0, "B": 1, "C": 2}
    recs.sort(key=lambda r: (order[r["tier"]], -r["completeness"]))
    return recs[:target]


def finalize(task_id: int, status: str, message: str, stats: dict) -> str:
    t = _task(task_id)
    target = int(t["target"])
    sel = selected_records(task_id, target)
    sel_ubns = {r["ubn"] for r in sel}
    tiers = {"A": 0, "B": 0, "C": 0}
    for r in sel:
        tiers[r["tier"]] += 1
    stats["delivered"] = len(sel)
    stats["tiers"] = tiers
    if status == "completed" and len(sel) < target:
        status = "completed"
        message = (message + "；" if message else "") + \
            f"可查證企業 {len(sel)} 家，未達目標 {target} 家（不以虛構資料補足）"
    elif status == "completed":
        message = message or f"完成 {len(sel)} 家"
    with db.tx() as c:
        if status in ("completed",):
            c.executemany("INSERT OR IGNORE INTO delivered(ubn, task_id, user_id) VALUES(?,?,?)",
                          [(u, task_id, t["user_id"]) for u in sel_ubns])
            c.execute("DELETE FROM reservations WHERE task_id=?", (task_id,))
        elif status == "cancelled":
            c.execute("DELETE FROM reservations WHERE task_id=?", (task_id,))
        # partial: keep reservations so a resume continues with the same candidates
        c.execute("UPDATE tasks SET status=?, message=?, stats=?, progress_done=?, finished_at=? WHERE id=?",
                  (status, message, json.dumps(stats, ensure_ascii=False), len(sel),
                   datetime.now().isoformat(timespec="seconds"), task_id))
    return status
