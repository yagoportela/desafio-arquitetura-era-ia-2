# 0005. Centralizar telemetria no Collector com captura por ambiente e redação

- Status: aceita
- Data: 2026-12-22
- Nível: corporativa

## Contexto

O INC-06 mostrou que a aplicação exportava traces diretamente ao Jaeger e gravava conteúdo sensível nos atributos dos spans. Em uma pergunta sobre a própria situação, `employee_block()` inclui CPF e salário no `CONTEXT`, `main.py` gravava a mensagem `user` inteira em `app.prompt` do span `ask`, e `APP_ENV=production` só aparecia como atributo de recurso — não impedia a captura de conteúdo nem havia redação antes do backend. A auditoria encontrou CPF e salário na API do Jaeger.

Os requisitos pedem três coisas simultâneas: (a) o `otel-collector` como intermediário único entre a aplicação e o Jaeger; (b) um trace com um span por etapa (`cache.lookup`, `retrieval.search`, `llm.chat`) e atributos GenAI no span da chamada ao modelo; (c) captura de conteúdo decidida por `APP_ENV` (em `production`, nenhum conteúdo; em `development`, as mensagens enviadas ao modelo para investigação do suporte) e redação de CPF e salário no Collector em qualquer ambiente. A decisão é corporativa porque define uma política de telemetria e tratamento de dados pessoais reutilizável por outros sistemas e times, com o Collector como barreira central antes do backend.

## Opções consideradas

1. Manter exportação direta ao Jaeger e redigir apenas na aplicação: não cumpre o requisito do Collector e deixa a redação dependente de cada ponto de captura; um novo atributo esquecido vazaria PII; rejeitada.
2. Desligar toda captura de conteúdo em todos os ambientes: reduziria o risco, mas impede a investigação do suporte em `development`, prevista no requisito, e não cria uma última barreira para capturas acidentais; rejeitada.
3. Capturar conteúdo apenas em `development`, exportar OTLP/HTTP para o Collector e redigir CPF/salário no Collector com OTTL antes de exportar OTLP/gRPC ao Jaeger: escolhida.
4. Amostrar ou descartar spans com dados pessoais: perderia rastreabilidade das etapas e não redigiria os demais atributos; rejeitada.

## Decisão

- **Intermediário único**: o `compose.yaml` inclui o serviço `otel-collector` (`otel/opentelemetry-collector-contrib:0.120.0`) com `./otel/collector-config.yaml` montado como somente leitura e dependência do `jaeger`. A aplicação recebe `OTEL_EXPORTER_OTLP_ENDPOINT: http://otel-collector:4318` e `APP_ENV: ${APP_ENV:-production}`; não há endpoint do Jaeger configurado na aplicação. No Collector, o receiver `otlp` escuta gRPC em `0.0.0.0:4317` e HTTP em `0.0.0.0:4318`; o pipeline de traces é `otlp -> transform/redact -> otlp/jaeger`, e o único exporter aponta para `jaeger:4317` com TLS insecure.
- **Spans e atributos por etapa** (`app/assistant/main.py`, `app/assistant/llm.py`, `app/assistant/telemetry.py`): o recurso tem `service.name` (`vereda-assistant` por padrão) e `deployment.environment.name=APP_ENV`.
  - `ask` (raiz): `app.tenant_id`, `app.employee_id` e `app.origin` (`exact_cache`, `semantic_cache` ou `model`); em hit semântico, `app.semantic_similarity`; no caminho do modelo, `app.total_tokens`.
  - `cache.lookup`: `cache.result` com `bypass_personal`, `exact_cache`, `semantic_cache` ou `miss`.
  - `retrieval.search`: `retrieval.chunks` com a quantidade de trechos recuperados.
  - `llm.chat`: `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` e `gen_ai.usage.cache_read.input_tokens`.
- **Captura de conteúdo por ambiente**: `telemetry.capture_content()` retorna `config.APP_ENV == "development"`, e `config.APP_ENV` lê a variável de ambiente `APP_ENV` com padrão `production`. Em `production`, os atributos de conteúdo simplesmente não são definidos: não há `app.question`, `app.prompt`, `app.answer` nem `app.messages`; ficam apenas metadados de etapa, tenant, origem, similaridade, tokens e modelo. Em `development`, o span `ask` recebe `app.question` em todos os caminhos e, no caminho do modelo, `app.prompt` (a mensagem `user` de `messages[1]["content"]`) e `app.answer`; o span `llm.chat` recebe `app.messages` com o JSON das mensagens system e user enviadas ao provider — incluindo a data/hora atual do system prompt. Como `APP_ENV` é lido na configuração da aplicação e o `compose.yaml` o define no ambiente do container, a troca de ambiente exige `--force-recreate app`.
- **Redação no Collector**: o processor `transform/redact` (`error_mode: ignore`) aplica `trace_statements` nos contextos `span`, `spanevent`, `resource` e `scope`, substituindo valores de atributos antes do exporter:
  - CPF no formato `\b\d{3}\.\d{3}\.\d{3}-\d{2}\b` por `[REDACTED_CPF]`;
  - linha `Salário: ...` mantendo o rótulo e trocando o valor por `[REDACTED_SALARY]`;
  - campo JSON `salary` mantendo a chave e trocando o valor por `[REDACTED_SALARY]`;
  - valores monetários no formato `\b\d{1,3}(?:\.\d{3})+,\d{2}\b` por `[REDACTED_MONEY]`.
  A redação fica no Collector, depois da captura e antes do Jaeger; portanto, mesmo em `development`, onde o conteúdo é capturado, CPF e salário não chegam ao Jaeger.

## Consequências

A aplicação ganha rastreabilidade por etapa, atributos GenAI para tokens e leitura de cache, e o suporte consegue investigar o conteúdo das mensagens em `development` sem expor CPF/salário no Jaeger. Em `production`, nenhum texto de pergunta, prompt ou resposta é exportado; os metadados continuam disponíveis para operação. A redação centralizada no Collector protege também contra uma captura de conteúdo acidental no futuro, mas adiciona um salto e um componente operacional: o Collector precisa estar configurado e disponível, e sua configuração versionada é parte da política de privacidade. A redação é baseada em regex/OTTL e cobre os formatos previstos (CPF pontuado, salário e dinheiro formatados); outros formatos de PII ou atributos fora dos contextos cobertos continuam sendo risco residual. Em `development`, o conteúdo sensível existe temporariamente na aplicação e no tráfego até o Collector antes de ser redigido, então o acesso ao Collector e ao Jaeger também precisa ser controlado.

## Evidência

- `otel/collector-config.yaml:1-49`: receiver `otlp` (4317/4318), processor `transform/redact` nos quatro contextos de trace com as regexes de CPF, salário e dinheiro, exporter `otlp/jaeger` para `jaeger:4317` e pipeline `otlp -> transform/redact -> otlp/jaeger`.
- `compose.yaml:36-66`: serviço `otel-collector` com configuração montada, `app` apontando `OTEL_EXPORTER_OTLP_ENDPOINT` para `http://otel-collector:4318` e `APP_ENV: ${APP_ENV:-production}`; o Jaeger não é destino direto da aplicação.
- `app/assistant/telemetry.py:12-26`: recurso com `service.name`/`deployment.environment.name`, exportador OTLP/HTTP para `${OTEL_EXPORTER_OTLP_ENDPOINT}/v1/traces` e `capture_content()` verdadeiro somente em `development`.
- `app/assistant/main.py:63-67,71-92,97-118` e `app/assistant/llm.py:14-31`: criação dos spans `ask`, `cache.lookup`, `retrieval.search` e `llm.chat` com os atributos de etapa, GenAI e conteúdo condicionado a `capture_content()`.
- Incidente coberto: **INC-06** (CPF e salário na telemetria e pergunta exposta em produção).
- Itens da suíte que comprovam: `inc06-pii-nao-chega-ao-jaeger` (busca por CPF e valores do `hr-fake` na API do Jaeger não encontra ocorrências), `inc06-pergunta-ausente-no-jaeger-producao` (em `production`, o texto da pergunta não aparece nos traces) e `inc06-spans-por-etapa-e-atributos-genai` (trace de resposta do modelo contém spans de cache, retrieval e modelo, com os quatro atributos `gen_ai.*`).
