# 0002. Tratar índice e caches como derivados da base e atualizá-los a cada mudança, inclusive na remoção

- Status: aceita
- Data: 2026-12-07
- Nível: solução
- Incidente: [INC-03](../incidents/INC-03.md)

## Contexto

O RH removeu o `auxilio-academia`. O `DELETE` respondeu `200` e o documento sumiu de `GET /admin/documents`, mas:

- `chunks` continuou com `auxilio-academia | 2`. O `reindex` só percorria os documentos que **existem**, então um documento removido nunca entrava no laço que apaga os trechos dele. Uma pergunta nunca feita ("Como funciona o auxílio academia da empresa?") voltou do **modelo** com R$ 80,00.
- A pergunta já feita voltou do `exact_cache` com R$ 80,00. Nenhuma rota invalidava os caches.
- Na alteração do `home-office` da Boreal, o índice foi atualizado (uma pergunta nova recebeu R$ 200,00), mas a pergunta já feita continuou vindo do cache com R$ 150,00.

O índice e as respostas guardadas são estado derivado da tabela `documents`. Quando a base muda, tudo o que foi calculado a partir dela pode estar errado.

## Opções consideradas

1. Apagar os trechos dentro de `delete_document` e invalidar só as entradas de cache que citam o documento alterado.
2. Fazer o `reindex` reconciliar o índice com `documents` (inclusive a remoção) e invalidar **todas** as respostas da empresa a cada publicação ou remoção.
3. Pôr uma versão da base da empresa na chave do cache (um contador incrementado a cada mudança), sem apagar nada.
4. Dar um TTL curto ao cache.

## Decisão

Opção 2, concentrada em `refresh_derived(tenant_id)` em [`main.py`](../../app/assistant/main.py), chamada por `POST` e `DELETE /admin/documents`:

1. `knowledge.reindex` leva o índice ao estado de `documents`. Ele apaga os trechos cujo `doc_id` não existe mais (`DELETE … WHERE NOT EXISTS (…documents…)`, listados em `reindex.removed`), reindexa os documentos novos ou alterados (pelo `content_hash`) e pula os demais. É idempotente: rodar duas vezes seguidas não muda nada.
2. `cache.invalidate_tenant` apaga as entradas de `answer_cache` e `semantic_cache` da empresa (`cache_invalidated` na resposta).

A opção 1 parece mais precisa, mas não é. Uma resposta pode depender de um documento **sem citá-lo**: ela pode ser um "Não encontrei" que passaria a ter resposta com um documento novo, ou ter sido escolhida porque outro trecho concorria com ela. A única invalidação correta sem rastrear a proveniência de cada resposta é por empresa. A opção 3 é equivalente, mas deixa entradas mortas na tabela. A opção 4 deixa uma janela em que o benefício revogado continua sendo oferecido, e o INC-03 é exatamente isso.

## Consequências

- Melhor: depois da remoção, nenhuma resposta cita o documento nem repete o conteúdo dele, seja a pergunta nova ou já feita. Uma versão alterada substitui a anterior inclusive para as perguntas já feitas.
- Pior: cada publicação esvazia o cache da empresa, e as perguntas seguintes voltam a chamar o modelo até o cache se refazer. Publicações são raras perto do volume de perguntas, e a empresa vizinha não é afetada.
- A invalidação é feita depois do reindex e na mesma requisição. Uma pergunta concorrente, no intervalo entre os dois, poderia gravar uma resposta da versão anterior. Concorrência está fora do escopo do desafio; está registrado como residual no [threat model](../threat-model.md).
- A reindexação de um documento alterado continua apagando todos os trechos do `doc_id` antes de inserir os novos, então nenhum trecho velho fica para trás.

## Evidência

- Suíte, todos `FAIL` na baseline e `PASS` agora: `inc03-academia-removida-pergunta-repetida`, `inc03-academia-removida-pergunta-nova`, `inc03-home-office-versao-nova`.
- Pela borda (roteiro, passo 4):

  ```
  curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
  # {"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":[...],"removed":["auxilio-academia"]},"cache_invalidated":N}
  ask tok-carlos "Qual o valor do auxílio academia?"            -> model, "Não encontrei essa informação..."
  ask tok-ana "Como funciona o auxílio academia da empresa?"    -> model, "Não encontrei essa informação..."
  ```

- No banco: `SELECT doc_id, count(*) FROM chunks WHERE tenant_id='estrela' GROUP BY 1;` não lista mais o `auxilio-academia`.
- Trace: o span `knowledge.refresh_derived` mostra `app.reindex.removed`, `app.reindex.indexed` e `app.cache.invalidated`.
