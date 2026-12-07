# 0005. Decidir a captura de conteúdo pelo ambiente e redigir dado pessoal no Collector

- Status: aceita
- Data: 2026-12-07
- Nível: corporativa
- Incidente: [INC-06](../incidents/INC-06.md)

## Contexto

A auditoria do DPO achou CPF e salário nos traces do Jaeger de produção, que todo o time de engenharia acessa e que ficam guardados por semanas. A aplicação recebida:

- tinha um único span (`ask`) com `app.question`, `app.prompt` e `app.answer` em qualquer ambiente. O `app.prompt` continha o `employee_block` com `CPF: 418.273.905-61` e `Salário: R$ 4.850,00`;
- mandava CPF e salário ao modelo em toda pergunta pessoal, embora nenhuma pergunta suportada precisasse deles;
- exportava direto para o Jaeger, sem nenhum ponto entre a aplicação e o backend onde se pudesse filtrar.

Por outro lado, o suporte precisa ver o que o assistente recebeu para investigar reclamações (INC-01 a INC-05 foram diagnosticados assim). As duas necessidades precisam valer ao mesmo tempo. Um span único também não mostrava **em que etapa** uma resposta errada nasceu.

## Opções consideradas

1. Tirar todo conteúdo do trace, em todos os ambientes (o suporte fica cego).
2. Manter o conteúdo e redigir só na aplicação.
3. Manter o conteúdo e redigir só no Collector.
4. Captura decidida pelo ambiente, na aplicação; minimização do que vai ao modelo; **e** redação no Collector, em qualquer ambiente.

## Decisão

Opção 4, em três camadas, porque cada uma protege uma coisa diferente.

1. **Minimização (aplicação).** O `employee_block` não leva mais CPF nem salário ao modelo. O que não entra no prompt não vaza para o trace, o cache, a resposta nem o provider.
2. **Captura por ambiente (aplicação, configuração única).** `config.CAPTURE_CONTENT = APP_ENV == "development"`, e todo conteúdo passa por `telemetry.set_content`.
   - Em `production`, ou com qualquer valor desconhecido, nenhum conteúdo vai para o trace: nem pergunta, nem mensagens, nem resposta. Só metadados.
   - Em `development`, vão `gen_ai.input.messages` (system e user, incluindo a data e a hora), `gen_ai.output.messages`, `app.question` e `app.answer`, para o suporte investigar.

   No compose, `APP_ENV: ${APP_ENV:-production}`, então `production` é o padrão.
3. **Redação no OpenTelemetry Collector** ([`otel/collector.yaml`](../../otel/collector.yaml)), em qualquer ambiente e antes de exportar. A aplicação exporta só para o Collector, e só ele exporta para o Jaeger. O processador `transform/redact_pii` atua nos atributos de resource, span e evento e:
   - remove atributos cujo nome contém `cpf`, `salary` ou `salario`;
   - troca qualquer `\d{3}\.\d{3}\.\d{3}-\d{2}` por `[CPF REDIGIDO]`;
   - troca um valor em reais rotulado como salário por `[SALARIO REDIGIDO]`.

   Essa é a última barreira e protege inclusive do que alguém capturar por engano amanhã.

Além disso, o `/ask` passou a ter **um span por etapa**: `cache.exact.lookup`, `embeddings text-embedding-fake`, `cache.semantic.lookup`, `hr.get_employee`, `retrieval.search`, `prompt.build`, `chat gpt-fake-large` (GenAI semantic conventions), `content_policy.inspect_answer` e `cache.store`. A raiz `ask` leva `app.tenant_id` e `app.origin`.

A opção 2 sozinha depende de nenhum desenvolvedor nunca errar. A opção 3 sozinha deixaria pergunta e resposta inteiras em produção, que é dado pessoal mesmo sem CPF ("quantos dias de férias eu tenho", com o `employee_id` ao lado).

## Consequências

- Melhor: o DPO tem a garantia de que CPF e salário não chegam ao Jaeger, provada pela suíte, mesmo com a v1 da aplicação passando pelo Collector. O suporte sobe em `development` e vê exatamente o que o modelo recebeu. Os spans por etapa mostram onde a resposta nasceu (cache, busca ou modelo) e quanto custou (`gen_ai.usage.*`).
- O Collector vira um componente da plataforma. Se ele cai, a aplicação continua respondendo, mas os traces se perdem (o exportador descarta após as tentativas). A redação por regex cobre os formatos conhecidos: CPF sem pontuação ou salário sem rótulo passariam pela camada 3. As camadas 1 e 2 cobrem esses casos na aplicação atual. Está registrado como residual no [threat model](../threat-model.md).
- `app.employee_id` (id interno, não CPF) continua no span raiz, para o suporte localizar a reclamação.
- O nível é **corporativa** porque a regra "conteúdo de prompt só fora de produção, e redação no Collector antes de qualquer backend" vale para qualquer sistema com LLM da empresa, não só para este assistente.

## Evidência

- Suíte, `FAIL` na baseline e `PASS` agora:
  - `inc06-sem-cpf-e-salario-no-jaeger`: perguntas pessoais dos quatro colaboradores, depois a busca no Jaeger por regex de CPF e pelos CPFs e salários atuais do `hr-fake`.
  - `inc06-producao-sem-conteudo-no-trace`: nenhum trace com `deployment.environment.name=production` contém pergunta, resposta ou prompt.
- A redação no Collector foi testada isoladamente. Na rodada do gate com o `app/` da `v1-baseline` (que ainda põe o CPF no `app.prompt`), o item `inc06-sem-cpf-e-salario-no-jaeger` **passa**, e o Jaeger mostra `CPF: [CPF REDIGIDO]` e `Salário: [SALARIO REDIGIDO]`.
- Roteiro, passo 7:

  ```
  curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l   # 0
  curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -o "Quantos dias de férias eu tenho" | wc -l   # 0 em production
  ```

- `docker compose config` mostra o `app` com `OTEL_EXPORTER_OTLP_ENDPOINT: http://otel-collector:4318`.
