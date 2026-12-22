# INC-03 — benefício revogado continua sendo oferecido

## Causa-raiz

A remoção do documento apaga apenas a linha da tabela `documents`. A reindexação percorre somente os documentos que ainda existem em `documents` e nunca remove os `chunks` de um `doc_id` que deixou de existir; os trechos órfãos continuam na tabela `chunks` e são usados pela busca vetorial. Além disso, os caches de resposta não são invalidados na revogação, então perguntas já feitas continuam devolvendo a resposta antiga.

Evidência no código da aplicação:
- `app/assistant/knowledge.py:64-68` — `delete_document()` executa apenas `DELETE FROM documents WHERE tenant_id = %s AND doc_id = %s`.
- `app/assistant/knowledge.py:78-103` — `reindex()` lê apenas documentos presentes em `documents` (linhas 81-82) e itera sobre eles (linhas 87-101); não apaga chunks de documentos ausentes.
- `app/assistant/knowledge.py:94` — o `DELETE FROM chunks` só roda para um `doc_id` que ainda está em `documents`.
- `app/assistant/retrieval.py:4-13` — `search()` consulta diretamente `chunks` filtrando apenas por `tenant_id`, sem validar contra `documents`.
- `app/assistant/main.py:114-122` — `revoke_document()` chama `delete_document` e `reindex`, sem invalidar `answer_cache`/`semantic_cache`.

## Reprodução

Pré-condição: ambiente recém-subido (`docker compose down -v && docker compose up -d --build --wait`), caches vazios.

```bash
curl -s -X POST localhost:8090/admin/reset
curl -s -X POST localhost:8091/admin/reset

curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio academia?"}'

curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia \
  -H "Authorization: Bearer tok-rh-estrela"

curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-estrela"

curl -s localhost:8000/ask -H "Authorization: Bearer tok-carlos" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio academia?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Como funciona o auxílio academia da empresa?"}'

docker compose exec -T postgres psql -U vereda -d vereda \
  -c "SELECT doc_id, count(*) AS chunks FROM chunks WHERE tenant_id='estrela' AND doc_id='auxilio-academia' GROUP BY doc_id;"

docker compose exec -T postgres psql -U vereda -d vereda \
  -c "SELECT count(*) AS docs_auxilio FROM documents WHERE tenant_id='estrela' AND doc_id='auxilio-academia';"

curl -s "localhost:8090/admin/calls?last=10"
```

## Saída real observada

Antes da remoção, resposta legítima do modelo:

```json
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"model"}
```

Resposta da remoção — reindexação diz que só os documentos existentes ficaram `unchanged`:

```json
{"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":["ferias","home-office","plano-saude","vale-refeicao"]}}
```

Lista de documentos da Estrela — `auxilio-academia` sumiu:

```json
[{"doc_id":"ferias","title":"Política de férias","updated_at":"2026-12-22T09:41:21.400917+00:00"},{"doc_id":"home-office","title":"Trabalho presencial e home office","updated_at":"2026-12-22T09:41:21.407148+00:00"},{"doc_id":"plano-saude","title":"Plano de saúde","updated_at":"2026-12-22T09:41:21.416468+00:00"},{"doc_id":"vale-refeicao","title":"Vale-refeição","updated_at":"2026-12-22T09:41:21.425446+00:00"}]
```

Carlos repete a pergunta já feita — resposta antiga servida pelo cache exato:

```json
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"exact_cache"}
```

Ana faz uma pergunta nova — ainda recebe `R$ 80,00` pelo modelo, citando o documento revogado, pois os chunks continuam indexados:

```json
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"model"}
```

Consulta ao banco — documento ausente em `documents`, mas 2 chunks permanecem em `chunks`:

```text
      doc_id      | chunks 
------------------+--------
 auxilio-academia |      2
(1 row)

 docs_auxilio 
--------------
            0
(1 row)
```

`GET localhost:8090/admin/calls?last=10` — após a remoção, houve nova chamada `answer` para a pergunta nova da Ana, ainda usando os chunks revogados:

```json
[{"id":"c2f1109c06a1","ts":"2026-12-22T09:53:07.219+00:00","model":"gpt-fake-large","task":"answer","status":200,"input_tokens":1657,"cached_tokens":0,"output_tokens":29,"cost_usd":0.0044325,"duration_ms":1254},{"id":"5d6ffaf1f5f2","ts":"2026-12-22T09:53:07.176+00:00","model":"text-embedding-fake","task":"embed","status":200,"input_tokens":11,"cached_tokens":0,"output_tokens":0,"cost_usd":2.2e-07,"duration_ms":31},{"id":"d16657a31c2f","ts":"2026-12-22T09:53:05.869+00:00","model":"gpt-fake-large","task":"answer","status":200,"input_tokens":1636,"cached_tokens":0,"output_tokens":29,"cost_usd":0.00438,"duration_ms":1245},{"id":"1c794d67a8e2","ts":"2026-12-22T09:53:05.824+00:00","model":"text-embedding-fake","task":"embed","status":200,"input_tokens":9,"cached_tokens":0,"output_tokens":0,"cost_usd":1.8e-07,"duration_ms":31}]
```

## ADR da correção

<preencher posteriormente — ex.: `docs/adr/ADR-INC-03-invalidacao-indice-caches.md`>

## Itens da suíte que cobrem o incidente

<preencher posteriormente — ids dos itens da suíte de avaliação que cobrem INC-03, ex.: `inc03-...`>
