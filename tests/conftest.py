"""Synthetic fixtures only (no real companies). HTTP is mocked with httpx.MockTransport."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import httpx
import pytest

from app import db, pipeline
from app.config import Settings, set_settings
from app.normalize import valid_ubn
from app.sources import fia_registry, postal
from app.sources.gcis import GcisClient
from app.sources.http import PoliteClient
from app.sources.search import WebsiteFinder


def make_ubns(n: int, start: int = 10000000) -> list[str]:
    out, x = [], start
    while len(out) < n:
        s = f"{x:08d}"
        if valid_ubn(s):
            out.append(s)
        x += 1
    return out


class FakeWeb:
    """Mock of GCIS API + company websites. Tracks call counts."""

    def __init__(self):
        self.companies: dict[str, dict] = {}
        self.sites: dict[str, str] = {}
        self.fail_gcis = False
        self.search_index: dict[str, str] = {}
        self.calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        url = str(request.url)
        host = request.url.host
        if host == "data.gcis.nat.gov.tw":
            if self.fail_gcis:
                return httpx.Response(503, text="down")
            flt = request.url.params.get("$filter", "")
            ubn = flt.rsplit(" ", 1)[-1]
            if "426D5542" in url:
                assert flt.startswith("President_No")
            if "5F64D864" in url and ubn in self.companies:
                return httpx.Response(200, json=[self.companies[ubn]])
            return httpx.Response(200, text="")
        if host == "api.search.brave.com":
            assert request.headers.get("X-Subscription-Token") == "test-token"
            q = request.url.params.get("q", "")
            res = [{"url": "https://www.twincn.com/item.aspx?x=1", "title": q, "description": "名錄"}]
            for name, site in self.search_index.items():
                if name in q:
                    res.append({"url": site, "title": name + " 官方網站", "description": ""})
            return httpx.Response(200, json={"web": {"results": res}})
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        key = f"{host}{request.url.path}"
        if key in self.sites:
            return httpx.Response(200, text=self.sites[key], headers={"content-type": "text/html"})
        return httpx.Response(404, text="nf")


@pytest.fixture(autouse=True)
def _reset_login_lockout():
    from app import auth
    auth._failed.clear()
    yield
    auth._failed.clear()


@pytest.fixture
def env(tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path, secret_key="t" * 40, admin_username="admin",
                 admin_password="adminpass123", max_concurrent_tasks=2)
    set_settings(s)
    db.init_db(s.db_path)
    monkeypatch.setattr("app.sources.http.time.sleep", lambda *_: None)
    web = FakeWeb()
    return {"settings": s, "web": web, "tmp": tmp_path}


def ctx_for(web: FakeWeb, max_candidates: int = 600) -> pipeline.Context:
    http = PoliteClient("test-agent", min_interval=0, transport=httpx.MockTransport(web.handler), cache_ttl=0)
    return pipeline.Context(http=http, gcis=GcisClient(http), finder=WebsiteFinder(http, "none"),
                            max_candidates=max_candidates, max_consecutive_source_errors=3)


def write_registry(path: Path, rows: list[dict]) -> Path:
    header = ["營業地址", "統一編號", "總機構統一編號", "營業人名稱", "資本額", "設立日期", "組織別名稱",
              "使用統一發票", "行業代號", "名稱", "行業代號1", "名稱1"]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["全國營業(稅籍)登記資料集 測試用合成資料"])
        w.writerow(header)
        for r in rows:
            w.writerow([r["addr"], r["ubn"], "", r["name"], r.get("cap", "1000000"), "1050101",
                        r.get("org", "股份有限公司"), "Y", "472111", r.get("ind", "食品什貨批發"), "", ""])
    return path


def write_postal(path: Path) -> Path:
    rows = [
        ["郵遞區號", "縣市名稱", "鄉鎮市區", "原始路名", "投遞範圍"],
        ["100001", "臺北市", "中正區", "測試路一段", "單   1號至  99號"],
        ["100002", "臺北市", "中正區", "測試路一段", "雙   2號至  98號"],
        ["220001", "新北市", "板橋區", "示範街", "全"],
        ["200001", "基隆市", "仁愛區", "樣本路", "連 100號以上"],
    ]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows)
    return path


def gcis_row(ubn, name, addr, status="核准設立"):
    return {"Business_Accounting_NO": ubn, "Company_Name": name, "Company_Status_Desc": status,
            "Company_Location": addr, "Responsible_Name": "測試負責人", "Capital_Stock_Amount": 1000000,
            "Company_Setup_Date": "1050101"}


@pytest.fixture
def world(env):
    """60 synthetic food companies across 北北基, with mocked registry/websites."""
    web = env["web"]
    ubns = make_ubns(60)
    rows = []
    addrs = ["臺北市中正區測試路一段{n}號", "新北市板橋區示範街{n}號", "基隆市仁愛區樣本路{n}號"]
    for i, u in enumerate(ubns):
        addr = addrs[i % 3].format(n=i + 100)
        name = f"合成測試食品{i:02d}股份有限公司"
        rows.append({"ubn": u, "addr": addr, "name": name})
        status = "解散" if i % 10 == 9 else "核准設立"
        web.companies[u] = gcis_row(u, name, addr, status)
    reg = write_registry(env["tmp"] / "reg.csv", rows)
    fia_registry.import_file(reg, snapshot="2026-12-01")
    postal.import_csv(write_postal(env["tmp"] / "zip.csv"))
    # directory rows give websites for some companies (source URL mandatory)
    dir_rows = [["統一編號", "公司名稱", "網址", "電話", "來源網址"]]
    for i, u in enumerate(ubns):
        if i % 4 == 3:
            continue  # no public contact at all
        host = f"food{i:02d}.example.tw"
        dir_rows.append([u, rows[i]["name"], f"https://{host}/", "", "https://guild.example.tw/members"])
        web.sites[f"{host}/"] = (f'<html><body><a href="/contact">聯絡我們</a>'
                                 f'<p>電話：02-2{i:03d}-{1000+i}</p></body></html>')
        if i % 2 == 0:
            web.sites[f"{host}/contact"] = f'<a href="mailto:sales@{host}">sales@{host}</a>'
    p = env["tmp"] / "dir.csv"
    with open(p, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(dir_rows)
    from app.sources import directory
    directory.import_directory(p, "合成公會名錄")
    env["ubns"] = ubns
    env["rows"] = rows
    return env


def new_task(user_id: int, cities, industry="食品", target=10) -> int:
    with db.tx() as c:
        return c.execute("INSERT INTO tasks(user_id,cities,industry,target,status,stats) VALUES(?,?,?,?,?,?)",
                         (user_id, json.dumps(cities, ensure_ascii=False), industry, target, "queued", "{}")).lastrowid


def make_user(name="u1", role="member") -> int:
    from app import auth
    return auth.create_user(name, "password123", role)
