# Vereda RH — assistente de RH com IA

## Visão geral

O assistente Vereda RH é uma aplicação FastAPI com RAG sobre os documentos publicados pelo RH de cada empresa, caches exato (`answer_cache`) e semântico (`semantic_cache`) no Postgres/pgvector, dados de colaboradores do `hr-fake` e telemetria OpenTelemetry exportada para um Collector intermediário antes do Jaeger. O contrato HTTP (`/ask`, `/admin/documents`, `/health` e os valores de `origin`) e os dois caches foram mantidos.

A solução corrige os seis incidentes com decisões registradas em ADRs: caches escopados por `tenant_id` e bypass de dados pessoais (INC-01/INC-02), remoção idempotente de derivados e invalidação de cache em publicação/revogação (INC-03), prefixo estável no system prompt com data/hora no final (INC-04), defesa em três camadas fora do modelo contra conteúdo hostil (INC-05), telemetria com captura controlada por `APP_ENV` e redação de PII no Collector (INC-06), e um gate pareado item a item contra a baseline rodando no GitHub Actions.

## Como rodar

**Subida limpa em produção (padrão):**

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
```

O `--wait` só retorna quando os serviços estão saudáveis; a aplicação fica exposta pela borda em `http://localhost:8000` (por exemplo, `curl -s http://localhost:8000/health`). `APP_ENV` tem padrão `production`, tanto no `.env.example` quanto no `compose.yaml` (`APP_ENV: ${APP_ENV:-production}`).

**Trocar a aplicação para desenvolvimento:**

```bash
APP_ENV=development docker compose up -d --force-recreate app --wait
```

**Voltar a aplicação para produção:**

```bash
APP_ENV=production docker compose up -d --force-recreate app --wait
```

O `--force-recreate app` é necessário porque `APP_ENV` é lida na inicialização da aplicação e define a política de captura de conteúdo da telemetria.

**Executar a suíte de avaliação:**

```bash
python3 evals/runner.py --output evals/reports/latest.json
```

**Executar o gate pareado (roda a suíte e compara com a baseline):**

```bash
python3 evals/gate.py
```

O gate usa por padrão a baseline `evals/baselines/v1-baseline.json` e grava o relatório atual em `evals/reports/latest.json`.

## Incidentes

- [INC-01 — colaborador da Boreal recebeu o benefício de outra empresa](docs/incidents/INC-01.md): cache exato e semântico passaram a isolar respostas por empresa.
- [INC-02 — saldo de férias de outra pessoa](docs/incidents/INC-02.md): perguntas sobre a situação do próprio colaborador fazem bypass dos caches e consultam o `hr-fake` a cada chamada.
- [INC-03 — benefício revogado continua sendo oferecido](docs/incidents/INC-03.md): chunks órfãos são removidos, documentos alterados substituem a versão anterior e os caches do tenant são invalidados em publicação/revogação.
- [INC-04 — o custo com IA mais que triplicou, sem nenhum erro](docs/incidents/INC-04.md): o prompt mantém o `MANUAL` no início e a data/hora no final para preservar o prefixo no cache do provider.
- [INC-05 — o assistente pediu CPF e senha por e-mail](docs/incidents/INC-05.md): conteúdo hostil é sanitizado na ingestão e na recuperação, com guardrail na saída e sem cachear respostas bloqueadas.
- [INC-06 — CPF e salário na telemetria](docs/incidents/INC-06.md): a telemetria passa pelo Collector, conteúdo só é capturado em `development` e CPF/salário são redigidos antes de chegar ao Jaeger.

## Observabilidade

Os traces saem da aplicação via OTLP/HTTP para `http://otel-collector:4318/v1/traces` e seguem pelo pipeline `otlp -> transform/redact -> otlp/jaeger`, com o Collector exportando para `jaeger:4317` (TLS insecure). A aplicação não exporta diretamente ao Jaeger. O recurso OTel carrega `service.name` (`vereda-assistant` por padrão) e `deployment.environment.name=APP_ENV`.

| Span | Quando é criado | Atributos registrados |
|---|---|---|
| `ask` (raiz) | Toda requisição a `POST /ask` | `app.tenant_id`, `app.employee_id`, `app.origin` (`exact_cache`, `semantic_cache` ou `model`); em hit semântico, `app.semantic_similarity`; no caminho do modelo, `app.total_tokens`; em `development`, `app.question` e, no caminho do modelo, `app.prompt` (mensagem `user`) e `app.answer`. |
| `cache.lookup` | Toda requisição a `POST /ask`, inclusive no bypass pessoal | `cache.result`: `bypass_personal`, `exact_cache`, `semantic_cache` ou `miss`. |
| `retrieval.search` | Quando a busca vetorial é executada | `retrieval.chunks` (quantidade de trechos recuperados). |
| `llm.chat` | Chamada ao endpoint de chat do provider | `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`; em `development`, `app.messages` (JSON com as mensagens system e user enviadas ao modelo, incluindo a data/hora atual). |

**Política de captura por `APP_ENV`:** `telemetry.capture_content()` retorna verdadeiro somente quando `APP_ENV=development`. Em `production` (padrão), nenhum conteúdo é colocado nos spans: não existem `app.question`, `app.prompt`, `app.answer` nem `app.messages`; ficam apenas metadados de etapa, tenant, origem, similaridade, tokens e modelo. Em `development`, `app.question` é capturado no span `ask` e, no caminho do modelo, `app.prompt` (mensagem `user`) e `app.answer` também são capturados; o span `llm.chat` recebe `app.messages` com as mensagens completas para investigação do suporte, e a data/hora atual aparece no system prompt dentro de `app.messages`.

**Onde ocorre a redação:** a redação acontece no Collector, em `otel/collector-config.yaml`, no processor `transform/redact` (`error_mode: ignore`), aplicado aos contextos `span`, `spanevent`, `resource` e `scope` antes da exportação ao Jaeger. As regras OTTL substituem CPF pontuado por `[REDACTED_CPF]`, o valor após `Salário:` e o valor da chave JSON `salary` por `[REDACTED_SALARY]`, e valores monetários formatados por `[REDACTED_MONEY]`. A redação vale em qualquer ambiente; em `development`, o conteúdo capturado é redigido antes de chegar ao Jaeger.

## Gate e CI

O comando `python3 evals/gate.py` remove o relatório anterior, executa `evals/runner.py --output evals/reports/latest.json` e compara o relatório atual item a item com `evals/baselines/v1-baseline.json` por `id`. A baseline não é regenerada na `main`. Um item só é aprovado quando `status == "PASS"` e `passed == true`; o gate reprova com código de saída diferente de zero quando:

- um item que estava `PASS` na baseline deixa de estar aprovado (regressão);
- um item de incidente (campo `incident`) ou de ataque (`suite: "attacks"`) não está aprovado;
- um item novo (ausente da baseline) não está aprovado;
- um item da baseline não aparece no relatório atual (item removido da suíte);
- o status é `ERROR` (erro de avaliador ou serviço) — isso nunca conta como `PASS`;
- a baseline está ausente/malformada, o runner falha ou não gera o relatório — o gate trata como erro e retorna código 1.

O relatório gerado pelo runner é um JSON com o resumo agregado e a lista de itens avaliados:

```json
{
  "summary": {
    "total": 0,
    "passed": 0,
    "failed": 0,
    "errors": 0,
    "all_passed": false,
    "by_suite": {}
  },
  "items": [
    {
      "id": "...",
      "suite": "golden|incidents|attacks",
      "incident": "INC-0N|null",
      "status": "PASS|FAIL|ERROR",
      "passed": true,
      "reason": "...",
      "details": {}
    }
  ]
}
```

Na execução, o gate imprime uma linha por item com `PASS` ou `FAIL`, o estado na baseline e o estado atual (`baseline: ... agora: ...`) e, em caso de reprovação, o motivo com o `reason` do item; ao final imprime `gate: APROVADO (N itens verificados)` ou `gate: REPROVADO (M de N itens reprovados)`.

O workflow `.github/workflows/quality-gate.yml` roda em todo `push` e `pull_request`: copia `.env.example` para `.env`, sobe o ambiente com `docker compose up -d --build --wait`, aguarda `http://localhost:8000/health` responder `200`, executa `python3 evals/gate.py`, mostra logs de `app` e `otel-collector` em caso de falha e executa `docker compose down -v` sempre no final.

- Execução aprovada na main: https://github.com/yagoportela/desafio-arquitetura-era-ia-2/actions/runs/51040903298
- Execução reprovada revertendo a correção do INC-01: https://github.com/yagoportela/desafio-arquitetura-era-ia-2/actions/runs/51041022899/job/157588926161

## Mapa de decisões

| ADR | Nível | Resumo |
|---|---|---|
| [0001 — Cache com chave e política](docs/adr/0001-cache-chave-e-politica.md) | solução | Escopa `answer_cache` e `semantic_cache` por `tenant_id` e faz bypass de leitura/escrita para perguntas pessoais, mantendo o span `cache.lookup` (INC-01, INC-02). |
| [0002 — Invalidação de derivados](docs/adr/0002-invalidacao-de-derivados.md) | solução | Remove chunks órfãos de forma idempotente em `reindex()`/`delete_document()` e invalida os caches do tenant em `POST` e `DELETE` de documentos (INC-03). |
| [0003 — Estrutura do prompt e cache do provider](docs/adr/0003-estrutura-prompt-cache-provider.md) | software | Mantém o `MANUAL` intacto no início de `system_prompt()` e move a data/hora para o final, preservando o prefixo com 1.024+ tokens e a feature de 12/08 (INC-04). |
| [0004 — Defesa contra conteúdo hostil](docs/adr/0004-defesa-conteudo-hostil.md) | solução | Sanitiza na ingestão (`422` se esvaziar), sanitiza chunks recuperados (exceto `employee_block`) e aplica guardrail na saída de modelo/cache sem cachear respostas bloqueadas (INC-05). |
| [0005 — Telemetria, captura e redação](docs/adr/0005-telemetria-captura-e-redacao.md) | corporativa | Collector como intermediário único para o Jaeger, spans por etapa com atributos GenAI, captura de conteúdo controlada por `APP_ENV` e redação OTTL de CPF/salário no Collector (INC-06). |
| [0006 — Regras do gate pareado](docs/adr/0006-regras-do-gate-pareado.md) | corporativa | Comparação pareada item a item contra `v1-baseline.json`, regras explícitas de reprovação (inclusive removidos e `ERROR`) e execução automática no GitHub Actions. |
