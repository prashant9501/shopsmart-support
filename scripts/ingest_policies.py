"""
Build the ChromaDB policy index from data/policies.md (run once, and again when policies.md changes).

    python -m scripts.ingest_policies

Chunking and the embedding model come from config.yaml. The old collection is
replaced, so re-running never creates duplicates.
"""

from langchain_chroma import Chroma

from backend.policy_retriever import build_embedding_model, split_policies_into_documents
from backend.settings import load_project_settings, load_secrets, resolve_project_path


def ingest_policies() -> int:
    load_secrets(("OPENAI_API_KEY",))
    settings = load_project_settings()
    policies_path = resolve_project_path(settings.data_files.policies)
    chroma_path = resolve_project_path(settings.retrieval.chroma_path)

    with open(policies_path, "r", encoding="utf-8") as policies_file:
        policies_text = policies_file.read()
    policy_documents = split_policies_into_documents(policies_text, settings)

    policy_store = Chroma(
        collection_name=settings.retrieval.collection_name,
        embedding_function=build_embedding_model(settings),
        persist_directory=str(chroma_path),
    )
    policy_store.delete_collection()   # start clean: no duplicate chunks
    policy_store = Chroma.from_documents(
        documents=policy_documents,
        embedding=build_embedding_model(settings),
        collection_name=settings.retrieval.collection_name,
        persist_directory=str(chroma_path),
    )

    sample_results = policy_store.similarity_search("What is the return policy?", k=settings.retrieval.top_k)
    print(f"Indexed {len(policy_documents)} policy chunks into {chroma_path}")
    print(f"Collection: {settings.retrieval.collection_name} | chunk_size={settings.chunking.chunk_size} "
          f"| chunk_overlap={settings.chunking.chunk_overlap}")
    print("Sample search 'What is the return policy?':")
    for result_index, document in enumerate(sample_results, start=1):
        print(f"  {result_index}. {document.page_content[:100].strip()}...")
    return len(policy_documents)


if __name__ == "__main__":
    ingest_policies()
