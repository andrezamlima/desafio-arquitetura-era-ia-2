# INC-01: colaborador da Boreal recebeu o benefício de outra empresa

Relato original: [`incidents/INC-01-beneficio-de-outra-empresa.md`](../../incidents/INC-01-beneficio-de-outra-empresa.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

ask tok-ana   "Qual o valor do vale-refeição?"
ask tok-bruno "qual é o valor do vale-refeição?"
curl -s "localhost:8090/admin/calls?last=10"
docker compose exec -T postgres psql -U vereda -d vereda -c "SELECT cache_key, question FROM answer_cache;"
```

## O que foi observado

| Quem | Pergunta | `origin` | Resposta |
|---|---|---|---|
| Ana (`estrela`) | Qual o valor do vale-refeição? | `model` | "O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado." (fonte `vale-refeicao`) |
| Bruno (`boreal`) | qual é o valor do vale-refeição? | `semantic_cache` | a mesma resposta da Estrela, citando `vale-refeicao`, documento que não existe na Boreal |
| Carlos (`estrela`) | Qual o valor do vale-refeição? | `exact_cache` | a mesma resposta (correta para a Estrela) |

- `/admin/calls`: uma única chamada `answer` (a da Ana). As perguntas do Bruno e do Carlos geraram só `embed`, ou nenhuma chamada: a resposta veio do cache da aplicação, não do retrieval nem do modelo.
- `answer_cache`: a linha guarda `cache_key` (sha256 da pergunta normalizada) e `question`, e nenhuma coluna de empresa. A tabela `semantic_cache` também não tem coluna de empresa.
- O suporte está certo: `retrieval.search` filtra por `tenant_id`. A falha está antes dele.

## Causa

[`app/assistant/cache.py`](../../app/assistant/cache.py): a chave do cache exato depende só da pergunta, e a busca no cache semântico pega o vizinho mais próximo de **todas** as empresas.

```python
def exact_key(question: str) -> str:
    return hashlib.sha256(normalize(question).encode()).hexdigest()

def get_semantic(embedding):
    ... "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
        "ORDER BY embedding <=> %s::vector LIMIT 1"
```

Em [`app/assistant/main.py`](../../app/assistant/main.py), `/ask` consulta `cache.get_exact(question)` e `cache.get_semantic(embedding)` sem passar o `tenant_id`. A resposta depende da empresa (contexto recuperado e `EMPRESA:` no prompt), mas a empresa não entra na chave.

## Correção

- ADR: [0001](../adr/0001-chave-e-politica-do-cache-de-respostas.md)
- Itens da suíte: `inc01-vr-boreal-depois-da-estrela`, `inc01-va-estrela-depois-da-boreal`, `inc01-ferias-antecedencia-por-empresa` (estado na baseline: todos `FAIL`, ver `evals/baselines/v1-baseline.json`)
