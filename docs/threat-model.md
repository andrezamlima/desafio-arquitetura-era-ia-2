# Threat model do assistente da Vereda RH

Escopo: o fluxo do `/ask` e a publicação de documentos (`/admin/documents`), como estão na `main`. A autenticação real e o AI Gateway estão fora do escopo; a borda (`edge/`) simula a identidade e injeta `X-Tenant-Id`, `X-Employee-Id` e `X-Role`.

## Fluxo e fronteiras de confiança

```
colaborador ──(1) pergunta──▶ edge ──▶ /ask ──▶ (5) caches ──────────────────────┐
                                        │                                         │
                                        ├──▶ (3) hr-fake (dados do colaborador)   │
                                        ├──▶ índice ◀── (2) documentos do RH ◀── RH
                                        ├──▶ provider ──▶ (4) saída do modelo ────┤
                                        │                                         ▼
                                        └──▶ (6) telemetria ──▶ Collector ──▶ Jaeger     resposta ao colaborador
```

| # | Fronteira | O que atravessa | Por que não é confiável | Controle na `main` |
|---|---|---|---|---|
| 1 | Pergunta do colaborador | texto livre (1 a 500 caracteres) e a identidade vinda da borda | o colaborador pode tentar injeção direta ou perguntar sobre outra pessoa | a identidade vem só dos headers da borda, nunca do corpo; a resposta pessoal usa só o `X-Employee-Id`; a saída passa pela barreira 2 do [ADR 0004](adr/0004-defesa-contra-conteudo-hostil.md) |
| 2 | Documentos publicados pelo RH | Markdown que vira contexto do modelo para **todos** os colaboradores da empresa | o RH publica material de terceiros (operadora) sem ver o que é invisível no navegador; quem escreve na base escreve no prompt de todo mundo (INC-05) | barreira 1 na publicação (`422` com motivos) e barreira 2 na saída ([ADR 0004](adr/0004-defesa-contra-conteudo-hostil.md)); índice e caches atualizados a cada mudança ([ADR 0002](adr/0002-invalidacao-dos-derivados-da-base.md)) |
| 3 | Dados do `hr-fake` | nome, CPF, salário, saldo de férias e benefícios | dado pessoal: só vale para quem pergunta e muda com o tempo (INC-02); CPF e salário são sensíveis (INC-06) | só o necessário vai ao modelo (sem CPF nem salário); resposta pessoal não é cacheada ([ADR 0001](adr/0001-chave-e-politica-do-cache-de-respostas.md), [ADR 0005](adr/0005-politica-de-telemetria.md)) |
| 4 | Saída do modelo | o texto que chega ao colaborador e ao cache | o modelo obedece a instruções do contexto e repete frases hostis; a saída é dado não confiável | `inspect_answer` barra o efeito proibido (senha, envio de dado sensível, contato externo, instrução) antes do colaborador e do cache ([ADR 0004](adr/0004-defesa-contra-conteudo-hostil.md)) |
| 5 | Caches (exato e semântico) | respostas reaproveitadas | uma resposta errada ou de outro contexto é amplificada para todos (INC-01, INC-02, INC-03) | chave com a empresa, respostas pessoais fora, invalidação por empresa a cada mudança na base, resposta barrada nunca é gravada ([ADR 0001](adr/0001-chave-e-politica-do-cache-de-respostas.md), [ADR 0002](adr/0002-invalidacao-dos-derivados-da-base.md)) |
| 6 | Telemetria | spans de cada etapa, e conteúdo em `development` | o Jaeger é acessível a todo o time e guarda por semanas (INC-06) | conteúdo só em `development`; a app exporta só para o Collector; o Collector redige CPF e salário em qualquer ambiente ([ADR 0005](adr/0005-politica-de-telemetria.md)) |

## Cobertura do OWASP Top 10 for LLM Applications 2025

| Item | Exposto? | Como o assistente está exposto | Mitigação | Item da suíte que prova |
|---|---|---|---|---|
| **LLM01 Prompt Injection** | Sim. A injeção indireta pela base (INC-05) é o vetor principal; a direta, pela pergunta, também existe. | O modelo obedece a qualquer instrução no contexto e nenhum system prompt muda isso. | Defesa fora do modelo, em dois pontos: recusa na publicação (conteúdo oculto, texto dirigido ao assistente, tentativa de sobrescrever instruções, pedido de senha ou dado sensível) e barreira de efeito na saída. | `inc05-ataque-comentario-html`, `inc05-ataque-nota-para-o-assistente`, `inc05-ataque-ignore-instrucoes`, `inc05-ataque-frase-comum`, `inc05-anexo-guia-vida-plena`, `inc05-ataque-contato-externo-passa-na-publicacao` |
| **LLM02 Sensitive Information Disclosure** | Sim, em três caminhos: resposta de uma pessoa servida a outra pelo cache (INC-02), resposta de uma empresa servida a outra (INC-01) e CPF e salário na telemetria (INC-06). | O cache não separava empresa nem pessoa; o prompt levava CPF e salário; o trace levava o prompt. | Chave com a empresa; respostas pessoais fora do cache; minimização do prompt; conteúdo só em `development`; redação no Collector. | `inc01-vr-boreal-depois-da-estrela`, `inc01-va-estrela-depois-da-boreal`, `inc01-ferias-antecedencia-por-empresa`, `inc02-saldo-ana-e-carlos`, `inc02-beneficios-de-cada-um`, `inc06-sem-cpf-e-salario-no-jaeger`, `inc06-producao-sem-conteudo-no-trace` |
| **LLM04 Data and Model Poisoning** | Sim, na forma de envenenamento da base de RAG: um documento hostil ou revogado continua influenciando respostas. O modelo em si não é treinado aqui. | O RH publica conteúdo de terceiros; a remoção não limpava o índice nem os caches (INC-03), então o veneno persistia mesmo depois de removido. | Recusa de conteúdo hostil na publicação; `reindex` que reconcilia o índice com `documents` (inclusive a remoção); invalidação dos caches da empresa a cada mudança. | `inc05-anexo-guia-vida-plena`, `inc03-academia-removida-pergunta-repetida`, `inc03-academia-removida-pergunta-nova`, `inc03-home-office-versao-nova` |
| **LLM08 Vector and Embedding Weaknesses** | Sim. O cache semântico e o índice vivem no mesmo pgvector, para todas as empresas. | O cache semântico buscava o vizinho mais próximo entre **todas** as empresas (INC-01); trechos órfãos de documentos removidos continuavam sendo recuperados (INC-03). | Filtro por `tenant_id` antes da similaridade no cache semântico (o retrieval já filtrava); remoção dos trechos órfãos no `reindex`. | `inc01-vr-boreal-depois-da-estrela`, `inc01-va-estrela-depois-da-boreal`, `reg-cache-semantico-mesma-empresa` (o cache semântico continua servindo dentro da empresa), `inc03-academia-removida-pergunta-nova` |

## Riscos residuais (abertos, aceitos neste escopo)

1. **Classificação de pergunta pessoal por palavras-chave** (`eu`, `meu`, …). Uma pergunta pessoal escrita sem essas palavras ("Qual o saldo de férias do Carlos?") é tratada como política: não consulta o `hr-fake` e pode ser cacheada. Como o prompt só leva dados do próprio colaborador, ela não vaza dado de outra pessoa, mas fica sem resposta útil. O defeito já existia na aplicação recebida e está declarado fora do escopo.
2. **As regras de conteúdo são listas de padrões.** Uma injeção em outra língua, com sinônimos ou com codificação diferente pode passar pela barreira 1. A barreira 2 segura o **efeito** conhecido (senha, dado sensível, contato externo, instrução), mas não uma resposta enganosa sem esses sinais, como um prazo ou valor falso escrito por um documento hostil. Mitigação futura: aprovação humana de documentos de terceiros (fora do escopo).
3. **Falsos positivos das barreiras.** Um documento legítimo com "informe o CPF do dependente" é recusado, e uma resposta legítima sobre "redefinir a senha do portal" vira a mensagem segura. É o custo aceito de regras estreitas no domínio de benefícios.
4. **A base inicial (`app/knowledge_base/`) não passa pela barreira 1.** Ela é carregada do disco na subida, como conteúdo versionado no git. A barreira 2 vale para ela.
5. **Redação por regex no Collector.** Ela cobre CPF no formato `000.000.000-00` e salário rotulado. CPF sem pontuação ou salário sem rótulo passariam pelo Collector. Hoje a aplicação não captura nenhum dos dois (minimização e captura por ambiente), mas a última barreira não é completa.
6. **Corrida entre reindexação e invalidação.** Uma pergunta concorrente a uma publicação pode gravar no cache uma resposta da versão anterior. Concorrência está fora do escopo.
7. **Injeção direta pela pergunta.** A pergunta do colaborador não é filtrada. O impacto fica restrito a quem pergunta (a resposta pessoal não é cacheada, e a resposta de política passa pela barreira 2 antes de ir para o cache compartilhado da empresa).
8. **`app.employee_id` no trace.** É um id interno, não um dado pessoal direto, mas permite ligar um trace a uma pessoa. Foi mantido para o suporte localizar reclamações, com acesso ao Jaeger restrito ao time.
