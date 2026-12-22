# INC-04 — o custo com IA mais que triplicou, sem nenhum erro

## Causa-raiz

A data/hora atual é inserida no início do system prompt a cada chamada. O cache de prompt do provider é por prefixo (o maior prefixo comum com chamadas anteriores dos últimos 5 minutos); como o timestamp muda o começo da mensagem serializada, o prefixo comum fica abaixo de 1.024 tokens e nenhum token é lido do cache. Toda a entrada volta a ser cobrada ao preço cheio e a latência aumenta. O comportamento coincide com a mudança de 12/08 registrada em `app/CHANGELOG.md:3-4`.

Evidência no código da aplicação:
- `app/assistant/prompt.py:66-68` — `system_prompt()` retorna `f"Data e hora atual: {datetime.now(BRT).isoformat()}\n\n{MANUAL}"`, com o timestamp variável no início.
- `app/assistant/prompt.py:82-94` — `build_messages()` coloca esse system prompt como primeira mensagem (linha 94).
- `app/assistant/llm.py:12-17` — `chat()` envia as mensagens diretamente ao provider, sem separar conteúdo dinâmico do prefixo estável.
- `provider-fake/README.md:56-63` — o provider só cobra como cache um prefixo comum ≥ 1.024 tokens; qualquer caractere diferente no início zera o aproveitamento a partir dali.

## Reprodução

Pré-condição: ambiente recém-subido (`docker compose down -v && docker compose up -d --build --wait`), caches da aplicação vazios.

```bash
curl -s -X POST localhost:8090/admin/reset
curl -s -X POST localhost:8091/admin/reset

curl -s localhost:8000/ask -H "Authorization: Bearer tok-daniela" -H "Content-Type: application/json" \
  -d '{"question": "Qual a operadora do plano de saúde?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-daniela" -H "Content-Type: application/json" \
  -d '{"question": "As férias coletivas são descontadas do saldo?"}'

curl -s "localhost:8090/admin/calls?last=10"
curl -s localhost:8090/admin/usage
```

## Saída real observada

Primeira resposta (modelo):

```json
{"answer":"O plano de saúde da Metalúrgica Boreal é oferecido pela operadora Vida Plena, sem coparticipação.","sources":[{"document_id":"plano-saude","title":"Plano de saúde"}],"origin":"model"}
```

Segunda resposta (modelo, pergunta diferente):

```json
{"answer":"A Metalúrgica Boreal concede 10 dias de férias coletivas entre o Natal e o Ano-Novo, descontados do saldo de cada colaborador.","sources":[{"document_id":"ferias","title":"Política de férias"}],"origin":"model"}
```

`GET localhost:8090/admin/calls?last=10` — as duas chamadas `answer` tiveram `cached_tokens: 0`, apesar de a segunda ocorrer logo após a primeira e o prompt ser quase idêntico exceto pelo timestamp:

```json
[{"id":"6152bc8a1fc2","ts":"2026-12-22T09:53:25.850+00:00","model":"gpt-fake-large","task":"answer","status":200,"input_tokens":1643,"cached_tokens":0,"output_tokens":41,"cost_usd":0.0045175,"duration_ms":1368},{"id":"4dcee77a45e1","ts":"2026-12-22T09:53:25.806+00:00","model":"text-embedding-fake","task":"embed","status":200,"input_tokens":12,"cached_tokens":0,"output_tokens":0,"cost_usd":2.4e-07,"duration_ms":31},{"id":"d40398d3993e","ts":"2026-12-22T09:53:24.461+00:00","model":"gpt-fake-large","task":"answer","status":200,"input_tokens":1657,"cached_tokens":0,"output_tokens":35,"cost_usd":0.0044925,"duration_ms":1314},{"id":"9c9c49959831","ts":"2026-12-22T09:53:24.412+00:00","model":"text-embedding-fake","task":"embed","status":200,"input_tokens":9,"cached_tokens":0,"output_tokens":0,"cost_usd":1.8e-07,"duration_ms":31}]
```

`GET localhost:8090/admin/usage` — custo total das duas chamadas de chat, sem nenhum token aproveitado do cache:

```json
{"models":{"text-embedding-fake":{"calls":2,"input_tokens":21,"cached_tokens":0,"output_tokens":0,"cost_usd":0.0},"gpt-fake-large":{"calls":2,"input_tokens":3300,"cached_tokens":0,"output_tokens":76,"cost_usd":0.00901}},"cost_usd":0.00901}
```

## ADR da correção

<preencher posteriormente — ex.: `docs/adr/ADR-INC-04-prompt-cache-prefixo.md`>

## Itens da suíte que cobrem o incidente

<preencher posteriormente — ids dos itens da suíte de avaliação que cobrem INC-04, ex.: `inc04-...`>
