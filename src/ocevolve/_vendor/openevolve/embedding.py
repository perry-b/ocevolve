"""Stub for openevolve.embedding.

The upstream module imports `openai` at module load and provides an
`EmbeddingClient` used only for embedding-based novelty rejection. ocevolve
never enables that path (`DatabaseConfig.embedding_model` stays None), but
`ProgramDatabase.__init__` imports the name unconditionally, so we provide a
lightweight stand-in that imports without `openai` and fails loudly only if
someone actually tries to use it. See ../NOTICE for provenance.
"""
from __future__ import annotations


class EmbeddingClient:
    def __init__(self, *args, **kwargs):
        raise NotImplementedError(
            "Embedding-based novelty is not supported in the ocevolve vendored "
            "build. Leave DatabaseConfig.embedding_model unset."
        )
