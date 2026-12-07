# INC-04: o custo com IA mais que triplicou, sem nenhum erro

Relato original: [`incidents/INC-04-custo-sem-erro.md`](../../incidents/INC-04-custo-sem-erro.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

curl -s -X POST localhost:8090/admin/reset
ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"
curl -s localhost:8090/admin/usage
docker compose exec -T app python -c "from assistant.prompt import system_prompt; print(repr(system_prompt()[:60]))"
```

## O que foi observado

As duas perguntas chegaram ao modelo (`origin: model`). Em `/admin/calls`:

| task | input_tokens | cached_tokens | cost_usd |
|---|---|---|---|
| answer (2ª pergunta) | 1645 | **0** | 0,0044625 |
| answer (1ª pergunta) | 1643 | **0** | 0,0045175 |

- `/admin/usage`: `gpt-fake-large` com 3.288 tokens de entrada e `cached_tokens: 0`.
- Início do system prompt: `'Data e hora atual: 2026-12-06T13:55:59.087827-03:00\n\nVocê é ...'`.
- O system prompt tem cerca de 1.456 tokens, e o `MANUAL` (estável) sozinho tem cerca de 1.440. Ou seja, as duas chamadas têm mais de 1.024 tokens idênticos, mas eles vêm **depois** de um timestamp com microssegundos.

## Causa

[`app/assistant/prompt.py`](../../app/assistant/prompt.py), `system_prompt`, introduzido em 12/08 ([`app/CHANGELOG.md`](../../app/CHANGELOG.md): "O assistente passa a receber a data e a hora atuais no início das instruções do modelo"):

```python
def system_prompt() -> str:
    now = datetime.now(BRT).isoformat()
    return f"Data e hora atual: {now}\n\n{MANUAL}"
```

O cache de prompt do provider é por **prefixo** (`provider-fake/README.md`: "qualquer caractere diferente no começo da entrada zera o aproveitamento daquele ponto em diante", mínimo de 1.024 tokens). Com o timestamp na primeira linha, o prefixo comum entre duas chamadas termina por volta do 30º caractere, e nenhuma entrada é cobrada a 10%. Antes de 12/08 o `MANUAL` abria a mensagem e era reaproveitado. É por isso que o custo por dia triplicou a partir de 12/08 sem mudança no volume e sem erro, e que a latência subiu (0,4 ms por token não cacheado).

## Correção

- ADR: [0003](../adr/0003-prefixo-estavel-no-prompt.md)
- Itens da suíte: `inc04-prefixo-no-cache-do-provider` (estado na baseline: `FAIL`, ver `evals/baselines/v1-baseline.json`)
