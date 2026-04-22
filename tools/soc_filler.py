import openpyxl
from langchain_openai import ChatOpenAI
from langchain_ollama import ChatOllama
import os
import sys
from pathlib import Path
from openpyxl.cell.cell import MergedCell
from dotenv import load_dotenv
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from tools.ingest import load_file
load_dotenv(dotenv_path=PROJECT_ROOT / ".env", override=True)

OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b-instruct").strip()
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip()
USE_LOCAL_ONLY = str(os.getenv("USE_LOCAL_ONLY", "true")).lower() in {"1", "true", "yes", "y", "on"}
PPLX_API_KEY = os.getenv("PPLX_API_KEY")
PPLX_BASE_URL = os.getenv("PPLX_BASE_URL", "https://api.perplexity.ai")
PPLX_MODEL = os.getenv("PPLX_MODEL", "sonar-pro")
SOC_MAX_TEXT_LEN = int(os.getenv("SOC_MAX_TEXT_LEN", "2500"))
SOC_SERVICE_ORG_CELL = os.getenv("SOC_SERVICE_ORG_CELL", "C7")
SOC_COVERAGE_CELL = os.getenv("SOC_COVERAGE_CELL", "C8")
SOC_OPINION_CELL = os.getenv("SOC_OPINION_CELL", "C14")
SOC_OPINION_NOTES_CELL = os.getenv("SOC_OPINION_NOTES_CELL", "C15")
SOC_RELIANCE_CELL = os.getenv("SOC_RELIANCE_CELL", "C20")
SOC_RATIONALE_CELL = os.getenv("SOC_RATIONALE_CELL", "C21")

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

SOC_PROMPT = """
You are a BDO IT Audit senior reviewing a SOC report.
You must follow these rules:
- Return strict JSON only, no markdown fence.
- Be concise, factual, and evidence-based.
- If source is Chinese, translate key content into English and mention "Translated from Chinese." in opinion_notes.

Extract and answer in this exact JSON schema:
{
  "service_org": "",
  "coverage_period": "",
  "opinion": "Unqualified/Qualified/Adverse",
  "opinion_notes": "",
  "exceptions": [],
  "cuecs": [],
  "sub_service_orgs": [],
  "reliance_conclusion": "Yes/No",
  "reliance_rationale": ""
}
"""


def _writable_cell(ws, addr: str) -> str:
    cell = ws[addr]
    if not isinstance(cell, MergedCell):
        return addr
    for merged_range in ws.merged_cells.ranges:
        if addr in merged_range:
            return merged_range.start_cell.coordinate
    return addr


def _overwrite_with_truncate(ws, addr: str, value) -> str:
    target = _writable_cell(ws, addr)
    text = value if isinstance(value, str) else str(value or "")
    if len(text) > SOC_MAX_TEXT_LEN:
        text = text[:SOC_MAX_TEXT_LEN]
        print(f"   ↳ Truncated content to {SOC_MAX_TEXT_LEN} chars for {target}")
    ws[target] = text
    return target

def fill_soc_template(soc_doc_path: str, client_name: str, output_path: str):
    # Parse SOC doc (any format)
    soc_text = load_file(soc_doc_path)

    # LLM extract structured data
    response = invoke_llm([
        {"role": "system", "content": SOC_PROMPT},
        {"role": "user", "content": f"SOC Report Content:\n{soc_text[:6000]}"}  # Trim for context
    ])

    import json
    try:
        data = json.loads(response.content)
    except:
        print("⚠️ JSON parse failed, raw output:", response.content)
        return

    # Fill template
    wb = openpyxl.load_workbook("templates/SOC-Evaluation-Template-v2025.08-2.xlsx")
    ws = wb["SOC Assessment"]  # Adjust sheet name to match your template

    # Overwrite existing values; merged cells are resolved to their writable anchor.
    service_cell = _overwrite_with_truncate(ws, SOC_SERVICE_ORG_CELL, data.get("service_org", ""))
    coverage_cell = _overwrite_with_truncate(ws, SOC_COVERAGE_CELL, data.get("coverage_period", ""))
    opinion_cell = _overwrite_with_truncate(ws, SOC_OPINION_CELL, data.get("opinion", ""))
    opinion_note_cell = _overwrite_with_truncate(ws, SOC_OPINION_NOTES_CELL, data.get("opinion_notes", ""))
    reliance_cell = _overwrite_with_truncate(ws, SOC_RELIANCE_CELL, data.get("reliance_conclusion", ""))
    rationale_cell = _overwrite_with_truncate(ws, SOC_RATIONALE_CELL, data.get("reliance_rationale", ""))

    wb.save(output_path)
    print(f"✅ SOC Template saved: {output_path}")
    print(
        f"   ↳ Wrote SOC fields to {service_cell}, {coverage_cell}, {opinion_cell}, "
        f"{opinion_note_cell}, {reliance_cell}, {rationale_cell}"
    )
    print(f"Reliance: {data.get('reliance_conclusion')} — {data.get('reliance_rationale')}")


# Test
if __name__ == "__main__":
    fill_soc_template("uploads/soc_report.pdf", "ABC Limited", "output/SOC_ABC_Limited_filled.xlsx")
