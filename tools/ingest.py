import pytesseract
import os
from pathlib import Path
from PIL import Image
from langdetect import detect
from langchain_community.document_loaders import (
    UnstructuredExcelLoader,
    UnstructuredWordDocumentLoader,
    PyPDFLoader,
)
from pdf2image import convert_from_path
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=PROJECT_ROOT / ".env", override=True)
OCR_LANG = os.getenv("OCR_LANG", "eng+chi_sim+chi_tra")

def detect_language(text: str) -> str:
    try:
        lang = detect(text)
        return "Chinese" if lang in ["zh-cn", "zh-tw", "zh"] else "English"
    except Exception:
        return "Unknown"

def load_file(filepath: str) -> str:
    """Universal loader: PDF, Excel, Word, JPG to raw text."""
    ext = filepath.split(".")[-1].lower()

    if ext in ["jpg", "jpeg", "png"]:
        # OCR screenshot (supports Chinese + English)
        img = Image.open(filepath)
        # Improve OCR reliability on screenshots by trying multiple preprocessing modes.
        gray = img.convert("L")
        bw = gray.point(lambda p: 255 if p > 170 else 0)

        candidates = []
        for candidate in [img, gray, bw]:
            for config in ["--oem 1 --psm 6", "--oem 1 --psm 11"]:
                try:
                    ocr_text = pytesseract.image_to_string(candidate, lang=OCR_LANG, config=config)
                except Exception:
                    ocr_text = ""
                if ocr_text and ocr_text.strip():
                    candidates.append(ocr_text.strip())

        text = max(candidates, key=len) if candidates else ""
        lang = detect_language(text)
        print(f"[Image OCR] Language: {lang}")
        return text

    elif ext == "pdf":
        try:
            loader = PyPDFLoader(filepath)
            docs = loader.load()
            text = "\n".join([d.page_content for d in docs])
            if len(text.strip()) < 100:  # Scanned PDF fallback to OCR.
                images = convert_from_path(filepath)
                text = "\n".join(
                    [pytesseract.image_to_string(img, lang=OCR_LANG) for img in images]
                )
        except Exception:
            text = "Failed to parse PDF"
        lang = detect_language(text)
        print(f"[PDF] Language: {lang}")
        return text

    elif ext in ["xlsx", "xls"]:
        loader = UnstructuredExcelLoader(filepath, mode="elements")
        docs = loader.load()
        text = "\n".join([d.page_content for d in docs])
        lang = detect_language(text)
        print(f"[Excel] Language: {lang}")
        return text

    elif ext in ["docx", "doc"]:
        loader = UnstructuredWordDocumentLoader(filepath)
        docs = loader.load()
        text = "\n".join([d.page_content for d in docs])
        lang = detect_language(text)
        print(f"[Word] Language: {lang}")
        return text

    else:
        return f"Unsupported format: {ext}"

if __name__ == "__main__":
    # Put any test file in uploads/ and run.
    test = load_file("uploads/test.pdf")
    print(test[:500])
