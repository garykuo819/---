"""FastAPI app: login, task create/list/cancel/resume/download, admin functions."""
from __future__ import annotations

import json
import logging
import secrets
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, crm_bridge, db, exporter, pipeline
from .config import Settings, get_settings
from .normalize import CITIES, configure_placeholders, keywords, normalize_ubn
from .sources import directory, fia_registry, postal
from .sources.gcis import GcisClient
from .sources.http import PoliteClient
from .sources.search import WebsiteFinder
from .worker import Worker

log = logging.getLogger("app")
STATIC = Path(__file__).parent / "static"
COOKIE = "gcs_session"


class PwChange(BaseModel):
    old_password: str
    new_password: str = Field(min_length=8)

class TaskIn(BaseModel):
    cities: list[str]
    industry: str = Field(min_length=1, max_length=100)
    target: int = 100

class UserIn(BaseModel):
    username: str = Field(min_length=2, max_length=40)
    password: str = Field(min_length=8)
    display_name: str = ""
    role: str = "member"


def default_ctx_factory(settings: Settings):
    def make() -> pipeline.Context:
        http = PoliteClient(settings.user_agent, min_interval=1.5,
                            host_intervals={"data.gcis.nat.gov.tw": 1.0})
        return pipeline.Context(http=http, gcis=GcisClient(http, settings.gcis_api_key),
                                finder=WebsiteFinder(http, settings.search_provider,
                                                     settings.search_api_key or settings.google_cse_key,
                                                     settings.google_cse_cx, settings.search_monthly_cap),
                                max_candidates=settings.max_candidates_per_task)
    return make


def create_app(settings: Settings | None = None, ctx_factory=None, start_worker: bool = True) -> FastAPI:
    settings = settings or get_settings()
    db.init_db(settings.db_path)
    configure_placeholders(settings.placeholder_emails.split(","), settings.placeholder_phones.split(","))
    secret = settings.secret_key or db.kv_get("generated_secret")
    if not secret:
        secret = secrets.token_urlsafe(48)
        db.kv_set("generated_secret", secret)
    sessions = auth.Sessions(secret)
    generated = auth.ensure_admin(settings.admin_username, settings.admin_password)
    if generated:
        log.warning("首次啟動已建立管理者 %s ; 臨時密碼: %s ; 請登入後按「改密碼」立即更改", settings.admin_username, generated)
    worker = Worker(ctx_factory or default_ctx_factory(settings), settings.max_concurrent_tasks)

    @asynccontextmanager
    async def lifespan(app):
        if start_worker:
            worker.start()
        yield
        if start_worker:
            worker.stop(wait=False)

    app = FastAPI(title="Gary CRM 團隊版企業開發搜尋平台", version="1.0.0", lifespan=lifespan)
    app.state.worker = worker
    app.state.settings = settings

    def current_user(request: Request) -> dict:
        u = sessions.read(request.cookies.get(COOKIE))
        if not u:
            raise HTTPException(401, "請先登入")
        return u

    def admin_user(u: dict = Depends(current_user)) -> dict:
        if u["role"] != "admin":
            raise HTTPException(403, "僅管理者可使用")
        return u

    def own_task(task_id: int, u: dict) -> dict:
        t = db.connect().execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not t or (t["user_id"] != u["id"] and u["role"] != "admin"):
            raise HTTPException(404, "找不到任務")  # never reveal other members' tasks
        return dict(t)

    # ------------------------------------------------------------------ auth
    @app.post("/api/login")
    def login(response: Response, username: str = Form(...), password: str = Form(...)):
        u = auth.authenticate(username, password)
        if not u:
            raise HTTPException(401, "帳號或密碼錯誤（多次失敗將暫時鎖定）")
        response.set_cookie(COOKIE, sessions.issue(u["id"]), httponly=True, samesite="strict",
                            max_age=auth.SESSION_MAX_AGE)
        db.audit(u["id"], "login")
        return {"ok": True}

    @app.post("/api/logout")
    def logout(response: Response):
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/me")
    def me(u: dict = Depends(current_user)):
        return u


    @app.post("/api/me/password")
    def change_pw(body: PwChange, u: dict = Depends(current_user)):
        row = db.connect().execute("SELECT pw_hash FROM users WHERE id=?", (u["id"],)).fetchone()
        if not auth.verify_password(body.old_password, row["pw_hash"]):
            raise HTTPException(400, "舊密碼錯誤")
        with db.tx() as c:
            c.execute("UPDATE users SET pw_hash=? WHERE id=?", (auth.hash_password(body.new_password), u["id"]))
        return {"ok": True}

    # ------------------------------------------------------------------ meta
    @app.get("/api/meta")
    def meta(u: dict = Depends(current_user)):
        return {"cities": CITIES, "max_task_size": settings.max_task_size,
                "registry_snapshot": db.kv_get("registry_snapshot"),
                "registry_rows": int(db.kv_get("registry_rows") or 0),
                "postal_rows": int(db.kv_get("postal_rows") or 0),
                "zip3_rows": int(db.kv_get("zip3_rows") or 0),
                "search_provider": settings.search_provider}

    # ------------------------------------------------------------------ tasks

    @app.post("/api/tasks")
    def create_task(body: TaskIn, u: dict = Depends(current_user)):
        cities = [c.replace("台", "臺") for c in body.cities]
        bad = [c for c in cities if c not in CITIES]
        if not cities or bad:
            raise HTTPException(400, f"請選擇有效縣市{('：' + '、'.join(bad)) if bad else ''}")
        if not keywords(body.industry):
            raise HTTPException(400, "請輸入產業類別")
        if not 1 <= body.target <= settings.max_task_size:
            raise HTTPException(400, f"每次任務 1–{settings.max_task_size} 家")
        conn = db.connect()
        active = conn.execute("SELECT COUNT(*) FROM tasks WHERE user_id=? AND status IN ('queued','running')",
                              (u["id"],)).fetchone()[0]
        if active >= 2:
            raise HTTPException(429, "您已有 2 個進行中任務，請等待完成或中止後再建立")
        with db.tx() as c:
            cur = c.execute("INSERT INTO tasks(user_id,cities,industry,target,status,stats) VALUES(?,?,?,?,?,?)",
                            (u["id"], json.dumps(cities, ensure_ascii=False), body.industry.strip(),
                             body.target, "queued", "{}"))
            tid = cur.lastrowid
        db.audit(u["id"], "task_create", str(tid))
        return {"id": tid}

    def task_view(t: dict) -> dict:
        stats = json.loads(t.get("stats") or "{}")
        return {k: t[k] for k in ("id", "industry", "target", "status", "progress_done", "progress_examined",
                                  "message", "created_at", "started_at", "finished_at", "user_id")} | {
            "cities": json.loads(t["cities"]), "tiers": stats.get("tiers"),
            "excluded": stats.get("excluded", {}), "rejected": stats.get("rejected", {}),
            "candidate_pool": stats.get("candidate_pool"),
            "dedup_scope": json.loads(t.get("dedup_scope") or "{}")}

    @app.get("/api/tasks")
    def list_tasks(u: dict = Depends(current_user), all: bool = False):
        conn = db.connect()
        if all and u["role"] == "admin":
            rows = conn.execute("SELECT t.*, u.display_name FROM tasks t JOIN users u ON u.id=t.user_id "
                                "ORDER BY t.id DESC LIMIT 200").fetchall()
        else:
            rows = conn.execute("SELECT t.*, ? AS display_name FROM tasks t WHERE user_id=? ORDER BY id DESC LIMIT 200",
                                (u["display_name"], u["id"])).fetchall()
        return [task_view(dict(r)) | {"owner": r["display_name"]} for r in rows]

    @app.get("/api/tasks/{task_id}")
    def get_task(task_id: int, u: dict = Depends(current_user)):
        t = own_task(task_id, u)
        view = task_view(t)
        view["results"] = pipeline.selected_records(task_id, t["target"])
        return view

    @app.post("/api/tasks/{task_id}/cancel")
    def cancel(task_id: int, u: dict = Depends(current_user)):
        t = own_task(task_id, u)
        with db.tx() as c:
            if t["status"] == "queued" or t["status"] == "partial":
                c.execute("UPDATE tasks SET status='cancelled', message='使用者中止' WHERE id=?", (task_id,))
                c.execute("DELETE FROM reservations WHERE task_id=?", (task_id,))
            elif t["status"] == "running":
                c.execute("UPDATE tasks SET cancel_requested=1 WHERE id=?", (task_id,))
        return {"ok": True}

    @app.post("/api/tasks/{task_id}/resume")
    def resume(task_id: int, u: dict = Depends(current_user)):
        t = own_task(task_id, u)
        if t["status"] not in ("partial", "failed"):
            raise HTTPException(400, "僅中斷或失敗的任務可續跑")
        with db.tx() as c:
            c.execute("UPDATE tasks SET status='queued', cancel_requested=0, message='續跑排隊中' WHERE id=?",
                      (task_id,))
        return {"ok": True}

    @app.get("/api/tasks/{task_id}/excel")
    def excel(task_id: int, u: dict = Depends(current_user)):
        t = own_task(task_id, u)
        if t["status"] not in ("completed", "partial", "cancelled"):
            raise HTTPException(400, "任務尚未結束")
        data = exporter.build_task_workbook(task_id)
        name = f"GaryCRM_task{task_id}.xlsx"
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    # ------------------------------------------------------------------ admin

    @app.get("/api/admin/users")
    def users(a: dict = Depends(admin_user)):
        return [dict(r) for r in db.connect().execute(
            "SELECT id, username, display_name, role, active, created_at FROM users ORDER BY id")]

    @app.post("/api/admin/users")
    def add_user(body: UserIn, a: dict = Depends(admin_user)):
        if body.role not in ("admin", "member"):
            raise HTTPException(400, "角色錯誤")
        try:
            uid = auth.create_user(body.username, body.password, body.role, body.display_name)
        except Exception as e:
            raise HTTPException(400, f"建立失敗：{e}")
        db.audit(a["id"], "user_create", body.username)
        return {"id": uid}

    @app.post("/api/admin/users/{uid}/active")
    def set_active(uid: int, active: bool = Form(...), a: dict = Depends(admin_user)):
        if uid == a["id"]:
            raise HTTPException(400, "不可停用自己")
        with db.tx() as c:
            c.execute("UPDATE users SET active=? WHERE id=?", (1 if active else 0, uid))
        return {"ok": True}

    @app.get("/api/admin/status")
    def status(a: dict = Depends(admin_user)):
        conn = db.connect()
        return {"crm": crm_bridge.crm_status(), "dedup": pipeline.dedup_scope(),
                "registry_rows": int(db.kv_get("registry_rows") or 0),
                "registry_snapshot": db.kv_get("registry_snapshot"),
                "postal_rows": int(db.kv_get("postal_rows") or 0),
                "directory_rows": conn.execute("SELECT COUNT(*) FROM directory_contacts").fetchone()[0],
                "reservations": conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0],
                "search": {"provider": settings.search_provider, "monthly_cap": settings.search_monthly_cap,
                           "used_this_month": int(db.kv_get(WebsiteFinder.usage_key()) or 0)}}

    async def _save_upload(f: UploadFile) -> Path:
        suffix = Path(f.filename or "upload").suffix or ".csv"
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix, dir=settings.data_dir)
        tmp.write(await f.read())
        tmp.close()
        return Path(tmp.name)

    @app.post("/api/admin/import/registry")
    async def import_registry(file: UploadFile = File(...), a: dict = Depends(admin_user)):
        p = await _save_upload(file)
        try:
            try:
                n = fia_registry.import_file(p)
            except (ValueError, StopIteration, UnicodeError) as e:
                raise HTTPException(400, f"無法辨識稅籍登記檔格式：{e}")
        finally:
            p.unlink(missing_ok=True)
        db.audit(a["id"], "import_registry", str(n))
        return {"rows": n}

    @app.post("/api/admin/import/postal")
    async def import_postal(file: UploadFile = File(...), a: dict = Depends(admin_user)):
        p = await _save_upload(file)
        try:
            raw = p.read_bytes()
            if "前3碼" in raw[:200].decode("big5", "replace"):
                return {"zip3_districts": postal.import_zip3_text(raw.decode("big5", "replace"))}
            try:
                return {"rows": postal.import_csv(p)}
            except (StopIteration, ValueError, UnicodeError) as e:
                raise HTTPException(400, f"無法辨識郵遞區號檔格式：{e}")
        finally:
            p.unlink(missing_ok=True)

    @app.post("/api/admin/import/directory")
    async def import_dir(file: UploadFile = File(...), source_name: str = Form(...),
                         source_url: str = Form(""), a: dict = Depends(admin_user)):
        p = await _save_upload(file)
        try:
            res = directory.import_directory(p, source_name, source_url)
        finally:
            p.unlink(missing_ok=True)
        db.audit(a["id"], "import_directory", json.dumps(res))
        return res

    @app.post("/api/admin/import/crm-column-a")
    async def import_crm(file: UploadFile = File(...), a: dict = Depends(admin_user)):
        p = await _save_upload(file)
        try:
            res = crm_bridge.import_column_a_csv(p)
        finally:
            p.unlink(missing_ok=True)
        db.audit(a["id"], "crm_sync_csv", json.dumps(res))
        return res

    @app.post("/api/admin/crm/sync")
    def crm_sync(a: dict = Depends(admin_user)):
        if not settings.google_sa_file:
            raise HTTPException(400, "未設定 GOOGLE_SERVICE_ACCOUNT_FILE，請改用上傳 A 欄 CSV")
        res = crm_bridge.sync_from_google()
        db.audit(a["id"], "crm_sync_google", json.dumps(res))
        return res

    @app.post("/api/admin/import/history")
    async def import_history(file: UploadFile = File(...), source: str = Form("歷史名單"),
                             a: dict = Depends(admin_user)):
        p = await _save_upload(file)
        try:
            from .sources.directory import _read_rows
            rows = _read_rows(p)
        finally:
            p.unlink(missing_ok=True)
        header = [str(h).strip() for h in rows[0]] if rows else []
        col = next((header.index(h) for h in ("統一編號", "統編") if h in header), 0)
        ubns = {normalize_ubn(r[col]) for r in rows[1:] if len(r) > col}
        ubns.discard(None)
        with db.tx() as c:
            c.executemany("INSERT OR IGNORE INTO history_ubns(ubn, source) VALUES(?,?)", [(x, source) for x in ubns])
        return {"imported": len(ubns)}

    # ------------------------------------------------------------------ UI
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/healthz")
    def health():
        return JSONResponse({"ok": True})

    return app

