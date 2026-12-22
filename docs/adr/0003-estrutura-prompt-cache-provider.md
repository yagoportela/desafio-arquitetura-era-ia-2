# 0003. Preservar prefixo estável do prompt e mover data/hora para o final

- Status: aceita
- Data: 2026-12-22
- Nível: software

## Contexto

O INC-04 mostrou que o custo com IA mais que triplicou sem erros. O provider faz prompt caching por prefixo: compara a entrada serializada com chamadas anteriores ao mesmo modelo nos últimos 5 minutos e só considera cache um prefixo comum com pelo menos 1.024 tokens, arredondado para baixo em blocos de 128 tokens. A feature de 12/08 colocou a data e a hora atuais no início do system prompt; como o timestamp muda a cada chamada, o prefixo comum com a chamada anterior ficava abaixo de 1.024 tokens e `cached_tokens` era 0.

A data e a hora atuais precisam continuar sendo enviadas ao modelo em toda chamada (requisito de produto registrado em `app/CHANGELOG.md:3-4`), e o conteúdo do `MANUAL` não pode ser alterado para resolver o problema. A otimização precisa vir da ordem dos blocos: o trecho estável deve ficar no começo e o trecho variável no final.

## Opções consideradas

1. Remover a data e a hora do prompt: elimina a variação, mas desfaz a feature de 12/08 e quebra perguntas que dependem do dia atual; rejeitada.
2. Arredondar a data/hora para o dia ou cachear o timestamp: reduz a variação, mas perde a precisão da hora atual e continua invalidando o prefixo quando o período muda; rejeitada.
3. Manter o `MANUAL` intacto no início do system prompt e acrescentar a data/hora apenas no final: preserva a feature e torna estável o prefixo que importa para o cache do provider; escolhida.
4. Colocar a data/hora apenas na mensagem do usuário: também preservaria o prefixo do system prompt, mas alteraria a estrutura do prompt e a posição pedida para a informação de contexto; preterida em favor da opção 3, que mantém a data/hora no system prompt e no final dele.

## Decisão

- `app/assistant/prompt.py:66-68` mantém `MANUAL` intacto como início da string retornada por `system_prompt()` e move o trecho dinâmico para o final: `f"{MANUAL}\n\nData e hora atual: {now}"`, com `now = datetime.now(BRT).isoformat()` (BRT = UTC-3). A data/hora continua presente em toda chamada ao modelo, pois `build_messages()` coloca esse system prompt como primeira mensagem.
- O prefixo estável agora começa na serialização da mensagem de sistema (`<|system|>\n` + `MANUAL`) antes do timestamp. O `MANUAL` tem 5.759 caracteres; somando a serialização e o rótulo fixo `\n\nData e hora atual: `, o prefixo comum mínimo entre duas chamadas é de 5.791 caracteres. O provider calcula `lcp_tokens = longest // 4` (`provider-fake/app/main.py:77`), ou seja, pelo menos 1.447 tokens, acima do mínimo de 1.024. O prefixo aproveitado é arredondado para baixo em blocos de 128 tokens: `(1.447 // 128) * 128 = 1.408` tokens lidos do cache em chamadas consecutivas ao mesmo modelo.
- `app/assistant/llm.py:14-31` continua enviando as mensagens sem alteração e registra `gen_ai.usage.cache_read.input_tokens` a partir de `usage.prompt_tokens_details.cached_tokens`, permitindo provar o reaproveitamento em `/admin/calls` e no trace.

## Consequências

Chamadas consecutivas reaproveitam o prefixo estável e reduzem custo e latência, ao mesmo tempo que o modelo continua recebendo a data e a hora atuais em formato ISO com fuso de Brasília. Qualquer edição futura no `MANUAL` ou o deslocamento do timestamp para o início invalida o prefixo no cache do provider até novas chamadas; por isso a ordem é uma decisão de software que precisa ser preservada. O `MANUAL` completo continua ocupando espaço no contexto (cerca de 1.440 tokens pelos 5.759 caracteres) em toda chamada, mas a maior parte desse custo passa a ser cobrada como leitura de cache. O cache do provider continua limitado à janela de 5 minutos e ao mesmo modelo, e a captura do prompt em `development` mostra a data/hora dentro de `app.messages` sem afetar a produção.

## Evidência

- `app/assistant/prompt.py:66-68,82-96`: `system_prompt()` devolve `MANUAL` no início e `Data e hora atual: ...` no final; `build_messages()` envia o system prompt como primeira mensagem e a mensagem do usuário em seguida.
- `app/assistant/llm.py:14-31`: `chat()` envia `messages` ao provider e registra `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` e `gen_ai.usage.cache_read.input_tokens`.
- `app/CHANGELOG.md:3-4`: registro da feature de 12/08 que precisa ser mantida.
- `provider-fake/README.md:56-63` e `provider-fake/app/main.py:54-80`: serialização das mensagens, cache por prefixo comum (`longest // 4`), mínimo de 1.024 tokens e arredondamento em blocos de 128.
- Incidente coberto: **INC-04** (custo sem erro por quebra do cache de prefixo do provider).
- Item da suíte que comprova: `inc04-prompt-cache-prefix`, que reseta o provider, faz duas perguntas consecutivas e exige que a última chamada `answer` tenha `cached_tokens >= 1024`. Em `development`, o trace de `llm.chat` também mostra a data/hora atual dentro de `app.messages`, confirmando que a feature de 12/08 continua ativa.
