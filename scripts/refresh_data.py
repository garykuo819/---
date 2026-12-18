"""Download and import free public datasets into the platform DB.

Usage (inside the container or locally):
  python -m scripts.refresh_data registry          # 財政部 BGMOPEN1 (~100MB zip)
  python -m scripts.refresh_data zip3              # 中華郵政 前3碼一覽表 (official, 366 districts)
  python -m scripts.refresh_data postal <csv_path> # 中華郵政 3+3 郵遞區號 CSV (download from data.gov.tw)
  python -m scripts.refresh_data crm-csv <csv>     # CRM 建檔用 A 欄匯出（唯讀）
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from app import crm_bridge, db
from app.config import get_settings
from app.sources import fia_registry, postal
from app.sources.http import PoliteClient


def main(argv: list[str]) -> int:
    s = get_settings()
    db.init_db(s.db_path)
    cmd = argv[0] if argv else ""
    if cmd == "registry":
        http = PoliteClient(s.user_agent)
        with tempfile.TemporaryDirectory(dir=s.data_dir) as d:
            dest = Path(d) / "BGMOPEN1.zip"
            size = http.stream_to_file(fia_registry.DATASET_URL, dest)
            print(f"downloaded {size:,} bytes")
            print(f"imported {fia_registry.import_file(dest):,} rows")
    elif cmd == "registry-file":
        print(f"imported {fia_registry.import_file(Path(argv[1])):,} rows")
    elif cmd == "zip3":
        http = PoliteClient(s.user_agent)
        with tempfile.TemporaryDirectory(dir=s.data_dir) as d:
            dest = Path(d) / "zip3.txt"
            http.stream_to_file(postal.ZIP3_URL, dest)
            print(f"imported {postal.import_zip3_text(dest.read_bytes().decode('big5', 'replace'))} districts")
    elif cmd == "postal":
        print(f"imported {postal.import_csv(Path(argv[1])):,} rules")
    elif cmd == "crm-csv":
        print(crm_bridge.import_column_a_csv(Path(argv[1])))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
