"""Excel export. Every cell is text (統編/電話/郵碼 keep leading zeros)."""
from __future__ import annotations

import json
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from . import db
from .crm_bridge import CRM_COLUMNS_A_TO_G, rows_a_to_g
from .pipeline import selected_records

RESULT_COLS = [
    ("序號", None), ("統一編號", "ubn"), ("公司名稱", "name"), ("縣市", "city"),
    ("郵遞區號", "zip"), ("郵遞區號精度", "zip_precision"), ("地址", "address"),
    ("電話", "phone"), ("Email", "email"), ("聯絡人", "contact_person"),
    ("負責人", "responsible_person"), ("產業", "industry"), ("登記狀態", "status"),
    ("官網", "website"), ("完整度%", "completeness"), ("等級", "tier"),
    ("缺項", "missing"), ("查核日期", "checked_date"), ("備註", "notes"),
]
HEAD_FILL = PatternFill("solid", fgColor="1F3864")
TIER_LABEL = {"A": "A Email+電話", "B": "B 僅Email", "C": "C 僅電話"}


def _sheet(ws, header, rows):
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = HEAD_FILL
        c.alignment = Alignment(horizontal="center")
    for r in rows:
        ws.append(["" if v is None else str(v) for v in r])
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.number_format = "@"
    for i, h in enumerate(header, 1):
        width = max([len(str(h)) * 2] + [len(str(ws.cell(r, i).value or "")) for r in range(2, min(ws.max_row, 60) + 1)])
        ws.column_dimensions[ws.cell(1, i).column_letter].width = min(max(width + 2, 8), 60)
    ws.freeze_panes = "A2"


def build_task_workbook(task_id: int) -> bytes:
    conn = db.connect()
    t = conn.execute("SELECT t.*, u.display_name FROM tasks t JOIN users u ON u.id=t.user_id WHERE t.id=?",
                     (task_id,)).fetchone()
    recs = selected_records(task_id, int(t["target"]))
    wb = Workbook()
    ws = wb.active
    ws.title = "搜尋結果"
    rows = []
    for i, r in enumerate(recs, 1):
        row = []
        for _, key in RESULT_COLS:
            if key is None:
                row.append(i)
            elif key in ("missing", "notes"):
                row.append("、".join(r.get(key) or []))
            elif key == "tier":
                row.append(TIER_LABEL.get(r[key], r[key]))
            else:
                row.append(r.get(key, ""))
        rows.append(row)
    _sheet(ws, [h for h, _ in RESULT_COLS], rows)

    src_rows = []
    for r in recs:
        for field_name, url in (r.get("sources") or {}).items():
            src_rows.append([r["ubn"], r["name"], field_name, url, r.get("checked_date", "")])
    _sheet(wb.create_sheet("來源"), ["統一編號", "公司名稱", "欄位", "來源/網址", "查核日期"], src_rows)

    stats = json.loads(t["stats"] or "{}")
    scope = json.loads(t["dedup_scope"] or "{}")
    summary = [
        ["任務編號", t["id"]], ["建立者", t["display_name"]], ["區域", "、".join(json.loads(t["cities"]))],
        ["產業關鍵字", t["industry"]], ["目標家數", t["target"]], ["交付家數", len(recs)],
        ["A Email+電話", stats.get("tiers", {}).get("A", 0)], ["B 僅Email", stats.get("tiers", {}).get("B", 0)],
        ["C 僅電話", stats.get("tiers", {}).get("C", 0)], ["查核家數", t["progress_examined"]],
        ["候選池", stats.get("candidate_pool", "")], ["狀態", t["status"]], ["說明", t["message"] or ""],
        ["去重範圍：CRM A欄統編筆數", scope.get("crm_ubns", 0)], ["CRM 同步時間", scope.get("crm_synced_at") or "未同步"],
        ["去重範圍：歷史名單筆數", scope.get("history_ubns", 0)], ["去重範圍：平台已交付筆數", scope.get("platform_delivered", 0)],
        ["已排除（CRM/歷史/已交付/他任務保留）", json.dumps(stats.get("excluded", {}), ensure_ascii=False)],
        ["未入選原因統計", json.dumps(stats.get("rejected", {}), ensure_ascii=False)],
        ["聲明", "資料僅取自可追溯之公開來源；查無者標示缺項，未以猜測或備用值補足；電話/Email未經撥打或寄送驗證。"],
    ]
    _sheet(wb.create_sheet("任務摘要"), ["項目", "內容"], summary)
    _sheet(wb.create_sheet("CRM A-G 預覽(未寫入)"), CRM_COLUMNS_A_TO_G, rows_a_to_g(recs))
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
