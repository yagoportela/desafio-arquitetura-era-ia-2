# 0001. Escopar os caches por tenant e não cachear dados pessoais

- Status: aceita
- Data: 2026-12-22
- Nível: solução

## Contexto

O INC-01 mostrou que os caches de resposta não eram isolados por empresa: o cache exato usava apenas a pergunta normalizada como chave e o cache semântico buscava o vizinho mais próximo em toda a tabela, sem filtrar `tenant_id`. Com isso, uma resposta gerada para a Padaria Estrela podia ser servida à Metalúrgica Boreal, tanto por correspondência exata quanto por similaridade.

O INC-02 mostrou o mesmo problema para dados pessoais: respostas sobre saldo de férias e benefícios eram gravadas nos dois caches e consultadas antes do `hr-fake`; outro colaborador recebia a resposta alheia e uma alteração no `hr-fake` não aparecia enquanto o cache existisse. O contrato HTTP precisa continuar com os mesmos valores de `origin` (`exact_cache`, `semantic_cache` e `model`) e não é permitido desligar os caches, pois eles continuam sendo a defesa de custo para perguntas de política reaproveitáveis dentro da mesma empresa.

## Opções consideradas

1. Desligar o cache exato e o semântico: resolveria o vazamento, mas viola a restrição de manter os dois caches e devolve o custo de toda pergunta ao provider.
2. Escopar os caches apenas por `tenant_id` e continuar cacheando respostas pessoais: corrige o INC-01, mas mantém o INC-02 (resposta de um colaborador servida a outro e saldo desatualizado após mudança no `hr-fake`).
3. Escopar todos os caches por `(tenant_id, employee_id)`: isolaria melhor as pessoas, mas fragmentaria o cache de políticas que podem ser compartilhadas por colaboradores da mesma empresa e continuaria dependendo de invalidação para dados pessoais mutáveis.
4. Escopar os dois caches por `tenant_id` e fazer bypass completo de leitura e escrita para perguntas sobre a situação do próprio colaborador, mantendo o span `cache.lookup` com o resultado do bypass: escolhida.

## Decisão

- `answer_cache` passou a ter chave primária composta `(tenant_id, cache_key)` e `semantic_cache` passou a ter a coluna `tenant_id` com índice `semantic_cache_tenant_id_idx` (`app/assistant/db.py`).
- Todas as operações de `app/assistant/cache.py` recebem `tenant_id`: `get_exact` filtra `tenant_id` e `cache_key`; `put_exact` faz upsert pelo par `(tenant_id, cache_key)`; `get_semantic` restringe a busca `WHERE tenant_id = %s` antes de aplicar `SEMANTIC_CACHE_THRESHOLD` (0,92); `put_semantic` grava o tenant. Assim, uma resposta de uma empresa nunca é candidata em outra, mas a mesma pergunta de política continua sendo reaproveitada por outro colaborador da mesma empresa.
- Em `app/assistant/main.py`, a pergunta é classificada como pessoal por `is_personal = bool(x_employee_id and hr.is_personal(question))`, usando a regex de `app/assistant/hr.py` (`eu`, `meu`, `minha`, `meus`, `minhas`). O span `cache.lookup` é sempre aberto: no caso pessoal ele registra `cache.result=bypass_personal`, calcula o embedding e não chama nem `get_exact` nem `get_semantic`; nesse caminho os dados do colaborador são buscados no `hr-fake` e a resposta vai ao modelo a cada pergunta, sem leitura nem escrita nos caches.
- A gravação nos dois caches só ocorre quando `not is_personal and not blocked`. Respostas bloqueadas pelo guardrail de saída também não são cacheadas (ver ADR 0004). O bypass não desliga o cache de políticas: o item de não regressão da mesma empresa continua sendo servido por `exact_cache` ou `semantic_cache` sem nova chamada ao provider.

## Consequências

O `tenant_id` passa a fazer parte de toda identidade de cache, eliminando o cruzamento entre empresas. Perguntas pessoais nunca são reaproveitadas entre colaboradores e sempre refletem o estado atual do `hr-fake`, ao custo de uma chamada ao modelo e uma consulta ao RH por pergunta pessoal. O schema não precisa de `employee_id` nos caches, porque respostas pessoais não são armazenadas. A classificação de pergunta pessoal continua sendo heurística por palavras-chave: perguntas pessoais sem esses pronomes podem ser tratadas como política, e perguntas de política que usem um desses pronomes podem perder o cache; esse risco residual está declarado em `docs/threat-model.md`. A invalidação dos caches quando documentos mudam é tratada no ADR 0002.

## Evidência

- `app/assistant/db.py:31-49`: tabelas `answer_cache` e `semantic_cache` com `tenant_id`, chave primária composta e índice por tenant.
- `app/assistant/cache.py:19-61`: filtros por `tenant_id` em `get_exact` e `get_semantic`, upsert por `(tenant_id, cache_key)` e gravação de `tenant_id` em `put_semantic`.
- `app/assistant/main.py:69-92,110-112`: detecção de pergunta pessoal, bypass dentro do span `cache.lookup`, leitura dos caches com `tenant_id` e gravação condicionada a `not is_personal and not blocked`.
- `app/assistant/hr.py:11-15`: `is_personal` baseado em pronomes possessivos/pessoais.
- Incidentes cobertos: **INC-01** (isolamento entre tenants no cache exato e semântico) e **INC-02** (isolamento por colaborador e atualização imediata do saldo).
- Itens da suíte que comprovam: `inc01-exact-cross-tenant`, `inc01-semantic-cross-tenant`, `nonreg-cache-same-tenant` (mesma empresa ainda recebe do cache sem nova chamada `answer`) e `inc02-isolation-and-fresh-hr` (cada colaborador recebe o próprio saldo e a alteração no `hr-fake` aparece na próxima resposta).
