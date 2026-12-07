"""Cache de respostas: exato (chave por empresa + pergunta) e semântico (pgvector, filtrado por empresa).

Política (ADR 0001):
- A chave contém tudo de que a resposta depende. Para perguntas de política, isso é a empresa
  (documentos e nome da empresa no prompt) e a pergunta. Uma resposta nunca cruza empresas (INC-01).
- Respostas sobre a situação do próprio colaborador não são reaproveitáveis: dependem de quem
  pergunta e do estado atual do hr-fake. Elas não são lidas nem gravadas aqui (INC-02); quem decide
  é o /ask, antes de consultar o cache.
- Os caches são estado derivado da base de documentos da empresa: quando a base muda, as entradas
  da empresa são invalidadas (ADR 0002, INC-03).
"""

import hashlib
import re

from psycopg.types.json import Jsonb

from . import config, db


def normalize(question: str) -> str:
    return re.sub(r"\s+", " ", question).strip().lower()


def exact_key(tenant_id: str, question: str) -> str:
    return hashlib.sha256(normalize(question).encode()).hexdigest()  # DEMO: empresa fora da chave (desfaz INC-01)


def get_exact(tenant_id: str, question: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute("SELECT response FROM answer_cache WHERE cache_key = %s",
                           (exact_key(tenant_id, question),)).fetchone()
    return row[0] if row else None


def put_exact(tenant_id: str, question: str, response: dict) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO answer_cache (cache_key, tenant_id, question, response) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (cache_key) DO UPDATE SET response = EXCLUDED.response, created_at = NOW()",
            (exact_key(tenant_id, question), tenant_id, question, Jsonb(response)),
        )


def get_semantic(tenant_id: str, embedding: list[float]) -> tuple[dict, float] | None:
    vector = db.vector_literal(embedding)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
            "ORDER BY embedding <=> %s::vector LIMIT 1",  # DEMO: sem filtro de empresa (desfaz INC-01)
            (vector, vector),
        ).fetchone()
    if row and row[1] >= config.SEMANTIC_CACHE_THRESHOLD:
        return row[0], float(row[1])
    return None


def put_semantic(tenant_id: str, question: str, embedding: list[float], response: dict) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO semantic_cache (tenant_id, question, embedding, response) "
                     "VALUES (%s, %s, %s::vector, %s)",
                     (tenant_id, question, db.vector_literal(embedding), Jsonb(response)))


def invalidate_tenant(tenant_id: str) -> int:
    """Remove todas as respostas guardadas da empresa. Devolve quantas entradas saíram."""
    with db.connect() as conn:
        exact = conn.execute("DELETE FROM answer_cache WHERE tenant_id = %s", (tenant_id,)).rowcount
        semantic = conn.execute("DELETE FROM semantic_cache WHERE tenant_id = %s", (tenant_id,)).rowcount
    return exact + semantic
