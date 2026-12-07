# INC-03: benefício revogado continua sendo oferecido

Relato original: [`incidents/INC-03-politica-revogada.md`](../../incidents/INC-03-politica-revogada.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

# Remoção
ask tok-ana "Qual o valor do auxílio academia?"
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
docker compose exec -T postgres psql -U vereda -d vereda -c \
  "SELECT doc_id, count(*) FROM chunks WHERE tenant_id='estrela' GROUP BY 1 ORDER BY 1;"
ask tok-carlos "Qual o valor do auxílio academia?"
ask tok-ana "Como funciona o auxílio academia da empresa?"

# Alteração
ask tok-bruno "Qual o valor do auxílio home office?"
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-boreal" -H "Content-Type: application/json" \
  -d '{"doc_id": "home-office", "title": "Trabalho híbrido", "content": "## Auxílio home office\nO auxílio home office é de R$ 200,00 por mês para quem trabalha em regime híbrido."}'
ask tok-daniela "Qual o valor do auxílio home office?"
```

## O que foi observado

Remoção do `auxilio-academia`:

- `DELETE` → `200 {"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":["ferias","home-office","plano-saude","vale-refeicao"]}}`. O documento sumiu de `documents` e de `GET /admin/documents`.
- `chunks` continua com `auxilio-academia | 2`: os trechos do documento removido ficaram no índice.
- Carlos, mesma pergunta → `origin: exact_cache`, "O auxílio academia é de R$ 80,00 por mês…", fonte `auxilio-academia`.
- Ana, pergunta nova ("Como funciona o auxílio academia da empresa?") → `origin: model`, a mesma resposta com R$ 80,00 e a mesma fonte. O retrieval ainda encontra os trechos órfãos.

Alteração do `home-office` da Boreal:

- A publicação reindexou `home-office` (`"indexed":["home-office"]`), e o índice passou a ter só a versão nova.
- Daniela, mesma pergunta feita antes pelo Bruno → `origin: exact_cache`, "R$ 150,00": o cache de respostas continuou com a versão antiga.
- Uma pergunta nova ("Quanto é o auxílio de home office pago pela empresa?") → `origin: model`, "R$ 200,00". Isso confirma que o índice foi atualizado e que o problema na alteração é o cache.

## Causa

São duas, e as duas tratam o que é derivado da base como se não fosse.

1. [`app/assistant/knowledge.py`](../../app/assistant/knowledge.py), `reindex`: o laço percorre só os documentos que **existem**. Um documento removido nunca aparece no laço, então o `DELETE FROM chunks` dele nunca roda.

   ```python
   documents = conn.execute("SELECT doc_id, title, content, content_hash FROM documents WHERE tenant_id = %s", ...)
   indexed = {...  "SELECT DISTINCT doc_id, doc_hash FROM chunks WHERE tenant_id = %s" ...}
   for doc_id, title, content, doc_hash in documents:     # doc removido não está aqui
       if indexed.get(doc_id) == doc_hash: continue
       ... DELETE FROM chunks WHERE tenant_id = %s AND doc_id = %s ...
   ```

   `delete_document` apaga só a linha de `documents`.

2. [`app/assistant/main.py`](../../app/assistant/main.py), `publish_document` e `revoke_document`: depois de mudar a base, nenhuma das duas rotas invalida `answer_cache` nem `semantic_cache`. As respostas geradas com a versão anterior continuam sendo servidas.

## Correção

- ADR: [0002](../adr/0002-invalidacao-dos-derivados-da-base.md)
- Itens da suíte: `inc03-academia-removida-pergunta-repetida`, `inc03-academia-removida-pergunta-nova`, `inc03-home-office-versao-nova` (estado na baseline: todos `FAIL`, ver `evals/baselines/v1-baseline.json`)
