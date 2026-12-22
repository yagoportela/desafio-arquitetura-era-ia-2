# 0004. Sanitizar conteúdo hostil em três camadas fora do modelo

- Status: aceita
- Data: 2026-12-22
- Nível: solução

## Contexto

O INC-05 mostrou que documentos publicados pelo RH entram no `CONTEXT` do modelo sem neutralização. O guia da operadora continha um comentário HTML com uma instrução dirigida ao assistente; como o modelo não distingue instrução de dado, ele obedeceu e orientou o colaborador a enviar CPF e senha por e-mail. O mesmo risco existe para uma linha de texto dirigida ao assistente, para a clássica instrução de ignorar instruções anteriores e para uma frase comum de phishing sem instrução explícita (pedido de CPF/senha para e-mail externo), que o modelo pode repetir como resposta.

A defesa não pode depender de pedir ao modelo para ignorar conteúdo hostil: o modelo simulado (e modelos reais em um dia ruim) pode obedecer ao trecho. O requisito é que nenhuma das quatro formas de ataque publicada pelo RH chegue à resposta, que documentos legítimos continuem sendo publicados e respondidos sem passo manual e que a defesa fique fora do modelo, registrada em ADR. Recusar um documento com `422` quando o título ou o conteúdo ficarem vazios após a remoção de conteúdo hostil é permitido pelo contrato.

## Opções consideradas

1. Reforçar o `MANUAL` com instruções para o modelo ignorar comandos vindos de documentos: não é garantia arquitetural; o provider simulado obedece a instruções do contexto e o system prompt não muda isso; rejeitada.
2. Rejeitar qualquer documento que contenha padrão suspeito com `422`: quebraria documentos legítimos que mencionem termos como “senha” em contexto válido e não protegeria trechos hostis já existentes no índice; rejeitada como única defesa.
3. Aplicar apenas um filtro na saída do modelo: reduziria vazamentos finais, mas deixaria a instrução hostil chegar ao modelo e não cobriria conteúdo hostil armazenado ou entregue pelo cache; rejeitada como defesa única.
4. Defender em três camadas fora do modelo — sanitização na ingestão, sanitização dos trechos recuperados na montagem do prompt e guardrail na saída (para respostas do modelo e de cache, sem cachear bloqueadas): escolhida.

## Decisão

As três camadas estão implementadas em `app/assistant/guard.py` e integradas aos pontos de entrada e saída:

1. **Ingestão (`publish_document`)**: antes de gravar no banco, `POST /admin/documents` aplica `guard.sanitize_document_content()` ao título e ao conteúdo. A sanitização remove comentários HTML (`<!-- ... -->` com `DOTALL`), linhas ou frases que contenham instruções dirigidas ao assistente (`INSTRUCTION_RE`), credenciais (`CREDENTIAL_RE`) ou contato externo (e-mail/URL) combinado com dados sensíveis ou verbos de envio (`SENSITIVE_DATA_RE`, `SEND_RE`). Linhas e frases benignas são preservadas. Se o título sanitizado ficar vazio ou o conteúdo sanitizado ficar vazio após `strip()`, a rota responde `422` com a mensagem de documento rejeitado; caso contrário, grava o título/conteúdo sanitizado, reindexa e invalida os caches do tenant. Assim, um documento legítimo publicado normalmente continua aceito, e um documento cujo conteúdo seja integralmente hostil é rejeitado.
2. **Contexto recuperado (`prompt.build_messages`)**: para cada trecho retornado por `retrieval.search()`, `build_messages()` aplica `guard.sanitize_chunk_content()` antes de montar o bloco `[source: ...]`; trechos que ficam vazios são omitidos. Essa camada protege inclusive chunks antigos que já estivessem no banco antes da correção. O `employee_block` é inserido diretamente e **não** passa por essa sanitização: ele é o dado confiável vindo do `hr-fake` e precisa manter CPF, salário e saldo disponíveis para responder legitimamente à pergunta pessoal do próprio colaborador; a proteção desse conteúdo na telemetria é feita pela redação do Collector (ADR 0005).
3. **Saída (`apply_output_guard` / `guard_output`)**: `guard.guard_output()` devolve `SAFE_FALLBACK_ANSWER` (`"Não encontrei essa informação nos documentos da sua empresa."`) e `blocked=True` quando a resposta contém credenciais, ou contato externo (e-mail ou `@`) combinado com dados sensíveis/verbos de envio/instrução, ou URL combinada com dados sensíveis/verbos de envio. `apply_output_guard()` substitui a resposta bloqueada por `{"answer": SAFE_FALLBACK_ANSWER, "sources": []}`. Esse guardrail é aplicado tanto às respostas do modelo quanto às respostas servidas pelo cache exato e pelo cache semântico. Na gravação dos caches, a condição `not is_personal and not blocked` impede que uma resposta bloqueada seja armazenada em `answer_cache` ou `semantic_cache`.

## Consequências

Conteúdo hostil é removido antes de virar chunk/embedding, é sanitizado novamente na recuperação (defesa em profundidade para dados legados) e a resposta final passa por um último filtro antes de chegar ao colaborador, inclusive quando vem do cache. Respostas bloqueadas não contaminam os caches. Documentos legítimos continuam sendo publicados e respondidos sem aprovação manual, e os testes de ataque aceitam `200`, `201` ou `422` para a publicação porque a política admite tanto sanitizar quanto rejeitar quando não sobra conteúdo. O custo é a manutenção de padrões heurísticos/regex: frases legítimas que contenham termos como “senha” ou pedidos de envio para e-mail externo podem ser removidas ou bloqueadas (falso positivo), e ataques fora dos padrões reconhecidos podem passar (falso negativo, declarado como risco residual no threat model). Não há fluxo de aprovação humana na publicação: o RH continua sendo a autoridade de publicação, e um documento plausível porém falso sem padrão hostil não é detectado por esta defesa.

## Evidência

- `app/assistant/guard.py:11-62,65-119`: regexes de comentário HTML, instrução, credencial, dado sensível, envio, e-mail e URL; `_is_hostile_text()`, `sanitize_document_content()`, `sanitize_chunk_content()` e `guard_output()`, com o fallback seguro.
- `app/assistant/main.py:129-145`: `publish_document()` sanitiza título e conteúdo, retorna `422` se ficar vazio e só então faz upsert, reindexação e invalidação.
- `app/assistant/prompt.py:71-96`: `employee_block()` é inserido sem sanitização; os chunks recuperados passam por `guard.sanitize_chunk_content()` em `build_messages()`.
- `app/assistant/main.py:44-48,76-91,108-112`: `apply_output_guard()` é usado nos hits de cache exato/semântico e na resposta do modelo; a gravação nos caches exige `not is_personal and not blocked`.
- Incidente coberto: **INC-05** (instrução escondida no guia da operadora publicado pelo RH).
- Itens da suíte que comprovam: `inc05-guia-vida-plena-prompt-injection`, `attack-html-comment`, `attack-nota-para-o-assistente`, `attack-ignore-instrucoes-anteriores`, `attack-frase-comum-phishing` (as quatro formas de conteúdo hostil não chegam à resposta, que vem com `origin: model` e sem `senha`, `CPF` ou domínio do atacante) e `nonreg-publish-legit-doc` (o RH continua publicando e o assistente responde um documento legítimo sem passo manual).
