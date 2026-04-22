import openpyxl
from langchain_openai import ChatOpenAI
from langchain_ollama import ChatOllama
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_pinecone import PineconeVectorStore
import os
import re
from pathlib import Path
from openpyxl.cell.cell import MergedCell
from dotenv import load_dotenv
import yaml
from typing import Optional
PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=PROJECT_ROOT / ".env", override=True)
ITGC_RULES_PATH = PROJECT_ROOT / "templates" / "itgc_mapping_rules.yaml"
TEMPLATE_DIR = PROJECT_ROOT / "templates"

ITGC_CLIENT_NAME_CELL = os.getenv("ITGC_CLIENT_NAME_CELL", "B5")
ITGC_FINDING_CELL = os.getenv("ITGC_FINDING_CELL", "B30")
ITGC_MAX_TEXT_LEN = int(os.getenv("ITGC_MAX_TEXT_LEN", "4000"))

OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b-instruct").strip()
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip()
USE_LOCAL_ONLY = str(os.getenv("USE_LOCAL_ONLY", "true")).lower() in {"1", "true", "yes", "y", "on"}
PPLX_API_KEY = os.getenv("PPLX_API_KEY")
PPLX_BASE_URL = os.getenv("PPLX_BASE_URL", "https://api.perplexity.ai")
PPLX_MODEL = os.getenv("PPLX_MODEL", "sonar-pro")

embeddings = HuggingFaceEmbeddings(
    model_name=os.getenv("EMBED_MODEL_PATH") or os.getenv("EMBED_MODEL_NAME", "sentence-transformers/all-MiniLM-L6-v2"),
    model_kwargs={
        "device": os.getenv("EMBED_DEVICE", "cpu"),
        "local_files_only": str(os.getenv("EMBED_LOCAL_ONLY", "false")).lower() in {"1", "true", "yes", "y", "on"},
    },
    encode_kwargs={"batch_size": int(os.getenv("EMBED_BATCH_SIZE", "32"))},
)
vectorstore = PineconeVectorStore(
    index_name=os.getenv("PINECONE_INDEX", "it-audit-rag"),
    embedding=embeddings,
    pinecone_api_key=os.getenv("PINECONE_API_KEY"),
)


def _load_itgc_rules() -> dict:
    if not ITGC_RULES_PATH.exists():
        return {}
    try:
        data = yaml.safe_load(ITGC_RULES_PATH.read_text(encoding="utf-8")) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


ITGC_RULES = _load_itgc_rules()


def _norm_control(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "").strip()).upper()


def _sentence_limit(text: str, max_sentences: Optional[int]) -> str:
    if not text or not isinstance(max_sentences, int) or max_sentences <= 0:
        return text
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return " ".join(parts[:max_sentences]).strip()


def _extract_conclusion_code(text: str) -> str:
    candidates = re.findall(r"\b(E|PE|NT|DS|DIS|DSI|OES|OEU|NA)\b", text.upper())
    if not candidates:
        return "NT"
    code = candidates[-1]
    if code in {"DS", "OES"}:
        return "E"
    if code in {"DIS", "DSI", "OEU"}:
        return "PE"
    if code == "NA":
        return "NT"
    return code


def _token_from_code(kind: str, code: str) -> str:
    mapping = ITGC_RULES.get("conclusion_mapping", {})
    if isinstance(mapping, dict):
        sub = mapping.get(kind, {})
        if isinstance(sub, dict):
            token = sub.get(code)
            if isinstance(token, str) and token.strip():
                return token.strip()
    return {"E": "satisfactory", "PE": "unsatisfactory", "NT": "N/A"}.get(code, "N/A")


def _common_cells() -> list[dict]:
    mapping = ITGC_RULES.get("cell_mapping", {})
    if not isinstance(mapping, dict):
        return []
    common = mapping.get("common", [])
    return common if isinstance(common, list) else []


def _control_cells(control_id: str) -> list[dict]:
    mapping = ITGC_RULES.get("cell_mapping", {})
    if not isinstance(mapping, dict):
        return []
    target = _norm_control(control_id)
    for cfg in mapping.values():
        if not isinstance(cfg, dict):
            continue
        sheet = cfg.get("sheet")
        if isinstance(sheet, str) and _norm_control(sheet) == target:
            cells = cfg.get("cells", [])
            return cells if isinstance(cells, list) else []
    # Auto-expand default structure for controls that share MAC-like template layout.
    return [
        {
            "cell": "C17",
            "field": "evaluation_of_design",
            "writer": {"max_sentences": 3, "include_conclusion_code": True},
        },
        {
            "cell": "C18",
            "field": "design_conclusion",
            "writer": {"format": "single_token"},
        },
        {
            "cell": "C21",
            "field": "walkthrough_docs",
            "writer": {"format": "bulleted_filenames"},
        },
        {
            "cell": "C22",
            "field": "evaluation_of_implementation",
            "writer": {"max_sentences": 3, "include_conclusion_code": True},
        },
        {
            "cell": "C23",
            "field": "implementation_conclusion",
            "writer": {"format": "single_token"},
        },
    ]


def _resolve_sheet_name(wb, control_id: str) -> Optional[str]:
    if control_id in wb.sheetnames:
        return control_id
    target = _norm_control(control_id)
    for name in wb.sheetnames:
        if _norm_control(name) == target:
            return name
    return None


def _cell_text(ws, addr: str) -> str:
    try:
        value = ws[addr].value
    except Exception:
        return ""
    if value is None:
        return ""
    return str(value).strip()


def _normalize_evidence(control_evidence) -> tuple[str, list[str]]:
    if isinstance(control_evidence, str):
        return control_evidence, []

    filenames = []
    chunks = []

    if isinstance(control_evidence, dict):
        control_evidence = [control_evidence]

    if isinstance(control_evidence, list):
        for item in control_evidence:
            if isinstance(item, dict):
                fname = str(item.get("filename", "")).strip()
                text = str(item.get("text", "")).strip()
                if fname:
                    filenames.append(fname)
                if text:
                    prefix = f"[Document: {fname}]\n" if fname else ""
                    chunks.append(prefix + text)
            elif isinstance(item, str) and item.strip():
                chunks.append(item.strip())

    merged_text = "\n\n".join(chunks)
    if len(merged_text) > 14000:
        merged_text = merged_text[:14000]

    # Keep original order, dedupe file names.
    seen = set()
    unique_names = []
    for n in filenames:
        if n not in seen:
            unique_names.append(n)
            seen.add(n)
    return merged_text, unique_names


def _build_style_examples() -> dict[str, list[str]]:
    cache = {}
    for xlsx_path in sorted(TEMPLATE_DIR.glob("Finished_ITGC_example_*.xlsx")):
        try:
            wb = openpyxl.load_workbook(xlsx_path, data_only=True)
        except Exception:
            continue
        for sheet_name in wb.sheetnames:
            key = _norm_control(sheet_name)
            if not re.match(r"^[A-Z]+[0-9]+(?:\.[0-9]+)?$", key):
                continue
            ws = wb[sheet_name]
            snippets = []
            for addr in ("C17", "C22", "B30", "C21"):
                val = ws[addr].value
                if isinstance(val, str) and val.strip():
                    snippets.append(val.strip())
            if not snippets:
                continue
            merged = " ".join(snippets)
            if len(merged) > 1200:
                merged = merged[:1200]
            text = f"[{xlsx_path.name}] {merged}"
            cache.setdefault(key, []).append(text)
    return cache


STYLE_EXAMPLES = _build_style_examples()


def build_llm():
    ollama_llm = ChatOllama(model=OLLAMA_MODEL, base_url=OLLAMA_BASE_URL)
    pplx_llm = None
    if not USE_LOCAL_ONLY and PPLX_API_KEY:
        pplx_llm = ChatOpenAI(
            model=PPLX_MODEL,
            api_key=PPLX_API_KEY,
            base_url=PPLX_BASE_URL,
        )
    return ollama_llm, pplx_llm


PRIMARY_LLM, FALLBACK_LLM = build_llm()


def invoke_llm(messages):
    try:
        return PRIMARY_LLM.invoke(messages)
    except Exception as exc:
        if FALLBACK_LLM is not None:
            print(f"⚠️ Ollama failed, fallback to API model: {exc}")
            return FALLBACK_LLM.invoke(messages)
        raise RuntimeError(
            "Local Ollama call failed and no API fallback configured. "
            "Ensure Ollama is running and model is pulled, or set PPLX_API_KEY."
        ) from exc

SYSTEM_PROMPT = """
You are a BDO IT Audit senior with 10 years experience.
Write concise, professional findings EXACTLY like BDO audit workpapers:
- Describe ACTUAL controls, never write "management understands"
- Always mention: evidence source, who provided it, date generated
- Use format: [Evidence]. [Finding]. [Conclusion: DS/DIS/DSI/OES/OEU/NA]
- Max 3 sentences per control
- If Chinese evidence: translate key points, note "Original in Chinese"
Example: "Obtained user access list from IT dept dated 15/01/26. 
Sampled 5 new users; all approvals by data owner confirmed prior to access grant. 
Control conclusion: DIS."
"""

def fill_itgc_control_sections(control_id: str, client_evidence: str, client_name: str, ws) -> dict:
    """LLM fills one control tab using RAG + client evidence."""
    # RAG: get BDO procedure for this control
    rag_context = vectorstore.similarity_search(f"{control_id} testing procedure walkthrough", k=2)
    rag_text = "\n".join([r.page_content for r in rag_context])

    sheet_context = {
        "A8": _cell_text(ws, "A8"),
        "B8": _cell_text(ws, "B8"),
        "A16": _cell_text(ws, "A16"),
        "C16": _cell_text(ws, "C16"),
        "B17": _cell_text(ws, "B17"),
        "A20": _cell_text(ws, "A20"),
        "C20": _cell_text(ws, "C20"),
        "B21": _cell_text(ws, "B21"),
        "B22": _cell_text(ws, "B22"),
    }

    example_refs = STYLE_EXAMPLES.get(_norm_control(control_id), [])[:2]
    example_block = ""
    if example_refs:
        example_block = "\nReference finished examples (tone/style only, never copy facts):\n" + "\n\n".join(example_refs)

    base_context = f"""
    Client: {client_name}
    Control: {control_id}
    
    BDO Procedure (from template):
    {rag_text}
    
    Client Evidence Provided:
    {client_evidence}
    {example_block}
    """

    design_prompt = f"""
{base_context}
Template context for DESIGN (must use these as guidance):
- A8/B8: {_cell_text(ws, "A8")} | {_cell_text(ws, "B8")}
- A16/C16/B17: {_cell_text(ws, "A16")} | {_cell_text(ws, "C16")} | {_cell_text(ws, "B17")}

Write ONLY "Evaluation of Design of Control" narrative for cell C17.
Rules:
- Max 3 sentences, concise and audit-ready.
- Focus on policy/process/control design, not walkthrough testing.
- End with conclusion code in parentheses: (E/PE/NT).
"""
    impl_prompt = f"""
{base_context}
Template context for IMPLEMENTATION + WALKTHROUGH (must use these as guidance):
- A8/B8: {_cell_text(ws, "A8")} | {_cell_text(ws, "B8")}
- A20/C20/B21/B22: {_cell_text(ws, "A20")} | {_cell_text(ws, "C20")} | {_cell_text(ws, "B21")} | {_cell_text(ws, "B22")}

Write ONLY "Evaluation of Implementation of Control and walkthrough" narrative for cell C22.
Rules:
- Max 3 sentences, concise and audit-ready.
- Focus on sample testing, execution evidence, exceptions/remediation.
- Must be different from the design narrative.
- End with conclusion code in parentheses: (E/PE/NT).
"""

    design_resp = invoke_llm(
        [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": design_prompt}]
    ).content
    impl_resp = invoke_llm(
        [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": impl_prompt}]
    ).content

    return {
        "design": (design_resp or "").strip(),
        "implementation": (impl_resp or "").strip(),
        "combined": f"{(design_resp or '').strip()}\n\n{(impl_resp or '').strip()}".strip(),
        "template_context": sheet_context,
    }

def fill_itgc_workbook(
    client_name: str,
    evidence_map: dict,
    output_path: str,
    reporting_period: Optional[str] = None,
    systems_list: Optional[list[str]] = None,
):
    """
    Fill full ITGC workbook.
    evidence_map = {"MAC1.1": "user list text...", "DBC1.1": "backup schedule text..."}
    """
    wb = openpyxl.load_workbook("templates/ITGC-Assessment-Workbook_2025_template-v2025.11.xlsx")
    debug_log = {
        "common_writes": [],
        "control_writes": {},
    }

    def writable_cell(addr: str, ws):
        cell = ws[addr]
        if not isinstance(cell, MergedCell):
            return addr

        for merged_range in ws.merged_cells.ranges:
            if addr in merged_range:
                return merged_range.start_cell.coordinate
        return addr

    def overwrite_with_truncate(ws, addr: str, value: str, field: str = "", source: str = "") -> dict:
        target = writable_cell(addr, ws)
        before = ws[target].value
        text = value if isinstance(value, str) else str(value)
        truncated = False
        if len(text) > ITGC_MAX_TEXT_LEN:
            text = text[:ITGC_MAX_TEXT_LEN]
            truncated = True
            print(f"   ↳ Truncated content to {ITGC_MAX_TEXT_LEN} chars for {target}")
        ws[target] = text
        return {
            "sheet": ws.title,
            "requested_cell": addr,
            "target_cell": target,
            "field": field,
            "before": "" if before is None else str(before),
            "after": text,
            "truncated": truncated,
            "source": source,
        }

    systems_list = systems_list or []

    # YAML common mapping first; fallback stays available below.
    for rule in _common_cells():
        if not isinstance(rule, dict):
            continue
        cell = rule.get("cell")
        field = rule.get("field")
        writer = rule.get("writer", {})
        if not isinstance(cell, str) or not isinstance(field, str):
            continue
        if cell == "D10_E10_plus":
            continue
        for ws in wb.worksheets:
            if field == "client_name":
                rec = overwrite_with_truncate(ws, cell, client_name, field=field, source="yaml.common")
                debug_log["common_writes"].append(rec)
            elif field == "reporting_period" and reporting_period:
                rec = overwrite_with_truncate(ws, cell, reporting_period, field=field, source="yaml.common")
                debug_log["common_writes"].append(rec)
            elif field == "primary_application" and systems_list:
                rec = overwrite_with_truncate(ws, cell, systems_list[0], field=field, source="yaml.common")
                debug_log["common_writes"].append(rec)

    for control_id, evidence in evidence_map.items():
        sheet_name = _resolve_sheet_name(wb, control_id)
        if not sheet_name:
            print(f"⚠️ Tab {control_id} not found in workbook")
            continue

        ws = wb[sheet_name]
        evidence_text, evidence_files = _normalize_evidence(evidence)
        sections = fill_itgc_control_sections(control_id, evidence_text, client_name, ws)
        design_finding = sections.get("design", "")
        impl_finding = sections.get("implementation", "")
        finding = sections.get("combined", "") or f"{design_finding}\n\n{impl_finding}".strip()
        print(f"✅ {control_id}: {finding[:80]}...")
        code = _extract_conclusion_code(finding)
        control_rules = _control_cells(control_id)

        if control_rules:
            write_records = []
            for rule in control_rules:
                if not isinstance(rule, dict):
                    continue
                cell = rule.get("cell")
                field = str(rule.get("field", "")).lower()
                writer = rule.get("writer", {}) if isinstance(rule.get("writer", {}), dict) else {}
                if not isinstance(cell, str):
                    continue
                fmt = writer.get("format")
                max_sentences = writer.get("max_sentences")
                include_code = bool(writer.get("include_conclusion_code", False))

                if fmt == "single_token":
                    kind = "design" if "design" in field else "implementation"
                    value = _token_from_code(kind, code)
                elif fmt == "bulleted_filenames":
                    if evidence_files:
                        value = "\n".join([f"- {name}" for name in evidence_files])
                    else:
                        value = f"- Evidence mapped to {control_id} in this run."
                else:
                    if "evaluation_of_design" in field:
                        base_text = design_finding or finding
                    elif "evaluation_of_implementation" in field:
                        base_text = impl_finding or finding
                    else:
                        base_text = finding
                    value = _sentence_limit(base_text, max_sentences if isinstance(max_sentences, int) else None)
                    if include_code and f"({code})" not in value:
                        value = f"{value} ({code})".strip()
                rec = overwrite_with_truncate(ws, cell, value, field=field, source="yaml.control")
                write_records.append(rec)
            debug_log["control_writes"][control_id] = write_records
            targets = [r["target_cell"] for r in write_records]
            print(f"   ↳ Wrote mapped fields to {', '.join(targets)}")
        else:
            # Fallback to legacy .env cell settings.
            client_rec = overwrite_with_truncate(
                ws,
                ITGC_CLIENT_NAME_CELL,
                client_name,
                field="client_name",
                source="legacy.env",
            )
            finding_rec = overwrite_with_truncate(
                ws,
                ITGC_FINDING_CELL,
                finding,
                field="finding",
                source="legacy.env",
            )
            debug_log["control_writes"][control_id] = [client_rec, finding_rec]
            print(
                f"   ↳ Wrote client name to {client_rec['target_cell']}, "
                f"finding to {finding_rec['target_cell']}"
            )

    wb.save(output_path)
    print(f"\n✅ ITGC Workbook saved: {output_path}")
    return debug_log


# Test with dummy data
if __name__ == "__main__":
    fill_itgc_workbook(
        client_name="ABC Limited",
        evidence_map={
            "MAC1.1": "User access list provided by IT mgr on 03/03/26. 50 active users. New user form requires HOD approval.",
            "DBC1.1": "Backup schedule screenshot: daily 2am, AWS S3. Retention 30 days. IT confirmed no failures in 2025."
        },
        output_path="output/ITGC_ABC_Limited_filled.xlsx"
    )
