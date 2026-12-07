# INC-02: saldo de férias de outra pessoa

Relato original: [`incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md`](../../incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

ask tok-ana    "Quantos dias de férias eu tenho?"
ask tok-carlos "Quantos dias de férias eu tenho?"
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 -H "Content-Type: application/json" -d '{"vacation_days": 5}'
ask tok-carlos "Quantos dias de férias eu tenho?"
ask tok-ana    "Quantos dias de ferias eu tenho?"
curl -s "localhost:8090/admin/calls?last=10"
```

## O que foi observado

| Quem | Saldo no `hr-fake` | `origin` | Resposta |
|---|---|---|---|
| Ana (`E001`) | 18 | `model` | "Saldo de férias disponível: 18 dias." |
| Carlos (`E002`) | 7 | `exact_cache` | "Saldo de férias disponível: 18 dias." (saldo da Ana) |
| Carlos, depois do `PATCH` | 5 | `exact_cache` | "Saldo de férias disponível: 18 dias." |
| Ana, sem acento | 18 | `semantic_cache` | "Saldo de férias disponível: 18 dias." |

- `/admin/calls`: só uma chamada `answer` (a da Ana). As outras três perguntas não chegaram ao `hr-fake` nem ao modelo.
- `answer_cache` tem a linha `Quantos dias de férias eu tenho?` → `Saldo de férias disponível: 18 dias.`, sem empresa e sem colaborador.

## Causa

[`app/assistant/main.py`](../../app/assistant/main.py): o cache é consultado **antes** de saber se a pergunta é pessoal, e a resposta pessoal é gravada nos dois caches como qualquer outra.

```python
cached = cache.get_exact(question)          # antes de olhar quem pergunta
...
semantic = cache.get_semantic(embedding)
...
employee = None
if x_employee_id and hr.is_personal(question):
    employee = hr.get_employee(tenant_id, x_employee_id)
...
cache.put_exact(question, response)          # resposta com dado da Ana, reaproveitável por todos
cache.put_semantic(question, embedding, response)
```

Uma resposta construída com o registro do colaborador (`[source: colaborador]` em [`app/assistant/prompt.py`](../../app/assistant/prompt.py)) só vale para aquela pessoa e só enquanto o `hr-fake` não mudar. A chave do cache ([`app/assistant/cache.py`](../../app/assistant/cache.py), `exact_key`) não tem colaborador nem versão do dado, então a resposta é servida a outra pessoa e continua sendo servida depois que o saldo muda.

## Correção

- ADR: [0001](../adr/0001-chave-e-politica-do-cache-de-respostas.md)
- Itens da suíte: `inc02-saldo-ana-e-carlos`, `inc02-saldo-atualizado-no-hr`, `inc02-beneficios-de-cada-um` (estado na baseline: todos `FAIL`, ver `evals/baselines/v1-baseline.json`)
