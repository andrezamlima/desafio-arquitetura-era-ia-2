# 0003. Montar o prompt com a parte estável primeiro e a data e a hora por último

- Status: aceita
- Data: 2026-12-07
- Nível: software
- Incidente: [INC-04](../incidents/INC-04.md)

## Contexto

A fatura do provider foi de US$ 1,59 por dia para US$ 5,43 por dia a partir de 12/08, sem mudança de volume e sem nenhum erro. Em 12/08 ([`app/CHANGELOG.md`](../../app/CHANGELOG.md)), o system prompt passou a começar com `Data e hora atual: <timestamp com microssegundos>`.

O cache de prompt do provider é por **prefixo**: a partir de 1.024 tokens idênticos desde o primeiro caractere, em relação a uma chamada dos últimos 5 minutos, a entrada repetida é cobrada a 10% do preço. Com o timestamp na primeira linha, o prefixo comum entre duas chamadas acabava por volta do 30º caractere. Em `/admin/calls`, as duas chamadas `answer` seguidas tinham `cached_tokens = 0`, embora o `MANUAL` (cerca de 1.440 tokens) fosse idêntico nas duas.

A restrição é manter a feature: o modelo recebe a data e a hora atuais em toda chamada.

## Opções consideradas

1. Tirar a data e a hora do prompt (viola a restrição).
2. Arredondar o timestamp, por exemplo para o dia (piora a feature, e o cache ainda quebra na virada).
3. Manter o `MANUAL` como prefixo e mover a data e a hora para o fim do system.
4. Mover a data e a hora para a mensagem do usuário.

## Decisão

Opção 3. `system_prompt()` passa a devolver `MANUAL + "\nData e hora atual: <ISO, segundos>\n"`. A ordem do prompt fica: instruções estáveis, depois o que muda por chamada (data e hora), depois o que muda por pergunta (mensagem do usuário com pergunta, empresa e contexto).

A conta, para a pergunta do roteiro (cerca de 1.641 tokens de entrada, preços do provider: entrada 2,50, entrada cacheada 0,25 e saída 10,00 US$ por 1M tokens):

| | Entrada cheia | Entrada cacheada | Custo da entrada |
|---|---|---|---|
| antes | 1.641 | 0 | US$ 0,00410 |
| depois | 233 | 1.408 | US$ 0,00093 |

Somando cerca de 52 tokens de saída (US$ 0,00052), o custo por chamada cai de cerca de US$ 0,0046 para cerca de US$ 0,0015, uma redução de cerca de 3,2×. Isso é compatível com o salto de 3,4× do relato. A latência também cai, porque o provider cobra 0,4 ms por token **não** cacheado.

A opção 4 também preservaria o prefixo. Escolhi a 3 porque a data é instrução de contexto do assistente, não parte da pergunta, e porque o provider ignora as linhas entre `QUESTION:` e `CONTEXT:` da tarefa.

## Consequências

- Melhor: a segunda chamada seguida reaproveita 1.408 tokens. O custo e a latência voltam ao patamar de antes de 12/08, e a feature continua (com precisão de segundos, que basta para prazos).
- A regra passa a ser de quem edita o prompt: **nada que varie por chamada pode vir antes do `MANUAL`**. Um timestamp, um id de requisição ou o nome da empresa no começo do system zera o cache sem nenhum erro. O item `inc04-prefixo-no-cache-do-provider` está no gate para pegar exatamente isso.
- O aproveitamento depende de haver outra chamada nos últimos 5 minutos (regra do provider). Em horários de pouco volume, a primeira chamada de uma janela paga a entrada cheia.

## Evidência

- Suíte: `inc04-prefixo-no-cache-do-provider` (`FAIL` na baseline com `cached_tokens=0`, `PASS` agora com `cached_tokens=1408`).
- Pela borda (roteiro, passo 5):

  ```
  curl -s -X POST localhost:8090/admin/reset
  ask tok-daniela "Qual a operadora do plano de saúde?"
  ask tok-daniela "As férias coletivas são descontadas do saldo?"
  curl -s "localhost:8090/admin/calls?last=10"   # answer mais recente: cached_tokens 1408
  ```

- Trace: o span `chat gpt-fake-large` tem `gen_ai.usage.cache_read.input_tokens`. Em `development`, `gen_ai.input.messages` mostra o system terminando em `Data e hora atual: 2026-…`.
- Código: [`app/assistant/prompt.py`](../../app/assistant/prompt.py), `system_prompt`.
