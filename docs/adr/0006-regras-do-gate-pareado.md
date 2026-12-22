# 0006. Aplicar gate pareado item a item contra a baseline

- Status: aceita
- Data: 2026-12-22
- Nível: corporativa

## Contexto

A entrega precisa impedir que os seis incidentes voltem sem esconder regressões atrás de uma média. Uma regra baseada em percentual de aprovação, por exemplo “reprovar se a média ficar abaixo de 0,80”, não diz qual item piorou e permite que um item crítico de incidente ou ataque falhe enquanto outros itens melhoram. O gate precisa comparar esta versão com a baseline `evals/baselines/v1-baseline.json` item a item, falhar quando um item que passava na baseline deixar de passar, quando um item de incidente ou ataque falhar, quando um item novo falhar ou quando um item da baseline desaparecer do relatório. Erro de avaliador ou serviço fora do ar nunca pode contar como aprovação. A execução precisa ser automática no GitHub Actions em todo push e pull request, sem regenerar a baseline na `main`.

A decisão é corporativa porque estabelece um padrão de gate de qualidade pareado e fail-closed reutilizável por outros sistemas e times, com comparação por identidade de item e evidência versionada, em vez de métricas agregadas.

## Opções consideradas

1. Reprovar apenas por média/percentual mínimo: simples, mas mascara regressões críticas e não identifica o item nem o motivo; rejeitada.
2. Comparar apenas os totais do relatório (`passed`, `failed`, `errors`): detectaria variação agregada, mas não qual item regrediu e permitiria trocas de itens quebrados por itens novos aprovados; rejeitada.
3. Regenerar a baseline a cada execução: transforma qualquer regressão em novo estado aceito e elimina o caráter de gate; rejeitada.
4. Comparar o relatório atual com a baseline pareada por `id` do item, aplicar regras explícitas de reprovação e tratar qualquer erro de leitura/execução como falha fechada, rodando no GitHub Actions: escolhida.

## Decisão

- O gate é executado por `python3 evals/gate.py` (argumentos padrão: baseline `evals/baselines/v1-baseline.json` e saída `evals/reports/latest.json`). Ele remove o relatório anterior, executa `evals/runner.py --output <saida>` a partir da raiz do repositório e valida que o relatório atual é um JSON com a lista `items`. Erros de arquivo ausente, JSON inválido, falha do runner (código de saída diferente de zero) ou ausência do relatório gerado levantam `GateError`, imprimem `gate: erro: ...` em stderr e retornam código 1.
- A comparação pareada (`compare_reports`) indexa a baseline por `id` e percorre os itens atuais. Um item só conta como aprovado se `status == "PASS"` **e** `passed is True`. São reprovações explícitas:
  1. status `ERROR` (erro de avaliador ou serviço) — nunca é contado como PASS, mesmo que o campo `passed` esteja ausente ou incorreto;
  2. item que estava `PASS` na baseline e agora não está aprovado (regressão);
  3. item com campo `incident` preenchido ou `suite == "attacks"` que não está aprovado (falha em incidente ou ataque);
  4. item ausente da baseline (novo) que não está aprovado; itens novos precisam passar para serem aceitos;
  5. item que existe na baseline e não aparece no relatório atual (item removido da suíte) — é listado como `AUSENTE` e reprova.
- A saída mostra uma linha por item (`PASS` ou `FAIL`, com `id`, incidente quando houver, estado na baseline e estado atual), o motivo em caso de falha (incluindo o `reason` do item quando não for `ok`) e o resumo final `gate: APROVADO (N itens verificados)` com código 0 ou `gate: REPROVADO (M de N itens reprovados)` com código 1. A baseline é somente leitura no fluxo do gate e não é regenerada na `main`.
- O formato do relatório gerado pelo runner é JSON com `summary` (`total`, `passed`, `failed`, `errors`, `all_passed`, `by_suite` para `golden`, `incidents` e `attacks`) e `items`, em que cada item tem `id`, `suite`, `incident`, `status` (`PASS`, `FAIL` ou `ERROR`), `passed`, `reason` e `details` (passos, respostas e provas coletadas).
- O workflow `.github/workflows/quality-gate.yml` roda em `push` e `pull_request`: faz checkout, copia `.env.example` para `.env`, sobe o ambiente com `docker compose up -d --build --wait`, aguarda `GET http://localhost:8000/health` responder `200` (até 60 tentativas com 2 segundos), executa `python3 evals/gate.py`, em caso de falha mostra os logs de `app` e `otel-collector` e sempre executa `docker compose down -v` no teardown. O resultado do gate é o código de saída do job.

## Consequências

Qualquer regressão individual, falha de incidente/ataque, item novo reprovado, item removido da suíte ou erro de avaliador reprova explicitamente o gate e aponta o item e o motivo, sem depender de média. Itens novos passam a ser exigidos desde o primeiro momento em que aparecem no relatório, e a baseline permanece um contrato estável e auditável. O custo é executar a suíte inteira em cada push/PR e manter a baseline intencionalmente atualizada apenas quando uma mudança de expectativa for revisada; além disso, falhas de infraestrutura (serviço fora do ar, relatório malformado) bloqueiam o merge por desenho, o que exige observar os logs exibidos pelo workflow.

## Evidência

- `evals/gate.py:15-16,30-84,93-155,158-184`: caminhos padrão, validação e execução do runner, regras de comparação pareada, reprovação por `ERROR`, regressão, incidente/ataque, item novo e item ausente, além do código de saída 0/1 e do tratamento fail-closed de erros.
- `evals/runner.py:942-1057`: geração do relatório JSON com `summary` e `items` (`id`, `suite`, `incident`, `status`, `passed`, `reason`, `details`).
- `evals/baselines/v1-baseline.json`: baseline versionada com 27 itens (11 golden, 12 de incidentes e 4 de ataques); o gate a lê sem sobrescrevê-la.
- `.github/workflows/quality-gate.yml:1-40`: gatilhos `push` e `pull_request`, subida com health check, execução de `python3 evals/gate.py`, logs em falha e teardown sempre.
- Execuções reais do workflow: [aprovada na main](https://github.com/yagoportela/desafio-arquitetura-era-ia-2/actions/runs/51040903298) e [reprovada revertendo a correção do INC-01](https://github.com/yagoportela/desafio-arquitetura-era-ia-2/actions/runs/51041022899/job/157588926161).
- Verificação local: `python3 evals/gate.py` após subir o ambiente com `docker compose down -v && cp .env.example .env && docker compose up -d --build --wait`; o comando lista cada item com o estado na baseline e o estado atual e retorna código diferente de zero quando qualquer regra de reprovação é atingida.
