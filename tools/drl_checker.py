import openpyxl


def check_drl(received_files: list[str], drl_template_path: str) -> dict:
    """
    Compare received files against required document names from DRL template.
    Returns: {"missing": [], "complete": bool, "message": str}
    """
    wb = openpyxl.load_workbook(drl_template_path)
    ws = wb.active

    required = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row and row[0]:
            required.append(str(row[0]).strip())

    received_text = " ".join([f.lower() for f in received_files])
    missing = []
    for req in required:
        keywords = req.lower().split()
        if not any(k in received_text for k in keywords):
            missing.append(req)

    if missing:
        return {
            "complete": False,
            "missing": missing,
            "message": (
                f"DRL incomplete. Missing {len(missing)} item(s):\n"
                + "\n".join([f"- {m}" for m in missing])
            ),
        }
    return {"complete": True, "missing": [], "message": "All required DRL items received."}


if __name__ == "__main__":
    result = check_drl(
        received_files=["user_access.xlsx", "soc_report.pdf"],
        drl_template_path="templates/DRL-template.xlsx",
    )
    print(result["message"])
import openpyxl
from tools.ingest import load_file

def check_drl(received_files: list[str], drl_template_path: str) -> dict:
    """
    Compare received files vs DRL template.
    Returns: {missing: [], complete: bool, message: str}
    """
    # Load DRL template (your actual template)
    wb = openpyxl.load_workbook(drl_template_path)
    ws = wb.active

    # Extract required docs from DRL (adjust row/col to your template)
    required = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row[0]:  # Column A = doc name
            required.append(str(row[0]).strip())

    # Match received files (by keyword, not exact name)
    received_text = " ".join([f.lower() for f in received_files])
    missing = []
    for req in required:
        keywords = req.lower().split()
        if not any(k in received_text for k in keywords):
            missing.append(req)

    if missing:
        return {
            "complete": False,
            "missing": missing,
            "message": f"⚠️ DRL Incomplete. Missing {len(missing)} items:\n" +
                       "\n".join([f"- {m}" for m in missing]) +
                       "\n\nPlease send updated DRL to client."
        }
    return {"complete": True, "missing": [], "message": "✅ All documents received. Starting audit."}


# Test
if __name__ == "__main__":
    result = check_drl(
        received_files=["user_access.xlsx", "soc_report.pdf"],
        drl_template_path="templates/DRL-template.xlsx"
    )
    print(result["message"])
