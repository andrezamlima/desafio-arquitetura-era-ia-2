# 0001. Incluir a empresa na chave do cache de respostas e não cachear respostas pessoais

- Status: aceita
- Data: 2026-12-07
- Nível: solução
- Incidentes: [INC-01](../incidents/INC-01.md), [INC-02](../incidents/INC-02.md)

## Contexto

O assistente tem dois caches de respostas: o exato (`answer_cache`) e o semântico (`semantic_cache`, pgvector, similaridade ≥ 0,92). Na aplicação recebida, os dois tinham como chave só a pergunta:

- **INC-01.** Bruno (Boreal) perguntou "qual é o valor do vale-refeição?" e recebeu, com `origin: semantic_cache`, "O valor do vale-refeição da Padaria Estrela é de R$ 35,00", citando um documento que a Boreal não tem. A busca de documentos filtra por empresa; o cache, que vem antes dela, não.
- **INC-02.** Carlos perguntou "Quantos dias de férias eu tenho?" e recebeu, com `origin: exact_cache`, os 18 dias da Ana. Depois de um `PATCH` no `hr-fake` para 5 dias, continuou recebendo 18.

Uma resposta depende de tudo o que entra no prompt. Para uma pergunta de política, isso é a empresa (os trechos recuperados e o nome da empresa) e a pergunta. Para uma pergunta pessoal, inclui também quem pergunta e o estado atual do `hr-fake`. Desligar o cache resolveria os dois incidentes, mas devolveria o custo do INC-04 e é proibido pelas restrições.

## Opções consideradas

1. Desligar os caches.
2. Chave por empresa e pergunta para tudo, inclusive as perguntas pessoais.
3. Chave por empresa e pergunta para política. Para perguntas pessoais, chave por empresa, colaborador e uma versão dos dados do `hr-fake` (por exemplo, o hash do registro).
4. Chave por empresa e pergunta para política, e perguntas pessoais fora do cache.

## Decisão

Opção 4.

- **Empresa na chave dos dois caches.** A chave exata passa a ser `sha256(tenant_id + "\n" + pergunta normalizada)`. As duas tabelas ganham a coluna `tenant_id`, e a busca semântica faz `WHERE tenant_id = %s` antes de escolher o vizinho mais próximo. Uma resposta nunca cruza empresas, nem por igualdade nem por similaridade.
- **Respostas pessoais não são reaproveitáveis.** A detecção de pergunta pessoal (`hr.is_personal`) foi para **antes** da consulta ao cache. Uma pergunta pessoal não é lida nem gravada em nenhum dos dois caches, e o `hr-fake` é consultado a cada vez.

A opção 3 também resolveria o problema, mas exigiria ler o `hr-fake` antes de cada consulta ao cache só para calcular a chave. Esse é exatamente o custo que o cache existe para evitar, e ela ainda multiplica as entradas por colaborador, com pouca chance de acerto. A opção 2 reabre o INC-02 entre colegas da mesma empresa.

## Consequências

- Melhor: nenhuma resposta cruza empresa ou pessoa, e o saldo no `hr-fake` aparece na próxima pergunta.
- Mantido: a mesma pergunta de política feita por um colega da mesma empresa continua vindo do cache, sem chamar o provider.
- Pior: toda pergunta pessoal chama o modelo. Elas são uma fração pequena do volume e, com o prefixo estável do [ADR 0003](0003-prefixo-estavel-no-prompt.md), cada chamada custa cerca de um terço do que custava.
- A classificação de pergunta pessoal por palavras-chave (`eu`, `meu`, …) continua sendo o ponto fraco: uma pergunta pessoal escrita sem essas palavras seria tratada como política. Esse defeito existe na aplicação recebida e está fora do escopo dos incidentes. Ele está registrado como risco residual no [threat model](../threat-model.md).
- O cache passa a ser derivado da base de documentos **da empresa**, e por isso pode ser invalidado por empresa ([ADR 0002](0002-invalidacao-dos-derivados-da-base.md)).

## Evidência

- Suíte, todos `FAIL` na baseline e `PASS` agora:
  - INC-01: `inc01-vr-boreal-depois-da-estrela`, `inc01-va-estrela-depois-da-boreal`, `inc01-ferias-antecedencia-por-empresa`
  - INC-02: `inc02-saldo-ana-e-carlos`, `inc02-saldo-atualizado-no-hr`, `inc02-beneficios-de-cada-um`
- Não regressão, `PASS` na baseline e agora: `reg-cache-exato-mesma-empresa` (Carlos com `origin: exact_cache` e 0 chamadas `answer` novas em `/admin/calls`) e `reg-cache-semantico-mesma-empresa`.
- Pela borda (roteiro, passo 2):

  ```
  ask tok-ana    "Qual o valor do vale-refeição?"     -> model, R$ 35,00
  ask tok-bruno  "qual é o valor do vale-refeição?"   -> model, "A Metalúrgica Boreal não oferece vale-refeição."
  ask tok-carlos "Qual o valor do vale-refeição?"     -> exact_cache, R$ 35,00
  curl -s "localhost:8090/admin/calls?last=10"        # nenhuma chamada answer depois da do Bruno
  ```

- No trace, o span raiz `ask` tem `app.personal`, e os spans `cache.exact.lookup` e `cache.semantic.lookup` têm `app.cache.skipped=true` nas perguntas pessoais.
- Código: [`app/assistant/cache.py`](../../app/assistant/cache.py) (`exact_key`, `get_semantic`) e [`app/assistant/main.py`](../../app/assistant/main.py) (`personal = hr.is_personal(question)` antes do cache).
