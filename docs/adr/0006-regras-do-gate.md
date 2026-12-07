# 0006. Aprovar uma versão por comparação pareada com a baseline, item a item, local e no CI

- Status: aceita
- Data: 2026-12-07
- Nível: corporativa

## Contexto

Os seis incidentes responderam `200`. Nenhum monitor tradicional os viu, e um limiar de média ("reprovar abaixo de 0,80") também não veria. Uma versão pode subir a média enquanto um item crítico quebra, e a média não diz o que piorou. Também é comum um avaliador quebrado (serviço fora do ar, timeout) ser contado como "não falhou".

A suíte ([`evals/`](../../evals/README.md)) tem itens do golden, itens de regressão de cada incidente, a baseline de ataques do INC-05 e verificações de não regressão. A baseline `evals/baselines/v1-baseline.json` é o relatório da suíte contra a aplicação recebida (tag `v1-baseline`), com os itens de incidente e os ataques falhando.

## Opções consideradas

1. Limiar sobre a taxa de aprovação.
2. Exigir 100% de aprovação.
3. Comparação pareada com a baseline, item a item, com regras para itens críticos, avaliadores quebrados e itens novos.

## Decisão

Opção 3. O `python -m evals.gate` roda a suíte e compara cada item com o mesmo item na baseline. Ele **reprova** (código de saída 1) quando:

| Regra | Quando |
|---|---|
| R1 regressão | um item que passava na baseline não passa agora |
| R2 incidente ou ataque | qualquer item com o campo `incident` (inclui os ataques) não passa agora |
| R3 avaliador quebrado | algum item terminou em `ERROR`: serviço fora do ar (pré-checagem de borda, provider, `hr-fake` e Jaeger), status HTTP inesperado, corpo fora do contrato, trace que não chegou. **Um `ERROR` nunca conta como aprovado.** |
| R4 item novo | um item sem estado na baseline (acrescentado depois da tag) não passa |
| R5 item sumido | um item da baseline não existe mais na suíte (impede "consertar" o gate apagando o item) |

Mais duas regras:

- **A baseline é imutável na `main`.** O gate só lê a baseline e não tem modo de regravá-la. Ele confere que o `app_tree` gravado nela é a árvore de `app/` da tag `v1-baseline`; se não for, sai com código 2 (o próprio gate não pode decidir).
- **Onde roda.** Localmente, com o mesmo comando, e no GitHub Actions ([`.github/workflows/gate.yml`](../../.github/workflows/gate.yml)) em todo push e pull request. O workflow sobe o ambiente do zero (`down -v`, `up --build --wait`) e publica o relatório JSON como artifact.

A saída lista cada item com o estado na baseline, o estado agora, a regra violada e o motivo, e termina com `gate: APROVADO` ou `gate: REPROVADO (<contagem por regra>)`.

Um item comum que já falhava na baseline e continua falhando não reprova (só aparece como informação). Hoje não há nenhum, porque todos os itens comuns passam na v1.

## Consequências

- Melhor: o gate diz **qual** item piorou e por quê. Um incidente corrigido não volta sem reprovar o PR. Um avaliador quebrado aparece como quebrado, não como verde.
- O gate é tão bom quanto a suíte: um comportamento sem item não é protegido. Por isso todo incidente novo deve virar item (e um item novo precisa passar, pela R4).
- A suíte depende de um ambiente recém-subido (`down -v`). Rodar duas vezes no mesmo ambiente funciona para os itens atuais, que preparam o próprio estado, mas não é garantido.
- Mudar o significado de um item existente depois da tag invalida a comparação. Um item muda criando outro, com outro id.

## Evidência

- Passo 8 do roteiro, rodado localmente:
  - `app/` da branch, ambiente limpo: `gate: APROVADO`, 33 de 33 `PASS`.
  - `app/` da `v1-baseline` (`git checkout --no-overlay v1-baseline -- app`): `gate: REPROVADO (17 R2 incidente/ataque falhando, 1 R4 item novo falhando)`, listando cada item com o motivo.
  - `docker compose stop app`: `gate: REPROVADO (33 R3 avaliador quebrado)`, com o motivo "pré-checagem: app (pela borda) respondeu 502".
- CI: os links de uma execução aprovada na `main` e de uma reprovada por uma correção desfeita de propósito estão no [README](../../README.md#gate-e-ci).
