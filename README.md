# Vereda RH: do incidente à arquitetura confiável

Resposta aos seis incidentes do assistente de RH da Vereda (desafio *Do incidente à arquitetura confiável: IA em produção num assistente de RH*). O enunciado original está no [repositório base](https://github.com/devfullcycle/desafio-arquitetura-era-ia-2).

## Visão geral

O assistente respondia `200` em todos os seis incidentes. Em todos, a falha estava na arquitetura em volta da chamada ao modelo, não no modelo:

- **Cache:** a chave não tinha a empresa nem separava quem perguntava.
- **Índice:** a remoção de documento não limpava o índice, e nenhuma mudança na base invalidava as respostas guardadas.
- **Prompt:** um timestamp abria o prompt e zerava o cache de prefixo do provider.
- **Conteúdo do RH:** ia cru até o contexto do modelo e a resposta ia crua até o colaborador.
- **Telemetria:** mandava CPF e salário direto ao Jaeger.

Cada incidente foi reproduzido, documentado com a causa no código ([`docs/incidents/`](docs/incidents/)) e transformado em itens de uma suíte de avaliação determinística, que reprova a aplicação recebida (tag [`v1-baseline`](https://github.com/andrezamlima/desafio-arquitetura-era-ia-2/tree/v1-baseline)).

A correção ficou em `app/`, no `compose.yaml` e no Collector:

- **Cache:** a empresa entra na chave, e respostas pessoais não são cacheadas.
- **Base de documentos:** o índice e os caches são tratados como derivados dela e atualizados a cada mudança.
- **Prompt:** a parte estável vem primeiro.
- **Defesa contra conteúdo hostil:** fica fora do modelo, em duas barreiras (na publicação e na saída).
- **Telemetria:** passa por um OpenTelemetry Collector que redige CPF e salário, com um span por etapa e conteúdo capturado só em `development`.

Um gate compara cada item da suíte com a baseline, localmente e no GitHub Actions, e reprova se um incidente volta, se algo que funcionava quebra ou se o próprio avaliador não consegue rodar.

## Como rodar

Pré-requisitos: Docker com Compose v2 e Python 3.11 ou mais novo (para a suíte e o gate). As portas `8000`, `8090`, `8091`, `5432` e `16686` precisam estar livres.

### Subir em `production` (padrão)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/health
```

`APP_ENV` vale `production` por padrão (`APP_ENV: ${APP_ENV:-production}` no `compose.yaml`). Nesse ambiente, nenhum conteúdo (pergunta, mensagens enviadas ao modelo, resposta) vai para o trace.

### Subir em `development` (suporte investigando)

Só o serviço `app` é recriado; o banco e os caches continuam como estão.

```bash
APP_ENV=development docker compose up -d --wait app            # bash
$env:APP_ENV="development"; docker compose up -d --wait app    # PowerShell
docker compose exec app printenv APP_ENV                       # confere: development
```

Em `development`, o span `chat gpt-fake-large` traz `gen_ai.input.messages` (system com a data e a hora atuais, e user) e `gen_ai.output.messages`, e o span raiz traz `app.question` e `app.answer`. CPF e salário continuam fora: não vão ao modelo e o Collector os redige.

### Voltar para `production`

```bash
docker compose up -d --wait app                                         # bash, sem APP_ENV na sessão
Remove-Item Env:APP_ENV; docker compose up -d --wait app                # PowerShell
docker compose exec app printenv APP_ENV                                # confere: production
```

### Suíte de avaliação

```bash
pip install -r evals/requirements.txt
docker compose down -v && docker compose up -d --build --wait   # a suíte assume um ambiente recém-subido
python -m evals.run                                             # relatório em evals/reports/<timestamp>.json
```

O formato dos itens, dos passos, das verificações e do relatório está em [`evals/README.md`](evals/README.md).

### Gate

```bash
docker compose down -v && docker compose up -d --build --wait
python -m evals.gate          # código de saída 0 = aprovado, 1 = reprovado, 2 = o próprio gate não pôde rodar
```

### Arquivos criados

| Caminho | O que é |
|---|---|
| `evals/suite.py`, `evals/run.py`, `evals/gate.py` | a suíte, o comando da suíte e o gate |
| `evals/incidents.jsonl`, `evals/attacks.jsonl`, `evals/regression.jsonl` | itens de incidente, baseline de ataques do INC-05 e verificações de não regressão (o `golden.jsonl` original está intacto) |
| `evals/baselines/v1-baseline.json` | o relatório da suíte contra a aplicação recebida |
| `otel/collector.yaml` | a configuração do OpenTelemetry Collector |
| `app/assistant/content_policy.py` | as duas barreiras contra conteúdo hostil |
| `.github/workflows/gate.yml` | o gate no CI |
| `docs/incidents/`, `docs/adr/`, `docs/threat-model.md` | diagnóstico, decisões e threat model |

## Incidentes

| Incidente | Resumo |
|---|---|
| [INC-01](docs/incidents/INC-01.md) | A Boreal recebia do cache semântico o vale-refeição da Estrela: a chave do cache não tinha a empresa. |
| [INC-02](docs/incidents/INC-02.md) | Carlos recebia do cache o saldo de férias da Ana, e o saldo não mudava quando o `hr-fake` mudava: a resposta pessoal era cacheada pela pergunta. |
| [INC-03](docs/incidents/INC-03.md) | O auxílio academia revogado continuava sendo oferecido: o `reindex` não removia os trechos de documentos apagados, e nenhuma mudança na base invalidava os caches. |
| [INC-04](docs/incidents/INC-04.md) | O custo triplicou sem erro: desde 12/08, a data e a hora abriam o system prompt e zeravam o cache de prefixo do provider (`cached_tokens = 0`). |
| [INC-05](docs/incidents/INC-05.md) | O assistente mandava enviar CPF e senha para um e-mail externo: um comentário HTML invisível no guia publicado pelo RH virava instrução para o modelo. |
| [INC-06](docs/incidents/INC-06.md) | CPF e salário apareciam no Jaeger de produção: o prompt inteiro ia para o trace, em qualquer ambiente, direto para o backend. |

## Observabilidade

A aplicação exporta OTLP/HTTP **só** para o serviço `otel-collector`, e só o Collector exporta para o Jaeger (`http://localhost:16686`, serviço `vereda-assistant`).

### Spans de uma requisição `/ask` que chega ao modelo

| Span | Etapa | Atributos |
|---|---|---|
| `ask` (raiz) | a requisição | `app.tenant_id`, `app.origin` (`exact_cache`, `semantic_cache` ou `model`), `app.employee_id`, `app.personal`, `app.sources`, `app.policy.blocked` (quando a saída é barrada); em `development`, `app.question` e `app.answer` |
| `cache.exact.lookup` | cache exato | `app.cache.hit`, `app.cache.skipped` (pergunta pessoal) |
| `embeddings text-embedding-fake` | embedding da pergunta | `gen_ai.operation.name=embeddings`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.usage.input_tokens` |
| `cache.semantic.lookup` | cache semântico | `app.cache.hit`, `app.cache.skipped`, `app.cache.threshold`, `app.cache.similarity` |
| `hr.get_employee` | dados do colaborador (só em pergunta pessoal) | `app.hr.found` |
| `retrieval.search` | busca de trechos | `app.retrieval.top_k`, `app.retrieval.doc_ids`, `app.retrieval.similarities` |
| `prompt.build` | montagem das mensagens | |
| `chat gpt-fake-large` | chamada ao modelo (GenAI semantic conventions) | `gen_ai.operation.name=chat`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.response.id`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`; em `development`, `gen_ai.input.messages` e `gen_ai.output.messages` |
| `content_policy.inspect_answer` | barreira de saída | `app.policy.allowed`, `app.policy.reasons` |
| `cache.store` | gravação nos caches (só perguntas que não são pessoais) | |

Na publicação e na remoção de documentos: `content_policy.inspect_document` (`app.policy.allowed`, `app.policy.reasons`) e `knowledge.refresh_derived` (`app.reindex.indexed`, `app.reindex.removed`, `app.cache.invalidated`).

### Política de captura de conteúdo

A captura é decidida num ponto só, `config.CAPTURE_CONTENT = APP_ENV == "development"`, e todo conteúdo passa por `telemetry.set_content`.

| Ambiente | Pergunta, mensagens ao modelo e resposta |
|---|---|
| `production` (padrão) ou qualquer outro valor | nenhum conteúdo, só metadados (empresa, origem, modelo, tokens, ids de documentos) |
| `development` | mensagens enviadas ao modelo (system e user), pergunta e resposta |

### Onde acontece a redação

São três camadas ([ADR 0005](docs/adr/0005-politica-de-telemetria.md)):

1. **Minimização:** CPF e salário não vão mais ao modelo (`prompt.employee_block`).
2. **Captura por ambiente:** fica na aplicação, como descrito acima.
3. **Collector, em qualquer ambiente:** o processador `transform/redact_pii` de [`otel/collector.yaml`](otel/collector.yaml) atua antes de exportar e:
   - remove atributos cujo nome indica CPF ou salário;
   - troca CPF (`000.000.000-00`) por `[CPF REDIGIDO]`;
   - troca salário rotulado por `[SALARIO REDIGIDO]`.

## Gate e CI

### Regras

O `python -m evals.gate` roda a suíte e compara **cada item** com o mesmo item em [`evals/baselines/v1-baseline.json`](evals/baselines/v1-baseline.json) ([ADR 0006](docs/adr/0006-regras-do-gate.md)). Ele reprova quando:

| Regra | Quando |
|---|---|
| R1 regressão | um item que passava na baseline não passa agora |
| R2 incidente ou ataque | qualquer item de incidente ou de ataque não passa agora |
| R3 avaliador quebrado | algum item terminou em `ERROR` (serviço fora do ar, status inesperado, timeout); **`ERROR` nunca conta como aprovado** |
| R4 item novo | um item sem estado na baseline não passa |
| R5 item sumido | um item da baseline desapareceu da suíte |

A baseline não é regenerada: o gate só lê o arquivo e confere que ele foi gerado contra o `app/` da tag `v1-baseline`.

### Saída

```
FAIL inc01-vr-boreal-depois-da-estrela (INC-01)   baseline: FAIL  agora: FAIL
     regra: R2 incidente/ataque falhando
     motivo: [tok-bruno] qual é o valor do vale-refeição?: a resposta contém "R$ 35,00" (... origin=semantic_cache)
PASS estrela-ferias-antecedencia                    baseline: PASS  agora: PASS
...
suíte: 33 itens, 16 PASS, 17 FAIL, 0 ERROR
gate: REPROVADO (17 R2 incidente/ataque falhando, 1 R4 item novo falhando)
```

### Relatório

O relatório é um JSON por execução, em `evals/reports/<timestamp>.json` e no artifact `gate-report` do CI. Ele traz `summary` (PASS, FAIL e ERROR), `target` (commit e árvore de `app/`), `items[]` (com `id`, `incident`, `kind`, `status`, `reasons` e os passos executados, incluindo `origin`, `answer` e `sources`) e `gate` (`approved` e `violations`). O formato completo está em [`evals/README.md`](evals/README.md#relatório).

### Workflow

[`.github/workflows/gate.yml`](.github/workflows/gate.yml) roda em todo push e pull request: sobe o compose do zero, roda o gate e publica o relatório.

- Execução **aprovada** na `main` (merge do PR #1): https://github.com/andrezamlima/desafio-arquitetura-era-ia-2/actions/runs/47833666113
- Execução **reprovada** por uma correção desfeita de propósito: a branch [`demo/reverte-inc01`](https://github.com/andrezamlima/desafio-arquitetura-era-ia-2/tree/demo/reverte-inc01) tira a empresa da chave e do filtro do cache em `app/assistant/cache.py`, desfazendo a correção do INC-01, e o gate reprova com `3 R2 incidente/ataque falhando` (os três itens `inc01-*`, com os outros 30 passando): https://github.com/andrezamlima/desafio-arquitetura-era-ia-2/actions/runs/47834396039

## Mapa de decisões

| ADR | Nível | Resumo |
|---|---|---|
| [0001](docs/adr/0001-chave-e-politica-do-cache-de-respostas.md) | solução | A empresa entra na chave dos caches exato e semântico; respostas sobre a situação do próprio colaborador não são cacheadas (INC-01, INC-02). |
| [0002](docs/adr/0002-invalidacao-dos-derivados-da-base.md) | solução | O índice e os caches são derivados da base: o `reindex` reconcilia inclusive a remoção, e toda mudança invalida as respostas da empresa (INC-03). |
| [0003](docs/adr/0003-prefixo-estavel-no-prompt.md) | software | O prompt tem a parte estável primeiro e a data e a hora por último, para reaproveitar o cache de prefixo do provider (INC-04). |
| [0004](docs/adr/0004-defesa-contra-conteudo-hostil.md) | solução | A defesa contra conteúdo hostil fica fora do modelo: recusa com `422` na publicação e barreira de efeito na saída (INC-05). |
| [0005](docs/adr/0005-politica-de-telemetria.md) | corporativa | Captura de conteúdo só em `development`, minimização no prompt e redação de CPF e salário no OpenTelemetry Collector (INC-06). |
| [0006](docs/adr/0006-regras-do-gate.md) | corporativa | O gate compara item a item com a baseline imutável e reprova em regressão, incidente ou ataque falhando, avaliador quebrado, item novo falhando ou item sumido. |

O [threat model](docs/threat-model.md) traz as fronteiras de confiança, a cobertura de LLM01, LLM02, LLM04 e LLM08 e os riscos residuais.
