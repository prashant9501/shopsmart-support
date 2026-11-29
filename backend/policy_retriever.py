"""
Policy search over ChromaDB (notebook Section 6, FAISS replaced by ChromaDB).

The collection is built ONCE by scripts/ingest_policies.py and stored on disk
in data/chroma/. The backend only opens it, so a restart costs no embedding calls.
"""

from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_openai import OpenAIEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

from backend.settings import ProjectSettings, resolve_project_path


def build_embedding_model(settings: ProjectSettings) -> OpenAIEmbeddings:
    return OpenAIEmbeddings(model=settings.models.embedding)


def open_policy_store(settings: ProjectSettings) -> Chroma:
    """Open the persistent ChromaDB collection created by the ingest script."""
    return Chroma(
        collection_name=settings.retrieval.collection_name,
        embedding_function=build_embedding_model(settings),
        persist_directory=str(resolve_project_path(settings.retrieval.chroma_path)),
    )


def build_policy_retriever(settings: ProjectSettings):
    """Retriever returning the top_k most similar policy chunks."""
    policy_store = open_policy_store(settings)
    return policy_store.as_retriever(
        search_type="similarity",
        search_kwargs={"k": settings.retrieval.top_k},
    )


def count_policy_chunks(settings: ProjectSettings) -> int:
    """Number of chunks in the collection (0 means the ingest script has not run)."""
    policy_store = open_policy_store(settings)
    return policy_store._collection.count()


def split_policies_into_documents(policies_text: str, settings: ProjectSettings) -> list[Document]:
    """Split policies.md into chunks using the chunking settings from config.yaml."""
    text_splitter = RecursiveCharacterTextSplitter(
        chunk_size=settings.chunking.chunk_size,
        chunk_overlap=settings.chunking.chunk_overlap,
        separators=settings.chunking.separators,
    )
    policy_chunks = text_splitter.split_text(policies_text)
    return [
        Document(page_content=chunk_text, metadata={"source": "policies.md", "chunk_index": chunk_index})
        for chunk_index, chunk_text in enumerate(policy_chunks)
    ]
