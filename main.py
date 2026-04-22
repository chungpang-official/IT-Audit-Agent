import os
import re
import shutil
import sys
import traceback
from datetime import datetime, timezone
from json import JSONDecodeError
import json
from pathlib import Path
from typing import Optional
from uuid import uuid4
import yaml

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

load_dotenv(dotenv_path=PROJECT_ROOT / ".env", override=True)

from tools.drl_checker import check_drl
from tools.ingest import load_file
from tools.itgc_filler import fill_itgc_workbook
from tools.soc_filler import fill_soc_template

UPLOAD_DIR = PROJECT_ROOT / "uploads"
OUTPUT_DIR = PROJECT_ROOT / "output"
HISTORY_DIR = OUTPUT_DIR / "history"
RUNS_DIR = HISTORY_DIR / "runs"
ITGC_RULES_PATH = PROJECT_ROOT / "templates" / "itgc_mapping_rules.yaml"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
RUNS_DIR.mkdir(parents=True, exist_ok=True)

DEFAULT_CONTROL_IDS = [
    "MAC1.1",
    "MAC1.2",
    "MAC1.3",
    "MAC1.4",
    "MAC2",
    "DAC1.1",
    "DAC1.2",
    "DAC2",
    "DAC3",
    "OSAC1.1",
    "OSAC1.2",
    "OSAC2",
    "PCC1.2",
    "PCC2.1",
    "PCC2.2",
    "PCC3.1",
    "PCC3.2",
    "DPC1.1",
    "DPC1.2",
    "DCC1",
    "NOC1.1",
    "NOC1.2",
    "NSC1.1",
    "NSC1.2",
    "NSC1.3",
    "NSC1.4",
    "NSC1.5",
    "NSC2",
    "DBC1.1",
    "DBC1.2",
    "PCC1.1",
]

DEFAULT_CONTROL_KEYWORDS = {
    "MAC1.1": [
        "user access", "user list", "access list", "role matrix", "least privilege",
        "账号权限", "帳號權限", "用户权限", "使用者權限", "角色权限", "角色權限",
    ],
    "MAC1.2": [
        "new user", "onboarding", "joiner", "account creation", "access request",
        "新增用户", "新增使用者", "开户", "開戶", "账号开通", "帳號開通",
    ],
    "MAC1.3": [
        "terminated user", "offboarding", "leaver", "access removal", "disable account",
        "离职", "離職", "账号停用", "帳號停用", "权限移除", "權限移除",
    ],
    "MAC1.4": [
        "periodic access review", "user recertification", "access review", "super user review",
        "权限审阅", "權限審閱", "账号审阅", "帳號審閱", "超级用户", "超級用戶",
    ],
    "MAC2": [
        "privileged", "super user", "admin account", "high privilege",
        "特权账号", "特權帳號", "高权限", "高權限", "管理员账号", "管理員帳號",
    ],
    "DAC1.1": [
        "password policy", "mfa", "multi-factor", "login control", "authentication policy",
        "密码策略", "密碼策略", "多因素", "多因子", "登录策略", "登入策略", "身份验证", "身分驗證",
    ],
    "DBC1.1": [
        "backup", "restore", "recovery", "dr test", "retention",
        "备份", "備份", "恢复", "復原", "恢复演练", "復原演練", "灾备", "災備",
    ],
    "PCC1.1": [
        "antivirus", "endpoint protection", "patch", "vulnerability", "malware",
        "防病毒", "防毒", "弱点", "弱點", "漏洞", "補丁", "修补", "修補",
    ],
}

OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b-instruct").strip()
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip()
USE_LOCAL_ONLY = str(os.getenv("USE_LOCAL_ONLY", "true")).lower() in {"1", "true", "yes", "y", "on"}
PPLX_API_KEY = os.getenv("PPLX_API_KEY")
PPLX_BASE_URL = os.getenv("PPLX_BASE_URL", "https://api.perplexity.ai")
PPLX_MODEL = os.getenv("PPLX_MODEL", "sonar-pro")


def _load_itgc_rules() -> dict:
    if not ITGC_RULES_PATH.exists():
        return {}
    try:
        data = yaml.safe_load(ITGC_RULES_PATH.read_text(encoding="utf-8")) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _extract_control_ids(rules: dict) -> list[str]:
    control_ids = []

    controls = rules.get("controls")
    if isinstance(controls, dict):
        for ctrl in controls.keys():
            if isinstance(ctrl, str) and ctrl.strip():
                control_ids.append(ctrl.strip())

    cell_mapping = rules.get("cell_mapping")
    if isinstance(cell_mapping, dict):
        for val in cell_mapping.values():
            if not isinstance(val, dict):
                continue
            sheet = val.get("sheet")
            if not isinstance(sheet, str):
                continue
            candidate = sheet.strip()
            if re.match(r"^[A-Za-z]+[0-9]+(?:\.[0-9]+)?$", candidate):
                control_ids.append(candidate.upper())

    deduped = []
    seen = set()
    for c in control_ids:
        if c not in seen:
            deduped.append(c)
            seen.add(c)
    return deduped


def _extract_control_keywords(rules: dict) -> dict[str, list[str]]:
    controls = rules.get("controls")
    if not isinstance(controls, dict):
        return {}
    out = {}
    for ctrl, cfg in controls.items():
        if not isinstance(ctrl, str) or not isinstance(cfg, dict):
            continue
        kws = cfg.get("keywords")
        if not isinstance(kws, list):
            continue
        out[ctrl.strip()] = [str(k).strip() for k in kws if str(k).strip()]
    return out


ITGC_RULES = _load_itgc_rules()
_yaml_control_ids = _extract_control_ids(ITGC_RULES)
CONTROL_IDS = list(dict.fromkeys([*DEFAULT_CONTROL_IDS, *_yaml_control_ids]))
CONTROL_KEYWORDS = _extract_control_keywords(ITGC_RULES) or DEFAULT_CONTROL_KEYWORDS

app = FastAPI(title="AuditAI Backend", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _safe_name(name: str) -> str:
    base = os.path.basename(name)
    base = re.sub(r"[^\w.\- ]", "_", base).strip()
    return base or "upload.bin"


def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _split_bilingual_keywords(keywords: list[str]) -> dict:
    zh = []
    en = []
    for kw in keywords:
        token = str(kw or "").strip()
        if not token:
            continue
        if re.search(r"[\u4e00-\u9fff]", token):
            zh.append(token)
        else:
            en.append(token.lower())
    return {"zh": zh, "en": en}


def _build_control_keyword_catalog() -> dict:
    catalog = {}
    for ctrl in CONTROL_IDS:
        base = CONTROL_KEYWORDS.get(ctrl, [])
        catalog[ctrl] = _split_bilingual_keywords(base)
    return catalog


def _enhance_keyword_catalog_with_ai(base_catalog: dict) -> dict:
    if not base_catalog:
        return base_catalog

    prompt = f"""
You are preparing bilingual keyword dictionaries for ITGC document routing.
Expand each control's keywords in both English and Chinese.
Return STRICT JSON ONLY in this shape:
{{
  "MAC1.1": {{"en": ["..."], "zh": ["..."]}},
  "MAC1.2": {{"en": ["..."], "zh": ["..."]}}
}}

Rules:
- Keep existing semantics for each control.
- Keep each list concise (5-12 items).
- Use only controls in this list: {", ".join(CONTROL_IDS)}

Base catalog:
{json.dumps(base_catalog, ensure_ascii=False)}
"""
    try:
        response = _invoke_router_llm(
            [
                {"role": "system", "content": "Return strict JSON only."},
                {"role": "user", "content": prompt},
            ]
        )
        raw = response.content.strip()
        payload = raw
        if payload.startswith("```"):
            payload = re.sub(r"^```(?:json)?\s*", "", payload.strip(), flags=re.IGNORECASE)
            payload = re.sub(r"\s*```$", "", payload.strip())
        data = json.loads(payload)
        if not isinstance(data, dict):
            return base_catalog

        out = {}
        for ctrl in CONTROL_IDS:
            base = base_catalog.get(ctrl, {"en": [], "zh": []})
            val = data.get(ctrl, {})
            if not isinstance(val, dict):
                out[ctrl] = base
                continue
            en = val.get("en", [])
            zh = val.get("zh", [])
            if not isinstance(en, list):
                en = []
            if not isinstance(zh, list):
                zh = []
            merged_en = list(dict.fromkeys([*base.get("en", []), *[str(x).lower().strip() for x in en if str(x).strip()]]))
            merged_zh = list(dict.fromkeys([*base.get("zh", []), *[str(x).strip() for x in zh if str(x).strip()]]))
            out[ctrl] = {"en": merged_en[:16], "zh": merged_zh[:16]}
        return out
    except Exception:
        return base_catalog


def _detect_doc_language(text: str, filename: str) -> str:
    blob = f"{filename}\n{text[:2000]}"
    zh_count = len(re.findall(r"[\u4e00-\u9fff]", blob))
    en_count = len(re.findall(r"[A-Za-z]", blob))
    if zh_count == 0 and en_count == 0:
        return "Unknown"
    return "Chinese" if zh_count >= en_count else "English"


def _classify_controls_heuristic(
    filename: str,
    text: str,
    keyword_catalog: Optional[dict] = None,
    max_controls: int = 4,
) -> list[str]:
    norm_filename = _normalize(filename)
    norm_text = _normalize(text[:2500])
    combined_lower = f"{filename}\n{text[:5000]}".lower()
    catalog = keyword_catalog or _build_control_keyword_catalog()

    scores = {}
    for ctrl in CONTROL_IDS:
        score = 0
        key = _normalize(ctrl)
        if key and (key in norm_filename or key in norm_text):
            score += 5

        lang_groups = catalog.get(ctrl, {})
        for kw in lang_groups.get("en", []):
            if kw and kw in combined_lower:
                score += 1
        for kw in lang_groups.get("zh", []):
            if kw and kw in f"{filename}\n{text[:5000]}":
                score += 1
        if score > 0:
            scores[ctrl] = score

    ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    return [ctrl for ctrl, _ in ranked[:max_controls]]


def _stage1_name_based_classify(filename: str, language: str, keyword_catalog: dict) -> list[str]:
    name = filename.lower()
    raw_name = filename
    scores = {}
    for ctrl in CONTROL_IDS:
        score = 0
        groups = keyword_catalog.get(ctrl, {})
        for kw in groups.get("en", []):
            if kw and kw in name:
                score += 2
        for kw in groups.get("zh", []):
            if kw and kw in raw_name:
                score += 2
        if _normalize(ctrl) in _normalize(filename):
            score += 4
        if score > 0:
            scores[ctrl] = score
    ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    picks = [ctrl for ctrl, _ in ranked[:4]]
    if language == "Unknown":
        return picks[:2] if len(picks) > 2 else picks
    return picks


def _classify_control(filename: str, text: str) -> Optional[str]:
    controls = _classify_controls_heuristic(filename, text)
    return controls[0] if controls else None


def _build_router_llm():
    primary = ChatOllama(model=OLLAMA_MODEL, base_url=OLLAMA_BASE_URL, format="json", temperature=0)
    fallback = None
    if not USE_LOCAL_ONLY and PPLX_API_KEY:
        fallback = ChatOpenAI(model=PPLX_MODEL, api_key=PPLX_API_KEY, base_url=PPLX_BASE_URL, temperature=0)
    return primary, fallback


ROUTER_PRIMARY_LLM, ROUTER_FALLBACK_LLM = _build_router_llm()


def _invoke_router_llm(messages):
    try:
        return ROUTER_PRIMARY_LLM.invoke(messages)
    except Exception as exc:
        if ROUTER_FALLBACK_LLM is not None:
            return ROUTER_FALLBACK_LLM.invoke(messages)
        raise RuntimeError("File routing LLM failed and no fallback model is configured.") from exc


def _summarize_image_ocr_for_routing(filename: str, ocr_text: str) -> str:
    clean = (ocr_text or "").strip()
    if not clean:
        return ""

    prompt = f"""
You are assisting IT audit evidence triage.
Given OCR text from an image/screenshot, produce a compact summary for control mapping.

Return STRICT JSON only:
{{
  "summary": "<3-6 concise sentences in English>",
  "possible_controls": ["<control id>", "..."],
  "key_terms": ["...", "..."]
}}

Known control IDs: {", ".join(CONTROL_IDS)}
Filename: {filename}
OCR text:
{clean[:4500]}
"""
    try:
        response = _invoke_router_llm(
            [
                {"role": "system", "content": "Return strict JSON only."},
                {"role": "user", "content": prompt},
            ]
        )
        raw = response.content.strip()
        payload = raw
        if payload.startswith("```"):
            payload = re.sub(r"^```(?:json)?\s*", "", payload.strip(), flags=re.IGNORECASE)
            payload = re.sub(r"\s*```$", "", payload.strip())
        data = json.loads(payload)
        summary = str(data.get("summary", "")).strip()
        controls = [c for c in data.get("possible_controls", []) if c in CONTROL_IDS]
        terms = [str(t).strip() for t in data.get("key_terms", []) if str(t).strip()]
        if not summary:
            summary = clean[:1200]
        tail = []
        if controls:
            tail.append("possible_controls: " + ", ".join(controls))
        if terms:
            tail.append("key_terms: " + ", ".join(terms[:12]))
        return summary + ("\n" + "\n".join(tail) if tail else "")
    except Exception:
        # Fallback to compact OCR excerpt when summarization fails.
        return clean[:1200]


def _assess_file_with_ai(
    filename: str,
    text: str,
    doc_language: str,
    stage1_controls: list[str],
    keyword_catalog: dict,
) -> dict:
    discovery_hints = ""
    evidence_discovery = ITGC_RULES.get("project_bootstrap", {}).get("evidence_discovery", {})
    if isinstance(evidence_discovery, dict) and evidence_discovery:
        rows = []
        for category, cfg in evidence_discovery.items():
            if not isinstance(cfg, dict):
                continue
            kws = cfg.get("include_keywords")
            exts = cfg.get("include_extensions")
            row = f"- {category}: "
            parts = []
            if isinstance(kws, list) and kws:
                parts.append("keywords=" + ", ".join(str(k) for k in kws[:20]))
            if isinstance(exts, list) and exts:
                parts.append("extensions=" + ", ".join(str(e) for e in exts))
            if parts:
                rows.append(row + "; ".join(parts))
        if rows:
            discovery_hints = "\nDiscovery hints from YAML:\n" + "\n".join(rows)

    compact_keywords = []
    for ctrl in CONTROL_IDS:
        groups = keyword_catalog.get(ctrl, {})
        en = ", ".join(groups.get("en", [])[:5])
        zh = ", ".join(groups.get("zh", [])[:5])
        compact_keywords.append(f"- {ctrl}: en[{en}] zh[{zh}]")

    prompt = f"""
You are an IT audit evidence triage assistant.
Decide if this file is useful for ITGC/SOC audit and map to control IDs.

Known control IDs: {", ".join(CONTROL_IDS)}
Control keyword hints (bilingual):
{chr(10).join(compact_keywords)}

Rules:
- Return STRICT JSON only.
- useful: true if file contains evidence usable for any control or SOC assessment.
- doc_type: one of "soc", "control_evidence", "general_reference", "irrelevant".
- control_ids: list of ONE OR MORE control IDs from known set only. Empty if none.
- confidence: float 0-1.
- rationale: short reason based on filename/content.
{discovery_hints}
File language: {doc_language}
Stage-1 (filename-based) candidate controls: {", ".join(stage1_controls) if stage1_controls else "None"}

Filename: {filename}
Content snippet:
{text[:3500]}
"""
    response = _invoke_router_llm(
        [
            {"role": "system", "content": "Return strict JSON only."},
            {"role": "user", "content": prompt},
        ]
    )

    raw = response.content.strip()
    try:
        # Accept strict JSON, fenced JSON, or extra text around JSON.
        payload = raw
        if payload.startswith("```"):
            payload = re.sub(r"^```(?:json)?\s*", "", payload.strip(), flags=re.IGNORECASE)
            payload = re.sub(r"\s*```$", "", payload.strip())
        try:
            data = json.loads(payload)
        except JSONDecodeError:
            match = re.search(r"\{[\s\S]*\}", payload)
            if not match:
                raise
            data = json.loads(match.group(0))
        useful = bool(data.get("useful", False))
        doc_type = str(data.get("doc_type", "general_reference"))
        raw_controls = data.get("control_ids", [])
        if isinstance(raw_controls, str):
            raw_controls = [x.strip() for x in raw_controls.split(",") if x.strip()]
        control_ids = [c for c in raw_controls if c in CONTROL_IDS]
        # Merge Stage-1 quick classification with Stage-2 content classification.
        merged = []
        for c in stage1_controls + control_ids:
            if c in CONTROL_IDS and c not in merged:
                merged.append(c)
        control_ids = merged
        if not control_ids:
            inferred = _classify_controls_heuristic(filename, text, keyword_catalog=keyword_catalog)
            if inferred:
                control_ids = inferred
                useful = True
                if doc_type == "general_reference":
                    doc_type = "control_evidence"
        confidence = float(data.get("confidence", 0.0))
        rationale = str(data.get("rationale", ""))
        return {
            "useful": useful,
            "doc_type": doc_type,
            "control_ids": control_ids,
            "confidence": max(0.0, min(1.0, confidence)),
            "rationale": rationale,
            "source": "ai",
        }
    except Exception:
        # Fallback heuristic when model output is not strict JSON.
        inferred = _classify_controls_heuristic(filename, text, keyword_catalog=keyword_catalog)
        merged = []
        for c in stage1_controls + inferred:
            if c in CONTROL_IDS and c not in merged:
                merged.append(c)
        return {
            "useful": bool(merged) or ("soc" in filename.lower()),
            "doc_type": "soc" if "soc" in filename.lower() else ("control_evidence" if merged else "general_reference"),
            "control_ids": merged,
            "confidence": 0.4,
            "rationale": "Fallback heuristic used because AI response was not valid JSON.",
            "source": "heuristic",
        }


def _save_upload(file: UploadFile, target_dir: Path) -> Path:
    safe = _safe_name(file.filename or "upload.bin")
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / safe
    with target.open("wb") as buf:
        shutil.copyfileobj(file.file, buf)
    return target


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=True, indent=2), encoding="utf-8")


def _load_json(path: Path):
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (JSONDecodeError, OSError):
        return None


def _list_history(limit: int = 50):
    records = []
    for run_dir in RUNS_DIR.iterdir():
        if not run_dir.is_dir():
            continue
        meta = _load_json(run_dir / "metadata.json")
        if meta:
            records.append(meta)
    records.sort(key=lambda r: r.get("started_at", ""), reverse=True)
    return records[:limit]


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/check-drl")
async def check_drl_route(files: list[UploadFile] = File(...)):
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded.")

    received = []
    for f in files:
        saved_path = _save_upload(f, UPLOAD_DIR)
        received.append(saved_path.name)

    result = check_drl(received, str(PROJECT_ROOT / "templates" / "DRL-template.xlsx"))
    return result


@app.post("/run-audit")
async def run_audit(
    client_name: str = Form(...),
    financial_period: Optional[str] = Form(None),
    control_files_json: Optional[str] = Form(None),
    files: list[UploadFile] = File(...),
):
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded.")

    run_id = datetime.now().strftime("%Y%m%d%H%M%S") + "_" + uuid4().hex[:8]
    run_dir = RUNS_DIR / run_id
    run_upload_dir = run_dir / "uploads"
    run_output_dir = run_dir / "outputs"
    run_dir.mkdir(parents=True, exist_ok=True)
    run_upload_dir.mkdir(parents=True, exist_ok=True)
    run_output_dir.mkdir(parents=True, exist_ok=True)

    safe_client = _safe_name(client_name).replace(" ", "_")
    if financial_period:
        safe_period = _safe_name(financial_period).replace(" ", "_")
        safe_client = f"{safe_client}_{safe_period}"

    metadata = {
        "run_id": run_id,
        "client_name": client_name,
        "financial_period": financial_period,
        "status": "processing",
        "started_at": _utc_now(),
        "completed_at": None,
        "input_files": [],
        "classified_controls": [],
        "unclassified_files": [],
        "file_assessments": [],
        "control_keywords_catalog": None,
        "itgc_write_debug": None,
        "outputs": {"itgc": None, "soc": None},
        "error": None,
    }
    _save_json(run_dir / "metadata.json", metadata)

    evidence_map = {}
    unclassified_files = []
    soc_path = None
    keyword_catalog = _enhance_keyword_catalog_with_ai(_build_control_keyword_catalog())
    metadata["control_keywords_catalog"] = keyword_catalog
    manual_map = {}
    filename_to_manual_controls = {}

    if control_files_json:
        try:
            parsed = json.loads(control_files_json)
            if isinstance(parsed, dict):
                for ctrl, names in parsed.items():
                    if ctrl not in CONTROL_IDS:
                        continue
                    if not isinstance(names, list):
                        continue
                    cleaned = [str(n).strip() for n in names if str(n).strip()]
                    if cleaned:
                        manual_map[ctrl] = cleaned
            for ctrl, names in manual_map.items():
                for name in names:
                    filename_to_manual_controls.setdefault(name, [])
                    if ctrl not in filename_to_manual_controls[name]:
                        filename_to_manual_controls[name].append(ctrl)
        except Exception:
            manual_map = {}
            filename_to_manual_controls = {}
    metadata["manual_control_map"] = manual_map

    try:
        for f in files:
            saved_path = _save_upload(f, run_upload_dir)
            metadata["input_files"].append(saved_path.name)
            raw_text = load_file(str(saved_path))
            text_for_routing = raw_text
            if saved_path.suffix.lower() in {".png", ".jpg", ".jpeg"}:
                summarized = _summarize_image_ocr_for_routing(saved_path.name, raw_text)
                if summarized.strip():
                    text_for_routing = summarized

            doc_language = _detect_doc_language(text_for_routing, saved_path.name)
            stage1_controls = _stage1_name_based_classify(saved_path.name, doc_language, keyword_catalog)
            assessment = _assess_file_with_ai(
                saved_path.name,
                text_for_routing,
                doc_language=doc_language,
                stage1_controls=stage1_controls,
                keyword_catalog=keyword_catalog,
            )
            assessment["filename"] = saved_path.name
            assessment["doc_language"] = doc_language
            assessment["stage1_controls"] = stage1_controls
            manual_controls = filename_to_manual_controls.get(saved_path.name, [])
            assessment["manual_controls"] = manual_controls
            if text_for_routing != raw_text:
                assessment["image_summary_used"] = True
            metadata["file_assessments"].append(assessment)

            if assessment["doc_type"] == "soc":
                soc_path = str(saved_path)
                continue

            final_controls = [c for c in assessment.get("control_ids", []) if c in CONTROL_IDS]
            if not final_controls:
                final_controls = _classify_controls_heuristic(
                    saved_path.name,
                    text_for_routing,
                    keyword_catalog=keyword_catalog,
                )
            for c in manual_controls:
                if c in CONTROL_IDS and c not in final_controls:
                    final_controls.append(c)
            assessment["final_controls"] = final_controls

            assigned = False
            for control in final_controls:
                evidence_map.setdefault(control, []).append(
                    {"filename": saved_path.name, "text": raw_text}
                )
                assigned = True

            if not assigned:
                unclassified_files.append(saved_path.name)

        itgc_name = f"{run_id}_ITGC_{safe_client}.xlsx"
        itgc_out = run_output_dir / itgc_name
        itgc_debug = fill_itgc_workbook(
            client_name,
            evidence_map,
            str(itgc_out),
            reporting_period=financial_period,
            systems_list=[],
        )
        if not itgc_out.exists():
            raise RuntimeError(f"ITGC output was not generated: {itgc_out}")
        shutil.copy2(itgc_out, OUTPUT_DIR / itgc_name)

        soc_name = None
        if soc_path:
            soc_name = f"{run_id}_SOC_{safe_client}.xlsx"
            soc_out = run_output_dir / soc_name
            fill_soc_template(soc_path, client_name, str(soc_out))
            if not soc_out.exists():
                raise RuntimeError(f"SOC output was not generated: {soc_out}")
            shutil.copy2(soc_out, OUTPUT_DIR / soc_name)

        metadata["classified_controls"] = sorted(evidence_map.keys())
        metadata["unclassified_files"] = unclassified_files
        metadata["itgc_write_debug"] = itgc_debug
        metadata["outputs"]["itgc"] = itgc_name
        metadata["outputs"]["soc"] = soc_name
        metadata["status"] = "complete"
        metadata["completed_at"] = _utc_now()
        _save_json(run_dir / "metadata.json", metadata)

        return {
            "run_id": run_id,
            "itgc": itgc_name,
            "soc": soc_name,
            "classified_controls": metadata["classified_controls"],
            "unclassified_files": metadata["unclassified_files"],
            "status": "complete",
        }
    except Exception as exc:
        metadata["status"] = "failed"
        metadata["completed_at"] = _utc_now()
        metadata["error"] = str(exc)
        _save_json(run_dir / "metadata.json", metadata)
        (run_dir / "traceback.txt").write_text(traceback.format_exc(), encoding="utf-8")
        raise HTTPException(
            status_code=500,
            detail={
                "run_id": run_id,
                "status": "failed",
                "error": str(exc),
            },
        ) from exc


@app.get("/history")
def history(limit: int = 50):
    return {"items": _list_history(limit=limit)}


@app.get("/history/{run_id}")
def history_detail(run_id: str):
    run_dir = RUNS_DIR / _safe_name(run_id)
    meta = _load_json(run_dir / "metadata.json")
    if not meta:
        raise HTTPException(status_code=404, detail="Run not found.")
    traceback_text = None
    tb = run_dir / "traceback.txt"
    if tb.exists():
        traceback_text = tb.read_text(encoding="utf-8")
    return {"metadata": meta, "traceback": traceback_text}


@app.get("/debug-run/{run_id}")
def debug_run(run_id: str):
    run_dir = RUNS_DIR / _safe_name(run_id)
    meta = _load_json(run_dir / "metadata.json")
    if not meta:
        raise HTTPException(status_code=404, detail="Run not found.")

    debug_info = meta.get("itgc_write_debug")
    if not debug_info:
        return {
            "run_id": run_id,
            "status": meta.get("status"),
            "message": "No ITGC write debug data found for this run.",
            "classified_controls": meta.get("classified_controls", []),
            "unclassified_files": meta.get("unclassified_files", []),
        }

    return {
        "run_id": run_id,
        "status": meta.get("status"),
        "classified_controls": meta.get("classified_controls", []),
        "unclassified_files": meta.get("unclassified_files", []),
        "itgc_output": meta.get("outputs", {}).get("itgc"),
        "itgc_write_debug": debug_info,
    }


@app.get("/debug-run/{run_id}/classification")
def debug_run_classification(run_id: str):
    run_dir = RUNS_DIR / _safe_name(run_id)
    meta = _load_json(run_dir / "metadata.json")
    if not meta:
        raise HTTPException(status_code=404, detail="Run not found.")

    assessments = meta.get("file_assessments", [])
    rows = []
    for idx, item in enumerate(assessments, start=1):
        if not isinstance(item, dict):
            continue
        stage1 = item.get("stage1_controls", [])
        stage2 = item.get("control_ids", [])
        final_controls = item.get("final_controls", [])
        rows.append(
            {
                "row_no": idx,
                "filename": item.get("filename"),
                "doc_language": item.get("doc_language", "Unknown"),
                "doc_type": item.get("doc_type"),
                "source": item.get("source"),
                "confidence": item.get("confidence"),
                "stage1_controls": stage1 if isinstance(stage1, list) else [],
                "stage2_controls": stage2 if isinstance(stage2, list) else [],
                "final_controls": final_controls if isinstance(final_controls, list) else [],
                "useful": bool(item.get("useful", False)),
                "rationale": item.get("rationale", ""),
            }
        )

    return {
        "run_id": run_id,
        "status": meta.get("status"),
        "total_files": len(rows),
        "columns": [
            "row_no",
            "filename",
            "doc_language",
            "doc_type",
            "source",
            "confidence",
            "stage1_controls",
            "stage2_controls",
            "final_controls",
            "useful",
            "rationale",
        ],
        "rows": rows,
    }


@app.get("/history/{run_id}/download/{filename}")
def history_download(run_id: str, filename: str):
    run_dir = RUNS_DIR / _safe_name(run_id)
    target = run_dir / "outputs" / _safe_name(filename)
    if not target.exists():
        raise HTTPException(status_code=404, detail="File not found in this run.")
    return FileResponse(str(target), filename=target.name)


@app.get("/download/{filename}")
async def download(filename: str):
    safe = _safe_name(filename)
    target = OUTPUT_DIR / safe
    if not target.exists():
        raise HTTPException(status_code=404, detail="File not found.")
    return FileResponse(str(target), filename=safe)
