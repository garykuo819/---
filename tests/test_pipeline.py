import json
from io import BytesIO

from openpyxl import load_workbook

from app import crm_bridge, db, exporter, pipeline
from app.worker import Worker
from tests.conftest import ctx_for, make_user, new_task

NBK = ["臺北市", "新北市", "基隆市"]


def test_end_to_end_quality_rules(world):
    uid = make_user()
    web = world["web"]
    # CRM column A already contains the first 3 synthetic companies
    crm_bridge.replace_crm_ubns(world["ubns"][:3], "test")
    tid = new_task(uid, NBK, "食品", target=20)
    status = pipeline.run_task(tid, ctx_for(web))
    assert status == "completed"
    t = db.connect().execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    recs = pipeline.selected_records(tid, 20)
    ubns = [r["ubn"] for r in recs]
    assert len(ubns) == len(set(ubns))
    assert not set(ubns) & set(world["ubns"][:3])                    # CRM dedup
    stats = json.loads(t["stats"])
    assert stats["excluded"]["crm"] == 3
    for r in recs:
        assert r["city"] in NBK
        assert r["email"] or r["phone"]                               # tier A-C only
        assert r["sources"]["正式名稱/統編/登記狀態"].startswith("https://data.gcis.nat.gov.tw")
        if r["email"]:
            assert r["sources"]["Email"].startswith("https://")
        if r["phone"]:
            assert r["phone"].startswith("0")
        assert r["status"] == "核准設立"
    tiers = [r["tier"] for r in recs]
    assert tiers == sorted(tiers)                                     # A before B before C
    assert "登記狀態：解散" in stats["rejected"]
    # delivered ledger updated -> second task never repeats
    tid2 = new_task(uid, NBK, "食品", target=20)
    pipeline.run_task(tid2, ctx_for(web))
    recs2 = pipeline.selected_records(tid2, 20)
    assert not {r["ubn"] for r in recs2} & set(ubns)


def test_no_fabrication_when_sources_insufficient(world):
    uid = make_user()
    tid = new_task(uid, NBK, "食品", target=100)
    pipeline.run_task(tid, ctx_for(world["web"]))
    t = db.connect().execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    recs = pipeline.selected_records(tid, 100)
    # 60 synthetic: 6 dissolved + 15 without contact, 3 overlap (i=19,39,59) -> exactly 42
    assert len(recs) == 42
    assert "不以虛構資料補足" in t["message"]
    assert all(r["email"] or r["phone"] for r in recs)


def test_region_filter(world):
    uid = make_user()
    tid = new_task(uid, ["基隆市"], "食品", target=50)
    pipeline.run_task(tid, ctx_for(world["web"]))
    recs = pipeline.selected_records(tid, 50)
    assert recs and all(r["city"] == "基隆市" for r in recs)


def test_excel_keeps_leading_zeros_and_sheets(world):
    uid = make_user()
    tid = new_task(uid, NBK, "食品", target=5)
    pipeline.run_task(tid, ctx_for(world["web"]))
    wb = load_workbook(BytesIO(exporter.build_task_workbook(tid)))
    assert wb.sheetnames == ["搜尋結果", "來源", "任務摘要", "CRM A-G 預覽(未寫入)"]
    ws = wb["搜尋結果"]
    hdr = [c.value for c in ws[1]]
    phone_col = hdr.index("電話") + 1
    for row in range(2, ws.max_row + 1):
        v = ws.cell(row, phone_col).value
        assert v == "" or v is None or (isinstance(v, str) and v.startswith("0"))
        assert isinstance(ws.cell(row, 2).value, str) and len(ws.cell(row, 2).value) == 8
    assert [c.value for c in wb["CRM A-G 預覽(未寫入)"][1]] == crm_bridge.CRM_COLUMNS_A_TO_G


def test_concurrent_tasks_never_share_ubn(world):
    a, b = make_user("a"), make_user("b")
    t1 = new_task(a, NBK, "食品", target=15)
    t2 = new_task(b, NBK, "食品", target=15)
    w = Worker(lambda: ctx_for(world["web"]), max_concurrent=2)
    assert set(w.dispatch_once()) == {t1, t2}
    assert w.wait_idle(60)
    w.stop()
    r1 = {r["ubn"] for r in pipeline.selected_records(t1, 15)}
    r2 = {r["ubn"] for r in pipeline.selected_records(t2, 15)}
    assert r1 and r2 and not (r1 & r2)
    assert db.connect().execute("SELECT COUNT(*) FROM reservations").fetchone()[0] == 0
    assert db.connect().execute("SELECT COUNT(*) FROM delivered").fetchone()[0] == len(r1) + len(r2)


def test_source_outage_pauses_then_resumes(world):
    uid = make_user()
    web = world["web"]
    tid = new_task(uid, NBK, "食品", target=10)
    web.fail_gcis = True
    assert pipeline.run_task(tid, ctx_for(web)) == "partial"
    t = db.connect().execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    assert "連續失敗" in t["message"]
    assert pipeline.selected_records(tid, 10) == []                # nothing unverified delivered
    web.fail_gcis = False
    with db.tx() as c:
        c.execute("UPDATE tasks SET status='queued' WHERE id=?", (tid,))
    assert pipeline.run_task(tid, ctx_for(web)) == "completed"
    assert len(pipeline.selected_records(tid, 10)) == 10


def test_restart_recovery_requeues(world):
    uid = make_user()
    tid = new_task(uid, NBK, "食品", target=5)
    with db.tx() as c:
        c.execute("UPDATE tasks SET status='running' WHERE id=?", (tid,))
    w = Worker(lambda: ctx_for(world["web"]), max_concurrent=1)
    assert w.recover() == 1
    assert w.wait_idle(60)
    w.stop()
    assert db.connect().execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()[0] == "completed"


def test_cancel(world):
    uid = make_user()
    tid = new_task(uid, NBK, "食品", target=30)
    with db.tx() as c:
        c.execute("UPDATE tasks SET cancel_requested=1 WHERE id=?", (tid,))
    assert pipeline.run_task(tid, ctx_for(world["web"])) == "cancelled"
    assert db.connect().execute("SELECT COUNT(*) FROM reservations").fetchone()[0] == 0
    assert db.connect().execute("SELECT COUNT(*) FROM delivered").fetchone()[0] == 0


def test_placeholder_contacts_rejected(world):
    from app.normalize import configure_placeholders
    u0 = world["ubns"][0]
    host = "food00.example.tw"
    world["web"].sites[f"{host}/contact"] = '<a href="mailto:placeholder.int@test.tw">x</a>'
    configure_placeholders(["placeholder.int@test.tw"], [])
    uid = make_user()
    tid = new_task(uid, NBK, "食品", target=60)
    pipeline.run_task(tid, ctx_for(world["web"]))
    rec = next((r for r in pipeline.selected_records(tid, 60) if r["ubn"] == u0), None)
    assert rec is None or rec["email"] != "placeholder.int@test.tw"


def test_multi_city_candidates_interleaved(world):
    from app.sources import fia_registry
    c = fia_registry.find_candidates(["基隆市", "臺北市", "新北市"], ["食品"], limit=30)
    assert [r["city"] for r in c[:3]] == ["基隆市", "臺北市", "新北市"]
    assert {r["city"] for r in c[:6]} == {"基隆市", "臺北市", "新北市"}


def _brave_ctx(web, cap=900):
    import httpx
    from app.sources.gcis import GcisClient
    from app.sources.http import PoliteClient
    from app.sources.search import WebsiteFinder
    http = PoliteClient("t", min_interval=0, transport=httpx.MockTransport(web.handler), cache_ttl=0)
    return pipeline.Context(http=http, gcis=GcisClient(http),
                            finder=WebsiteFinder(http, "brave", "test-token", monthly_cap=cap))


def test_search_finds_official_site_when_directory_has_none(world):
    web = world["web"]
    i = 3                                            # i % 4 == 3 -> no directory row at all
    name = world["rows"][i]["name"]
    web.search_index[name] = "https://www.realsite03.example.tw/about"
    web.sites["www.realsite03.example.tw/"] = '<p>電話：(02)2555-0303</p><a href="mailto:info@realsite03.example.tw">x</a>'
    uid = make_user()
    tid = new_task(uid, NBK, "食品", target=60)
    pipeline.run_task(tid, _brave_ctx(web))
    rec = next(r for r in pipeline.selected_records(tid, 60) if r["ubn"] == world["ubns"][i])
    assert rec["website"] == "https://www.realsite03.example.tw/"          # directory site skipped
    assert rec["email"] == "info@realsite03.example.tw" and rec["phone"] == "0225550303"
    assert rec["sources"]["Email"].startswith("https://www.realsite03.example.tw")


def test_search_monthly_cap_stops_queries(world):
    from app.sources.search import WebsiteFinder
    web = world["web"]
    uid = make_user()
    tid = new_task(uid, NBK, "食品", target=60)
    pipeline.run_task(tid, _brave_ctx(web, cap=3))
    assert db.kv_get(WebsiteFinder.usage_key()) == "3"
    notes = [n for r in db.connect().execute("SELECT record FROM task_items WHERE task_id=?", (tid,))
             if r[0] for n in json.loads(r[0])["notes"]]
    assert any("額度已用完" in n for n in notes)
