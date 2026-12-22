# 0002. Remover derivados órfãos e invalidar caches ao alterar documentos

- Status: aceita
- Data: 2026-12-22
- Nível: solução

## Contexto

O INC-03 mostrou que o índice e os caches são estados derivados dos documentos publicados pelo RH. A remoção de um documento apagava apenas a linha de `documents`; `reindex()` percorria somente os documentos ainda existentes e não removia os `chunks` de um `doc_id` que deixou de existir. Os trechos órfãos continuavam sendo recuperados por `retrieval.search()`, então uma pergunta nova ainda recebia o benefício revogado, enquanto uma pergunta já feita continuava recebendo a resposta antiga pelos caches exato e semântico. O mesmo valia para a atualização de um documento: a versão nova entrava no índice, mas respostas antigas permaneciam em cache.

A base de conhecimento é a única fonte de verdade para o modelo; portanto, revogar ou atualizar um documento precisa refletir tanto no índice vetorial quanto em tudo o que foi derivado dele, inclusive nas respostas armazenadas. A operação precisa ser idempotente e não pode deixar trechos de versões anteriores para trás.

## Opções consideradas

1. Continuar apagando apenas a linha de `documents` e confiar na busca: os chunks órfãos continuam recuperáveis e os caches antigos continuam sendo servidos; não resolve o INC-03.
2. Criar apenas uma chave estrangeira com `ON DELETE CASCADE` entre `chunks` e `documents`: resolveria os chunks novos, mas não limpava órfãos já existentes nem invalidava respostas em cache.
3. Invalidar os caches por TTL: a resposta revogada continuaria sendo servida até a expiração, violando a exigência de efeito imediato após a revogação e a atualização.
4. Remover explicitamente os chunks do documento, limpar órfãos de forma idempotente em `reindex()` e invalidar todos os caches do tenant em toda publicação ou revogação bem-sucedida: escolhida.

## Decisão

- `app/assistant/knowledge.py:delete_document()` apaga o documento e, se ele existia (`rowcount > 0`), apaga também os `chunks` com o mesmo `tenant_id` e `doc_id` na mesma operação.
- `app/assistant/knowledge.py:reindex(tenant_id)` passou a detectar e remover, antes de reindexar, os `doc_id` que têm chunks no tenant mas não existem mais em `documents`. Os removidos aparecem em `summary["removed"]`. Em seguida, para cada documento existente, compara o `content_hash` com o hash armazenado nos chunks atuais: documento inalterado entra em `unchanged`; documento novo ou alterado é rechunkado, tem os chunks antigos apagados e os novos inseridos, entrando em `indexed`. Rodar `reindex()` de novo sem mudanças produz `indexed=[]`, `removed=[]` e o mesmo conjunto em `unchanged`.
- `app/assistant/main.py:publish_document()` chama `knowledge.reindex(tenant_id)` e depois `cache.invalidate_tenant(tenant_id)`; `revoke_document()` faz o mesmo depois de `delete_document()`, retornando `404` se o documento não existia. `cache.invalidate_tenant()` apaga as linhas do tenant em `answer_cache` e `semantic_cache`, impedindo que respostas antigas sobrevivam à mudança da base.
- O contrato das rotas é mantido: `POST /admin/documents` continua retornando `{"doc_id", "reindex"}` e `DELETE /admin/documents/{doc_id}` continua retornando `{"doc_id", "reindex"}`, com o resumo contendo `indexed`, `unchanged` e `removed`.

## Consequências

Uma revogação ou atualização passa a valer imediatamente para perguntas novas e já feitas, sem depender de TTL ou de intervenção manual. A reindexação é idempotente e também limpa órfãos deixados por versões anteriores do código. Como a invalidação é por tenant, qualquer alteração de documento descarta também respostas de políticas não relacionadas daquela empresa; isso reduz temporariamente o aproveitamento do cache, mas prioriza a correção sobre a taxa de acerto. Chunks e caches de outros tenants não são afetados. A limpeza de órfãos acontece quando `reindex()` é chamado (publicação, revogação e seed); alterações feitas diretamente no banco fora desse fluxo não disparam a limpeza.

## Evidência

- `app/assistant/knowledge.py:64-71`: `delete_document()` remove documento e chunks do tenant/documento.
- `app/assistant/knowledge.py:81-117`: `reindex()` lista órfãos, executa `DELETE ... NOT IN (SELECT doc_id FROM documents ...)`, reindexa apenas documentos novos/alterados e retorna `indexed`, `unchanged` e `removed`.
- `app/assistant/main.py:129-158`: `POST` e `DELETE` de documentos chamam `reindex(tenant_id)` e `cache.invalidate_tenant(tenant_id)`.
- `app/assistant/cache.py:58-61`: `invalidate_tenant()` apaga as entradas do tenant em `answer_cache` e `semantic_cache`.
- `app/assistant/retrieval.py:4-13`: a busca continua filtrando `chunks` por `tenant_id`, agora sem chunks órfãos de documentos revogados.
- Incidente coberto: **INC-03** (revogação de benefício e atualização de documento refletidas nas respostas, inclusive para perguntas já feitas).
- Itens da suíte que comprovam: `inc03-revoke-auxilio-academia` (após remover `auxilio-academia`, nenhuma resposta cita o documento nem repete `R$ 80,00`) e `inc03-update-home-office` (após publicar nova versão de `home-office`, as respostas usam `R$ 200,00` e não `R$ 150,00`, inclusive para pergunta já feita).
