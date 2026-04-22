# IT Audit Agent（ITGC / SOC Workpaper Generator）

本專案提供一個可在本機執行的 IT Audit Agent：
- **後端**：FastAPI，負責檔案上傳、OCR/解析、分類、產出 ITGC / SOC Excel、保存 run history、提供下載與 debug API  
- **前端**：React（Lovable UI），提供 New Audit、History、Run Detail 等頁面  
- **AI**：優先使用 **Ollama 本機模型**（可離線），必要時可擴充雲端 fallback  
- **規則檔**：以 `templates/itgc_mapping_rules.yaml` 驅動（Control 對應、寫入 cell、輸出規則）

---

## 快速開始（重建環境）

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

---

## 系統需求（macOS）

### 1) 安裝 Tesseract（圖片 OCR 必要）

```bash
brew install tesseract tesseract-lang
```

驗證：

```bash
which tesseract
tesseract --version
```

### 2) 安裝並啟動 Ollama（本機 LLM）

```bash
brew install ollama
ollama serve
ollama pull qwen2.5:7b-instruct
```

> 你也可以在 `.env` 調整 `OLLAMA_MODEL`。

---

## 設定檔（.env）

本專案使用 `.env` 控制行為。常用（示意）：

```env
OLLAMA_MODEL=qwen2.5:7b-instruct
OLLAMA_BASE_URL=http://127.0.0.1:11434
USE_LOCAL_ONLY=true

# OCR
OCR_LANG=eng+chi_sim+chi_tra

# ITGC 寫入與截斷
ITGC_MAX_TEXT_LEN=4000
```

---

## 啟動後端（FastAPI）

必須在虛擬環境中啟動：

```bash
cd "/Users/liangzongpeng/Documents/BDO_IT_Audit/it-audit-agent"
source .venv/bin/activate
python -m uvicorn main:app --reload --port 8000
```

健康檢查：
- `GET http://127.0.0.1:8000/health`

---

## 啟動前端（UI）

```bash
cd it-audit-agent-ui
npm install
npm run dev
```

前端預設會呼叫後端：
- `http://localhost:8000`

> 如需修改 API base，見 `it-audit-agent-ui/src/lib/api.ts` 的 `API_BASE`。

---

## 使用方式（New Audit）

目前支援兩種上傳/分類方式：

### A) 依 Control 分開上傳（建議）

在 New Audit 頁面，你可以在每個 Control 的區塊上傳檔案（人工先分類）。  
同一份檔案可放到多個 Control。

送到後端時會帶：
- `control_files_json`：人工分類 mapping（control -> filenames）
- `files`：所有檔案（去重後）

後端會做：
1) **Stage 1**：檔名 + 語言推測初分（可多選 control）  
2) **Stage 2**：AI 讀內容再分（可多選 control）  
3) 合併人工分類 + Stage1 + Stage2 成 **final controls**  
4) 依 final controls 生成/寫入 Excel

### B) 全部丟在一起（不建議但仍可用）

若你把所有檔案混在一起上傳，後端仍會做兩階段分類；但命中率與精準度通常較差。

---

## 規則檔（ITGC cell mapping）

規則檔位置：
- `templates/itgc_mapping_rules.yaml`

目前已包含（同結構 `C17/C18/C21/C22/C23`）：
- MAC：`MAC1.1`~`MAC1.4`, `MAC2`
- DAC：`DAC1.1`, `DAC1.2`, `DAC2`, `DAC3`
- OSAC：`OSAC1.1`, `OSAC1.2`, `OSAC2`
- PCC：`PCC1.1`, `PCC1.2`, `PCC2.1`, `PCC2.2`, `PCC3.1`, `PCC3.2`
- DPC/DCC：`DPC1.1`, `DPC1.2`, `DCC1`
- NOC：`NOC1.1`, `NOC1.2`
- NSC：`NSC1.1`~`NSC1.5`, `NSC2`
- DBC：`DBC1.1`, `DBC1.2`

---

## Finished examples（文風範例）

把你 senior 完成版放進：
- `templates/Finished_ITGC_example_01.xlsx`
- `templates/Finished_ITGC_example_02.xlsx`
- ...

系統會讀取其中各 control tab（如 `MAC1.1`）的內容片段做「**語氣/措辭參考**」  
（只學風格，不複製事實）。

---

## 輸出、History、下載

每次執行會生成一個 `run_id`，並寫入：

- `output/history/runs/{run_id}/metadata.json`
- `output/history/runs/{run_id}/uploads/*`
- `output/history/runs/{run_id}/outputs/*.xlsx`
- 若失敗：`output/history/runs/{run_id}/traceback.txt`

API：
- `GET /history`：列出 runs
- `GET /history/{run_id}`：run 詳情 + traceback
- `GET /history/{run_id}/download/{filename}`：下載該 run 產出的檔案

---

## Debug API（強烈建議用來驗證）

### 1) 寫入追蹤（每個 cell before/after）

- `GET /debug-run/{run_id}`

回傳：
- 哪些 control 寫了哪些 cell
- 每個 cell 的 `before / after`
- 是否被截斷（`truncated`）

### 2) 分類追蹤（Stage1 vs Stage2 vs Final）

- `GET /debug-run/{run_id}/classification`

每個檔案會列出：
- `doc_language`
- `stage1_controls`（檔名初分）
- `stage2_controls`（AI 內容分）
- `final_controls`（合併結果）
- `confidence / rationale`

---

## 常見問題（Troubleshooting）

### Q1: `zsh: command not found: uvicorn`

請用 venv 執行：

```bash
source .venv/bin/activate
python -m uvicorn main:app --reload --port 8000
```

### Q2: `tesseract is not installed or it's not in your PATH`

```bash
brew install tesseract tesseract-lang
which tesseract
```

### Q3: 跑很久（>20 分鐘）

常見原因是 OCR 圖片很多、PDF 掃描頁面多、或本機 LLM 推理較慢。  
建議用 `/debug-run/{run_id}/classification` 確認進度與檔案是否正在被處理。

### Q4: Excel 開啟出現 Repair 提示（external links / drawing）

模板含 external links / drawings 時，`openpyxl` 另存可能觸發 Excel 修復提示。  
資料通常仍能寫入，但若你想完全消除提示，建議建立「專用 automation template」移除 external links/drawings 後再用。

---

## 專案結構

```text
it-audit-agent/
  main.py                       # FastAPI backend
  tools/
    ingest.py                   # OCR / PDF / Office 解析
    itgc_filler.py              # ITGC 產出與 Excel 寫入（含 debug log）
    soc_filler.py               # SOC 產出與 Excel 寫入
    drl_checker.py              # DRL 檢查
  templates/
    itgc_mapping_rules.yaml     # ITGC cell mapping / 規則
    ITGC-Assessment-Workbook_2025_template-*.xlsx
    Finished_ITGC_example_*.xlsx
  output/
    history/runs/{run_id}/...
  it-audit-agent-ui/            # React frontend
```
