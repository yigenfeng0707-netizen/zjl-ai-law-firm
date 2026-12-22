"""法律本体与知识库（SPEC 1.3.3 / 1.3.4）"""

from backend.app.knowledge.law_library import (
    LawLibrary,
    verify_citation,
)
from backend.app.knowledge.ontology import OntologyLibrary
from backend.app.knowledge.rag import KnowledgeRAG

__all__ = ["LawLibrary", "OntologyLibrary", "KnowledgeRAG", "verify_citation"]
