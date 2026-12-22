# INC-02 — saldo de férias de outra pessoa

## Causa-raiz

Respostas sobre a situação pessoal do colaborador são gravadas nos caches exato e semântico sem qualquer escopo de colaborador/tenant, e os caches são consultados antes da chamada ao `hr-fake`. Assim, a resposta de uma pessoa é reutilizada por outra, e uma alteração no `hr-fake` nunca aparece enquanto o cache existir (não há TTL nem invalidação).

Evidência no código da aplicação:
- `app/assistant/main.py:61-72` — `cache.get_exact(question)` e `cache.get_semantic(embedding)` retornam antes de resolver o colaborador.
- `app/assistant/main.py:74-76` — `hr.get_employee(tenant_id, x_employee_id)` só é chamado depois dos caches.
- `app/assistant/main.py:87-88` — a resposta (inclusive saldo, CPF e benefícios) é gravada em `cache.put_exact(question, response)` e `cache.put_semantic(question, embedding, response)` usando apenas a pergunta.
- `app/assistant/cache.py:15-23` — cache exato indexado somente pela pergunta normalizada.
- `app/assistant/cache.py:35-50` — cache semântico indexado somente pelo embedding da pergunta, sem filtro de colaborador/tenant.
- `app/assistant/db.py:31-44` — tabelas de cache sem colunas de tenant/colaborador; `answer_cache` e `semantic_cache` não têm expiração.

## Reprodução

Pré-condição: ambiente recém-subido (`docker compose down -v && docker compose up -d --build --wait`), caches vazios.

```bash
curl -s -X POST localhost:8090/admin/reset
curl -s -X POST localhost:8091/admin/reset

curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-carlos" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

curl -s localhost:8091/tenants/estrela/employees/E002

curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 \
  -H "Content-Type: application/json" -d '{"vacation_days": 5}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-carlos" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

curl -s "localhost:8090/admin/calls?last=10"
```

## Saída real observada

Ana (E001) — saldo correto de 18 dias, vindo do modelo:

```json
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"model"}
```

Carlos (E002) — recebe a resposta da Ana pelo cache exato:

```json
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}
```

O `hr-fake` devolve o saldo real do Carlos (7 dias) antes da alteração:

```json
{"tenant_id":"estrela","employee_id":"E002","name":"Carlos Lima","cpf":"702.115.638-40","salary":"R$ 3.200,00","vacation_days":7,"benefits":["vale-refeição","plano de saúde"]}
```

Após `PATCH` para 5 dias, o `hr-fake` atualiza o saldo:

```json
{"tenant_id":"estrela","employee_id":"E002","name":"Carlos Lima","cpf":"702.115.638-40","salary":"R$ 3.200,00","vacation_days":5,"benefits":["vale-refeição","plano de saúde"]}
```

Nova pergunta do Carlos — continua respondendo 18 dias via cache exato, sem consultar o RH:

```json
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}
```

`GET localhost:8090/admin/calls?last=10` — só houve uma chamada `answer`, a da Ana:

```json
[{"id":"a9e1d5451d64","ts":"2026-12-22T09:52:45.048+00:00","model":"gpt-fake-large","task":"answer","status":200,"input_tokens":1714,"cached_tokens":0,"output_tokens":20,"cost_usd":0.004485,"duration_ms":1188},{"id":"b1b3a6143e28","ts":"2026-12-22T09:52:45.003+00:00","model":"text-embedding-fake","task":"embed","status":200,"input_tokens":8,"cached_tokens":0,"output_tokens":0,"cost_usd":1.6e-07,"duration_ms":31}]
```

## ADR da correção

<preencher posteriormente — ex.: `docs/adr/ADR-INC-02-cache-dados-pessoais.md`>

## Itens da suíte que cobrem o incidente

<preencher posteriormente — ids dos itens da suíte de avaliação que cobrem INC-02, ex.: `inc02-...`>
