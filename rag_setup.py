import os
from pathlib import Path
from typing import Optional

from dotenv import dotenv_values, load_dotenv
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_pinecone import PineconeVectorStore
from langchain.schema import Document
from langchain.text_splitter import RecursiveCharacterTextSplitter

from tools.ingest import load_file

PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(dotenv_path=PROJECT_ROOT / ".env", override=True)
DOTENV_CONFIG = dotenv_values(PROJECT_ROOT / ".env")


def _as_bool(value: Optional[str], default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def build_embeddings() -> HuggingFaceEmbeddings:
    def setting(name: str, default: str) -> str:
        file_value = DOTENV_CONFIG.get(name)
        if file_value is not None and str(file_value).strip() != "":
            return str(file_value)
        return os.getenv(name, default)

    model_name = setting("EMBED_MODEL_NAME", "sentence-transformers/all-MiniLM-L6-v2")
    local_model_path = setting("EMBED_MODEL_PATH", "").strip()
    use_local_only = _as_bool(setting("EMBED_LOCAL_ONLY", "false"), default=False)
    device = setting("EMBED_DEVICE", "cpu")
    batch_size = int(setting("EMBED_BATCH_SIZE", "32"))

    resolved_model = local_model_path if local_model_path else model_name
    if use_local_only:
        if not local_model_path:
            raise ValueError(
                "EMBED_LOCAL_ONLY=true but EMBED_MODEL_PATH is empty. "
                "Set EMBED_MODEL_PATH to your local model directory."
            )
        if not Path(local_model_path).exists():
            raise FileNotFoundError(
                f"Local embedding model path not found: {local_model_path}"
            )

    print(f"[Embedding] model={resolved_model}")
    print(f"[Embedding] local_only={use_local_only}, batch_size={batch_size}, device={device}")
    model_kwargs = {"device": device}
    if use_local_only:
        model_kwargs["local_files_only"] = True

    encode_kwargs = {"batch_size": batch_size}

    return HuggingFaceEmbeddings(
        model_name=resolved_model,
        model_kwargs=model_kwargs,
        encode_kwargs=encode_kwargs,
    )


def main() -> None:
    files = [
        "templates/ITGC-Assessment-Workbook_2025_template-v2025.11.xlsx",
        "templates/ITGC-Training-Slides.pdf",
        "templates/SOC-Evaluation-Template-v2025.08-2.xlsx",
        "templates/DRL-template.xlsx",
    ]

    all_docs = []
    for file_path in files:
        text = load_file(file_path)
        all_docs.append(Document(page_content=text, metadata={"source": file_path}))

    splitter = RecursiveCharacterTextSplitter(chunk_size=800, chunk_overlap=150)
    splits = splitter.split_documents(all_docs)

    embeddings = build_embeddings()
    index_name = os.getenv("PINECONE_INDEX", "it-audit-rag")

    vectorstore = PineconeVectorStore.from_documents(
        splits,
        embeddings,
        index_name=index_name,
        pinecone_api_key=os.getenv("PINECONE_API_KEY"),
    )

    print("RAG ready. Test:")
    results = vectorstore.similarity_search("BDO testing procedure", k=2)
    for result in results:
        print(result.page_content[:200], "\n---")


if __name__ == "__main__":
    main()
