# Gary CRM｜團隊版企業開發搜尋平台 V1.0

團隊共用的網頁版企業開發搜尋：選縣市（22 縣市可複選）＋填產業 → 開始搜尋 → 下載含來源的 Excel。
以八碼統編為永久唯一鍵，與正式 CRM「建檔用」A 欄及歷史交付去重；只交付可追溯的公開資料，不猜測、不補假資料。

- 架構：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- 資料來源驗證：[docs/SOURCE_VALIDATION.md](docs/SOURCE_VALIDATION.md)
- 驗收報告：[docs/ACCEPTANCE_REPORT.md](docs/ACCEPTANCE_REPORT.md)

> 狀態：開發與測試完成，**尚未通過驗收、未正式部署、CRM 維持唯讀**。

## 本機開發
```bash
pip install -r requirements.txt pytest
python -m pytest -q
DATA_DIR=./data ADMIN_PASSWORD='至少8碼' uvicorn app.main:create_app --factory --port 8000
DATA_DIR=./data python -m scripts.refresh_data registry   # 下載財政部稅籍快照（約 66MB）
DATA_DIR=./data python -m scripts.refresh_data zip3       # 中華郵政前3碼
```

## Docker（NAS，需 Gary 同意後才部署）
```bash
cp .env.example .env    # 填 SECRET_KEY、ADMIN_PASSWORD；不要提交 .env
docker compose up -d --build
```
埠只綁 `127.0.0.1:8088`，對外請經 Synology 反向代理（HTTPS）或 VPN。
