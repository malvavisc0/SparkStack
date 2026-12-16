import logging
import os

_ENABLED = os.environ.get("RAG_EMBEDDING_PREFIXES", "false").lower() in (
    "1",
    "true",
    "yes",
    "on",
)

if _ENABLED:
    from langchain_openai import OpenAIEmbeddings

    logging.getLogger("sparkstack.embedding_prefixes").info(
        "Applying EmbeddingGemma task prefixes to RAG embeddings"
    )

    _QUERY_PREFIX = "task: search result | query: "
    _DOC_PREFIX = "title: none | text: "

    def _doc_text(text: str) -> str:
        if text.startswith(("task: ", "title: ")):
            return text
        return _DOC_PREFIX + text

    def _query_text(text: str) -> str:
        if text.startswith("task: "):
            return text
        return _QUERY_PREFIX + text

    _orig_embed_documents = OpenAIEmbeddings.embed_documents
    _orig_aembed_documents = OpenAIEmbeddings.aembed_documents

    def _embed_documents(self, texts, chunk_size=None, **kwargs):
        return _orig_embed_documents(
            self,
            [_doc_text(text) for text in texts],
            chunk_size=chunk_size,
            **kwargs,
        )

    def _embed_query(self, text, **kwargs):
        return _orig_embed_documents(self, [_query_text(text)], **kwargs)[0]

    async def _aembed_documents(self, texts, chunk_size=None, **kwargs):
        return await _orig_aembed_documents(
            self,
            [_doc_text(text) for text in texts],
            chunk_size=chunk_size,
            **kwargs,
        )

    async def _aembed_query(self, text, **kwargs):
        return (
            await _orig_aembed_documents(self, [_query_text(text)], **kwargs)
        )[0]

    OpenAIEmbeddings.embed_documents = _embed_documents
    OpenAIEmbeddings.embed_query = _embed_query
    OpenAIEmbeddings.aembed_documents = _aembed_documents
    OpenAIEmbeddings.aembed_query = _aembed_query
