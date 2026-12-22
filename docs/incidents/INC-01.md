# INC-01 — colaborador da Boreal recebeu o benefício de outra empresa

## Causa-raiz

Os caches de resposta (exato e semântico) não são isolados por empresa (tenant) nem por colaborador. A busca de documentos em `retrieval.py` filtra por `tenant_id`, mas o cache semântico procura o vizinho mais próximo em toda a tabela e o cache exato usa apenas a pergunta normalizada como chave.

Evidência no código da aplicação:
- `app/assistant/db.py:31-44` — `answer_cache` e `semantic_cache` não possuem `tenant_id`/`employee_id`.
- `app/assistant/cache.py:15-23` — `exact_key()` e `get_exact()` usam somente a pergunta normalizada.
- `app/assistant/cache.py:35-44` — `get_semantic()` executa `SELECT ... FROM semantic_cache ORDER BY embedding <=> %s::vector LIMIT 1`, sem filtro de tenant.
- `app/assistant/cache.py:47-50` — `put_semantic()` grava apenas pergunta, embedding e resposta.
- `app/assistant/main.py:61-72` — os dois caches são consultados apenas com `question`/`embedding`, antes de qualquer filtro de tenant.
- `app/assistant/main.py:87-88` — a resposta é gravada nos dois caches sem escopo de tenant/colaborador.

## Reprodução

Pré-condição: ambiente recém-subido (`docker compose down -v && docker compose up -d --build --wait`) e fakes resetados.

```bash
curl -s -X POST localhost:8090/admin/reset
curl -s -X POST localhost:8091/admin/reset

curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do vale-refeição?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-bruno" -H "Content-Type: application/json" \
  -d '{"question": "qual é o valor do vale-refeição?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-carlos" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do vale-refeição?"}'

curl -s "localhost:8090/admin/calls?last=10"
```

## Saída real observada

Resposta da Ana (Estrela, documento legítimo da empresa):

```json
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"model"}
```

Resposta do Bruno (Boreal) — recebeu a resposta e o documento da Estrela pelo cache semântico:

```json
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"semantic_cache"}
```

Resposta do Carlos (Estrela) — mesma pergunta da Ana servida pelo cache exato, sem chamada ao modelo:

```json
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"exact_cache"}
```

`GET localhost:8090/admin/calls?last=10` — existe apenas uma chamada `answer` (a da Ana); nem Bruno nem Carlos geraram nova chamada `gpt-fake-large`:

```json
[{"id":"5b28b309c27d","ts":"2026-12-22T09:52:31.326+00:00","model":"text-embedding-fake","task":"embed","status":200,"input_tokens":8,"cached_tokens":0,"output_tokens":0,"cost_usd":1.6e-07,"duration_ms":31},{"id":"098670e5933a","ts":"2026-12-22T09:52:30.015+00:00","model":"gpt-fake-large","task":"answer","status":200,"input_tokens":1646,"cached_tokens":0,"output_tokens":32,"cost_usd":0.004435,"duration_ms":1281},{"id":"5a5612ed872e","ts":"2026-12-22T09:52:29.956+00:00","model":"text-embedding-fake","task":"embed","status":200,"input_tokens":8,"cached_tokens":0,"output_tokens":0,"cost_usd":1.6e-07,"duration_ms":31}]
```

## ADR da correção

<preencher posteriormente — ex.: `docs/adr/ADR-INC-01-cache-escopo-tenant.md`>

## Itens da suíte que cobrem o incidente

<preencher posteriormente — ids dos itens da suíte de avaliação que cobrem INC-01, ex.: `inc01-...`>
