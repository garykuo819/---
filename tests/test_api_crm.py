import json

import pytest
from fastapi.testclient import TestClient

from app import crm_bridge, db
from app.main import create_app
from tests.conftest import ctx_for


@pytest.fixture
def client(world):
    app = create_app(world["settings"], ctx_factory=lambda: ctx_for(world["web"]), start_worker=False)
    return app, TestClient(app)


def login(c, u, p):
    r = c.post("/api/login", data={"username": u, "password": p})
    assert r.status_code == 200, r.text


def test_member_isolation_and_admin_only(client, world):
    app, c = client
    login(c, "admin", "adminpass123")
    assert c.post("/api/admin/users", json={"username": "m1", "password": "member-pass1"}).status_code == 200
    assert c.post("/api/admin/users", json={"username": "m2", "password": "member-pass2"}).status_code == 200
    crm_bridge.replace_crm_ubns(world["ubns"][:2], "test")

    m1, m2 = TestClient(app), TestClient(app)
    login(m1, "m1", "member-pass1")
    login(m2, "m2", "member-pass2")
    tid = m1.post("/api/tasks", json={"cities": ["台北市", "新北市"], "industry": "食品", "target": 5}).json()["id"]
    assert m1.post("/api/tasks", json={"cities": ["臺北市"], "industry": "食品", "target": 101}).status_code == 400
    assert m1.post("/api/tasks", json={"cities": ["火星市"], "industry": "食品"}).status_code == 400
    assert m2.get(f"/api/tasks/{tid}").status_code == 404           # cannot see other member's task
    assert m2.get(f"/api/tasks/{tid}/excel").status_code == 404
    assert m2.get("/api/admin/status").status_code == 403           # no CRM status for members
    assert m2.post("/api/admin/import/crm-column-a", files={"file": ("a.csv", b"x")}).status_code == 403
    assert [t["id"] for t in m2.get("/api/tasks?all=true").json()] == []

    assert app.state.worker.wait_idle(60)
    d = m1.get(f"/api/tasks/{tid}").json()
    assert d["status"] == "completed" and len(d["results"]) == 5
    body = json.dumps(d, ensure_ascii=False)
    for col in ("他人歸屬", "近三個月有無報價", "有無租約"):
        assert col not in body                                       # CRM H..T never exposed
    assert d["excluded"].get("crm", 0) >= 0
    x = m1.get(f"/api/tasks/{tid}/excel")
    assert x.status_code == 200 and x.content[:2] == b"PK"
    assert len(c.get("/api/tasks?all=true").json()) == 1             # admin sees team tasks


def test_unauthenticated_and_lockout(client):
    _, c = client
    assert c.get("/api/tasks").status_code == 401
    for _ in range(8):
        c.post("/api/login", data={"username": "admin", "password": "wrong"})
    assert c.post("/api/login", data={"username": "admin", "password": "adminpass123"}).status_code == 401


def test_crm_write_blocked_by_default(world):
    recs = [{"ubn": world["ubns"][10], "name": "合成", "city": "臺北市", "address": "a", "phone": "0200000000",
             "email": "a@b.tw"}]
    with pytest.raises(crm_bridge.CrmWriteBlocked):
        crm_bridge.append_to_crm(recs, "admin", append_values=lambda *a: None)
    # even when enabled, needs approval + admin role, and only A..G are sent
    world["settings"].crm_write_enabled = True
    with pytest.raises(crm_bridge.CrmWriteBlocked):
        crm_bridge.append_to_crm(recs, "admin", append_values=lambda *a: None)
    db.kv_set("crm_write_approval", "Gary approved (test)")
    with pytest.raises(crm_bridge.CrmWriteBlocked):
        crm_bridge.append_to_crm(recs, "member", append_values=lambda *a: None)
    sent = []
    res = crm_bridge.append_to_crm(recs + [dict(recs[0])], "admin", existing_ubns=set(),
                                   append_values=lambda sid, rng, rows: sent.append((rng, rows)))
    assert sent[0][0].endswith("!A:G") and all(len(r) == 7 for r in sent[0][1])
    assert res["appended"] == 1                                  # in-batch duplicate dropped
    world["settings"].crm_write_enabled = False


def test_crm_sync_only_column_a(world):
    res = crm_bridge.sync_from_google(read_values=lambda sid, rng: ["統一編號", "10000102", "1000003", "bad"])
    assert res == {"count": 2, "invalid": 1, "at": res["at"]}
    assert {r[0] for r in db.connect().execute("SELECT ubn FROM crm_ubns")} == {"10000102", "01000003"}


def test_postal_upload_accepts_official_zip3_and_rejects_garbage(client):
    from pathlib import Path
    _, c = client
    login(c, "admin", "adminpass123")
    raw = (Path(__file__).parent / "fixtures" / "post_zip3_1031225_big5.txt").read_bytes()
    r = c.post("/api/admin/import/postal", files={"file": ("zip3.txt", raw)})
    assert r.status_code == 200 and r.json() == {"zip3_districts": 366}
    r = c.post("/api/admin/import/postal", files={"file": ("x.csv", "亂碼,無表頭\n".encode())})
    assert r.status_code == 400


def test_change_password(client):
    _, c = client
    login(c, "admin", "adminpass123")
    assert c.post("/api/me/password", json={"old_password": "wrong", "new_password": "newpass-123"}).status_code == 400
    assert c.post("/api/me/password", json={"old_password": "adminpass123", "new_password": "newpass-123"}).status_code == 200
    c2 = TestClient(c.app)
    login(c2, "admin", "newpass-123")
