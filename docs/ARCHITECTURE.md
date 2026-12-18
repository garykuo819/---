# Gary CRM｜團隊版企業開發搜尋平台 V1.0 — 架構設計（步驟 1）

依永久記憶 bd3e73eb（架構規格）與 f5b378d9（既有CRM整合端點）實作。獨立分支、獨立容器，
不觸碰正式 V4.9、V5、n8n、既有格上 CRM、D:\crm_bot。

## 1. 使用者流程
1. 登入（團隊帳號；角色：管理者 / 成員）。
2. 新搜尋：勾選縣市（台灣 22 縣市，可複選；提供「北北基」「北北基桃」快選）＋自由填寫產業類別（空白/逗號分隔多個關鍵字）＋家數（預設 100，上限 100）→「開始搜尋」。
3. 搜尋紀錄：即時進度條、狀態（排隊/搜尋中/完成/中斷可續跑/失敗/中止）、檢視結果、下載 Excel、中止、續跑。
4. 管理（僅管理者）：成員管理、資料匯入（稅籍快照、郵遞區號、公開名錄、CRM A欄、歷史名單）、平台狀態。

## 2. 模組

```
app/
  main.py          FastAPI：登入、任務 API、管理 API、靜態網頁
  auth.py          PBKDF2 密碼雜湊、簽章 Session Cookie、登入失敗鎖定
  worker.py        背景任務派送：全域並行上限、每位成員同時 1 個執行中、重啟自動續跑
  pipeline.py      搜尋管線（見 §3）、去重、保留(reservation)、交付帳本
  exporter.py      Excel：搜尋結果／來源／任務摘要／CRM A-G 預覽(未寫入)；全部儲存格為文字
  crm_bridge.py    既有 CRM 整合：只讀 A 欄；A..G 寫入通道預設封鎖
  normalize.py     統編檢查碼、電話、Email、地址、縣市、內部備用值拒收
  db.py            SQLite (WAL)；結構可遷移至 PostgreSQL
  sources/
    fia_registry.py  財政部 全國營業(稅籍)登記資料集 → 候選發現（離線快照，約 172 萬筆）
    gcis.py          經濟部商工登記開放資料 API → 正式名稱、統編、登記地址、負責人、登記狀態
    website.py       官網首頁＋聯絡/關於頁 → mailto/明文 Email、標示「電話」之號碼（遵守 robots.txt）
    directory.py     公會/展覽/公開名錄匯入（每列必須有來源網址）
    search.py        選用：免費額度搜尋 API 找官網（預設關閉，不使用付費 API）
    postal.py        中華郵政 前3碼一覽表（官方檔）＋ 3+3 規則檔（取得後可六碼）
    http.py          禮貌型 HTTP：每主機限速、快取、重試、robots.txt
static/            單頁介面（繁體中文）
scripts/refresh_data.py  下載/匯入公開資料
```

## 3. 搜尋管線（每家候選）
1. **候選**：稅籍快照中「所選縣市 × 行業名稱或公司名稱含關鍵字」；股份有限公司 > 有限公司 > 其他；行業代碼命中優先於只有名稱命中；資本額大者優先；多縣市輪流交錯。
2. **永久去重**：統編在「CRM A欄鏡像 ∪ 歷史名單 ∪ 平台已交付 ∪ 其他任務保留中」即排除（只計數，不顯示內容）。
3. **原子保留**：`reservations` 表以統編為主鍵，並行任務不可能拿到同一家。
4. **官方查核**：商工登記 API（公司 → 商業）。查無、或狀態含解散/撤銷/廢止/歇業/停業 → 不交付。來源不通 → 不交付、計數；連續失敗即暫停（可續跑），絕不以未查核資料交付。
5. **聯絡資料**：公開名錄（含來源網址）→ 官網（名錄提供或選用搜尋 API 找到）→ 只採用同網域或常見 ISP/免費信箱的 Email；非同網域只記入備註待人工確認。電話只採明確標示「電話/Tel」者（避免誤抓傳真）。
6. **郵遞區號**：3+3 規則（若已匯入）→ 六碼；否則官方前3碼，標記「3碼」並列缺項。
7. **分級**：A=Email+電話、B=僅Email、C=僅電話；D（皆無）不交付，計入「未入選原因」。
8. **交付**：A→B→C、完整度排序取前 N；不足 N 時如實說明「未達目標（不以虛構資料補足）」。交付統編寫入永久帳本，全團隊之後都不會再收到。

## 4. 資料模型（SQLite）
`users, tasks, task_items(每家查核紀錄=續跑檢查點), delivered(永久帳本), reservations, crm_ubns(只有統編), history_ubns, registry, directory_contacts, postal_rules, zip3, http_cache, settings_kv, audit_log`

## 5. 既有 CRM 整合（f5b378d9 / Gary 8 點）
| 規則 | 實作 |
|---|---|
| 1 A欄統編歷史去重 | `crm_ubns` 只存 A 欄八碼統編；同步來源：A欄CSV上傳，或服務帳戶唯讀 API（`spreadsheets.readonly`，只讀 `建檔用!A:A`） |
| 2 新資料對應 A–G | `crm_bridge.rows_a_to_g`；Excel 附「CRM A-G 預覽(未寫入)」分頁 |
| 3 保留 H–T | 從不讀取 H–T 進入平台；寫入只用 `A:G` + `INSERT_ROWS` 追加，不覆寫任何既有列 |
| 4 郵碼與查核來源獨立保存 | 平台 DB 與 Excel「來源」分頁；不改正式表欄位 |
| 5 不另建正式 CRM | 平台只存統編鏡像與自己的交付紀錄 |
| 6 初期唯讀 | `CRM_WRITE_ENABLED=false`（預設） |
| 7 驗收+Gary同意才寫入 | 寫入需：環境變數開啟 **且** 核准紀錄 **且** 管理者角色；三者缺一即 `CrmWriteBlocked`；目前未接寫入通道 |
| 8 成員不得取得個人CRM資料 | 成員 API 只回傳「已排除 N 筆」；管理 API 403；測試確認回應不含 H–T 欄位名稱 |

## 6. 安全
- 金鑰只來自環境變數（`.env`，已列入 `.gitignore`）；原始碼與記憶不存任何秘密或備用聯絡值（`PLACEHOLDER_*` 由環境變數提供）。
- 未設 `ADMIN_PASSWORD` 時首次啟動產生隨機臨時密碼（只寫入容器日誌一次）。
- 容器以非 root 執行；埠只綁 `127.0.0.1`，對外經 Synology 反向代理(HTTPS) 或 VPN。
- 成員只能看到自己的任務（他人任務回 404）。

## 7. 部署（NAS，尚未執行，需 Gary 同意）
```
cp .env.example .env   # 填 SECRET_KEY、ADMIN_PASSWORD 等
docker compose up -d --build
docker compose exec gary-crm-team-search python -m scripts.refresh_data registry
docker compose exec gary-crm-team-search python -m scripts.refresh_data zip3
```
稅籍快照建議每週更新一次（財政部每日更新）。
