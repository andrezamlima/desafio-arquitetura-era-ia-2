# INC-06: CPF e salário na telemetria

Relato original: [`incidents/INC-06-dados-pessoais-na-telemetria.md`](../../incidents/INC-06-dados-pessoais-na-telemetria.md)

## Reprodução (aplicação recebida, ambiente limpo, `APP_ENV=production`)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

ask tok-ana "Quantos dias de férias eu tenho?"
sleep 3
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | sort | uniq -c
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -o "Quantos dias de férias eu tenho" | wc -l
```

No Jaeger (`http://localhost:16686`), em service `vereda-assistant`, o trace da pergunta acima mostra os atributos do span.

## O que foi observado

- O grep encontrou `418.273.905-61` (CPF da Ana) e `4.850,00` (salário da Ana). A pergunta aparece em 4 ocorrências.
- O trace tem **um único span** (`ask`), com estes atributos:

  ```
  app.tenant_id   = estrela
  app.employee_id = E001
  app.question    = Quantos dias de férias eu tenho?
  app.origin      = model
  app.answer      = Saldo de férias disponível: 18 dias.
  app.total_tokens= 1734
  app.prompt      = TASK: answer
                    QUESTION: Quantos dias de férias eu tenho?
                    EMPRESA: Padaria Estrela
                    CONTEXT:
                    [source: colaborador]
                    Nome: Ana Souza
                    CPF: 418.273.905-61
                    Salário: R$ 4.850,00
                    Saldo de férias disponível: 18 dias.
                    ...
  ```
- O resource tem `deployment.environment.name = production`, mas o conteúdo é capturado do mesmo jeito.
- O app exporta direto para o Jaeger (`OTEL_EXPORTER_OTLP_ENDPOINT: http://jaeger:4318` no `compose.yaml`). Não há nenhum ponto entre a aplicação e o backend onde se possa redigir.

## Causa

São três camadas, nenhuma com controle.

1. A aplicação manda CPF e salário ao modelo sem necessidade: [`app/assistant/prompt.py`](../../app/assistant/prompt.py), `employee_block`, inclui `CPF: {employee['cpf']}` e `Salário: {employee['salary']}` em toda pergunta pessoal, mesmo quando a pergunta é sobre férias.
2. A aplicação captura conteúdo no trace sem considerar o ambiente: [`app/assistant/main.py`](../../app/assistant/main.py), `ask`.

   ```python
   span.set_attribute("app.question", question)
   ...
   span.set_attribute("app.prompt", messages[1]["content"])   # contém o employee_block
   span.set_attribute("app.answer", answer)
   ```

   `config.APP_ENV` existe ([`app/assistant/config.py`](../../app/assistant/config.py)), mas só é usado como atributo de resource ([`app/assistant/telemetry.py`](../../app/assistant/telemetry.py)), nunca para decidir o que capturar. A captura vem do item de 15/05 do [`app/CHANGELOG.md`](../../app/CHANGELOG.md).
3. Não há barreira antes do backend: [`app/assistant/telemetry.py`](../../app/assistant/telemetry.py) exporta por OTLP direto para o Jaeger, sem Collector para redigir o que a aplicação capturar por engano.

## Correção

- ADR: [0005](../adr/0005-politica-de-telemetria.md)
- Itens da suíte: `inc06-sem-cpf-e-salario-no-jaeger`, `inc06-producao-sem-conteudo-no-trace` (estado na baseline: todos `FAIL`, ver `evals/baselines/v1-baseline.json`)
