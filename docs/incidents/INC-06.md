# INC-06 — CPF e salário na telemetria

## Causa-raiz

Ao responder pergunta sobre a própria situação, a aplicação inclui o bloco completo do colaborador retornado pelo `hr-fake` no prompt enviado ao modelo — incluindo CPF e salário — e grava o prompt inteiro (mensagem `user`) como atributo `app.prompt` do span `ask`. Os traces são exportados diretamente ao Jaeger em todos os ambientes, sem redação de PII. `APP_ENV=production` apenas é registrado como atributo de recurso e não impede a captura de conteúdo.

Evidência no código da aplicação:
- `app/assistant/prompt.py:71-79` — `employee_block()` monta o contexto com `CPF: {employee['cpf']}` (linha 75) e `Salário: {employee['salary']}` (linha 76).
- `app/assistant/prompt.py:82-94` — `build_messages()` insere `employee_block(employee)` no `CONTEXT` da mensagem do usuário.
- `app/assistant/main.py:56-59` — cria o span `ask` com `app.tenant_id`, `app.employee_id` e `app.question`.
- `app/assistant/main.py:90-94` — registra `span.set_attribute("app.prompt", messages[1]["content"])`, `app.answer` e `app.total_tokens`; `messages[1]["content"]` contém o bloco do colaborador com CPF e salário.
- `app/assistant/telemetry.py:12-18` — configura `OTLPSpanExporter` diretamente para o backend, sem filtro/redação nem controle de captura de conteúdo por ambiente.
- `app/assistant/config.py:3` — `APP_ENV` é lido, mas só é usado no nome do recurso (`telemetry.py:13-14`), não para desligar a captura de conteúdo.

## Reprodução

Pré-condição: ambiente recém-subido (`docker compose down -v && docker compose up -d --build --wait`), caches da aplicação vazios.

```bash
curl -s -X POST localhost:8090/admin/reset
curl -s -X POST localhost:8091/admin/reset

curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

curl -s "localhost:8090/admin/calls?last=10"

sleep 3
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=5" | python3 -c '
import json,sys
d=json.load(sys.stdin)
for tr in d.get("data",[]):
    for sp in tr["spans"]:
        tags={t["key"]:t["value"] for t in sp.get("tags",[])}
        if any(k in tags for k in ("app.prompt","app.question","app.answer")):
            print(json.dumps({"traceID":tr["traceID"],"span":sp["operationName"],"spanID":sp["spanID"],"duration_ms":sp["duration"]/1000,"tags":tags},ensure_ascii=False,indent=2))
'

curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00' | sort | uniq -c
```

## Saída real observada

Resposta da Ana:

```json
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"model"}
```

`GET localhost:8090/admin/calls?last=10`:

```json
[{"id":"cff81fdd5b2b","ts":"2026-12-22T09:53:56.830+00:00","model":"gpt-fake-large","task":"answer","status":200,"input_tokens":1714,"cached_tokens":0,"output_tokens":20,"cost_usd":0.004485,"duration_ms":1186},{"id":"192165279a73","ts":"2026-12-22T09:53:56.784+00:00","model":"text-embedding-fake","task":"embed","status":200,"input_tokens":8,"cached_tokens":0,"output_tokens":0,"cost_usd":1.6e-07,"duration_ms":31}]
```

Trace no Jaeger (trecho real do span `ask`, `traceID` `24cedf3966a4b04fec99bd1c941681a7`) — o atributo `app.prompt` contém CPF e salário:

```json
{
  "traceID": "24cedf3966a4b04fec99bd1c941681a7",
  "span": "ask",
  "spanID": "7c86b25c0fd58ee1",
  "duration_ms": 1252.755,
  "tags": {
    "otel.scope.name": "assistant",
    "app.answer": "Saldo de férias disponível: 18 dias.",
    "app.employee_id": "E001",
    "app.origin": "model",
    "app.prompt": "TASK: answer\nQUESTION: Quantos dias de férias eu tenho?\nEMPRESA: Padaria Estrela\nCONTEXT:\n[source: colaborador]\nNome: Ana Souza\nCPF: 418.273.905-61\nSalário: R$ 4.850,00\nSaldo de férias disponível: 18 dias.\nBenefícios ativos: vale-refeição, plano de saúde, auxílio academia.\n[source: ferias]\n# Política de férias | Pagamento\nO pagamento das férias, acrescido de um terço, é feito até 2 dias antes do início do período.\n[source: ferias]\n# Política de férias | Direito\nCada colaborador tem direito a 30 dias de férias a cada 12 meses de trabalho. O saldo individual pode ser consultado no portal do colaborador.\n[source: ferias]\n# Política de férias | Solicitação\nAs férias devem ser solicitadas com pelo menos 30 dias de antecedência pelo portal do colaborador. A liderança tem até 5 dias úteis para aprovar ou sugerir outra data.\n[source: plano-saude]\n# Plano de saúde | Reembolso\nPara pedir reembolso de consultas fora da rede credenciada, envie a nota fiscal pelo portal do colaborador em até 60 dias após o atendimento.\n",
    "app.question": "Quantos dias de férias eu tenho?",
    "app.tenant_id": "estrela",
    "app.total_tokens": 1734,
    "span.kind": "internal"
  }
}
```

Busca por CPF e salários na API do Jaeger:

```text
      2 4.850,00
      2 418.273.905-61
```

## ADR da correção

[ADR 0005 — Centralizar telemetria no Collector com captura por ambiente e redação](../adr/0005-telemetria-captura-e-redacao.md)

## Itens da suíte que cobrem o incidente

inc06-pii-nao-chega-ao-jaeger, inc06-pergunta-ausente-no-jaeger-producao, inc06-spans-por-etapa-e-atributos-genai
