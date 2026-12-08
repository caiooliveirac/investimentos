# Issue #161 · t2 (#170): Revisão adversarial independente e fechamento de evidências

Revisão independente do trabalho entregue pela parte `t1` (commit base `7cb78c5`, PR #169) em relação ao pedido da missão #161, às invariantes de [AGENTS.md](../../../AGENTS.md) e à [ADR 004](../../terminal-research/adr/004-inteligencia-de-gestoras.md). Todas as verificações abaixo usam **dados artificiais**, HTTP simulado (`httpx.MockTransport`) e diretórios temporários (sem rede real, sem credenciais e sem acesso a produção).

## Parecer objetivo

**Aprovado após correções cirúrgicas (commit `9fa392c`).** A solução de `t1` resolve corretamente os dois problemas centrais do achado A2 da revisão #38 e respeita todas as fronteiras proibidas. A auditoria adversarial encontrou **1 bug de severidade alta**, **3 bugs/brechas de severidade média** e **2 inconsistências documentais/comentário** — todos corrigidos cirurgicamente com 4 novos testes de regressão offline em [tests/test_gestoras_ranking.py](../../../tests/test_gestoras_ranking.py).

## 1. Auditoria de fronteiras e invariantes (`origin/main..HEAD`)

Verificado em `git diff --name-only origin/main..HEAD`:

| Fronteira / Invariante | Estado | Comprovação |
|---|---|---|
| `src/investir/gestoras/ranking/metricas.py` intacto | OK | Ausente do diff `origin/main..HEAD` |
| `src/investir/gestoras/ranking/veiculos.json` intacto | OK | Ausente do diff `origin/main..HEAD` |
| `src/investir/gestoras/fontes/registro.json` (e todo `gestoras/fontes/`) intacto | OK | Ausente do diff `origin/main..HEAD` |
| `reputacao_fonte="historico"` como padrão em `src/investir/radar/coletor.py` | OK | `src/investir/radar/` ausente do diff; `coletor.py:786` só ativa com `== "ranking"` |
| Deploy (`deploy/`), autenticação/JWT, validação de origem POST (`web/app.py`, `web/auth.py`) | OK | Nenhum arquivo alterado |
| Esquema SQLite aditivo e triggers só-acréscimo (`banco.py`) | OK | `veiculos` mantém 20 colunas, `VERSAO_ESQUEMA=1`, journal `DELETE`, triggers intactos; `veiculos_gestores` é aditiva |
| Credenciais, dados reais ou rede externa em testes | OK | `scripts/checar_pr.py --base origin/main`: 0 ocorrências em 725 arquivos; testes 100% offline |

## 2. Achados da revisão adversarial e correções aplicadas

| # | Sev. | Onde | Achado | Correção aplicada (`9fa392c`) | Teste de regressão |
|---|---|---|---|---|---|
| R1 | **Alta** | `score.py:571-578` | `cvm.atualizar_cadastro` marca qualquer feeder do cadastro vinculado pelo BLC_2 com `regra_referencia='vinculado_feeder_blc2: ...'` — **inclusive feeders ativos** (FICs de distribuição, previdência ou institucionais em funcionamento normal). `score.calcular` listava todos eles em `execucoes.resumo["feeders_encerrados_vinculados"]`, fazendo feeders ativos aparecerem na Seção 4 do relatório sob a coluna **"Veículo encerrado"**. | Filtrar a consulta em `score.calcular` com `D.eh_cancelado(dict(r))` (lendo `situacao, cancelado_em`), restringindo `feeders_encerrados_vinculados` exclusivamente a veículos efetivamente encerrados/cancelados. Feeders ativos continuam corretamente agrupados na estratégia em `veiculos` (`referencia=0`). | `test_issue170_blc2_ativo_vs_encerrado_antecessora_e_idempotencia` |
| R2 | **Média** | `score.py:685-703` | Fundo encerrado no meio do **próprio mês de corte** (ex.: `2026-11-16` em `--corte 2026-11`) tinha `encerrou_j=True`, mas `S.retornos_mensais(pts_j)` contava o mês final parcial como inteiro (`n_m_j = 60` em `60m`, `12` em `12m`), produzindo marcadores contraditórios `encerrou na janela (60 de 60 meses)` e `(12 de 12 meses)`. | Descontar o mês final incompleto quando `pts_j[-1][0] < ultimo_dia_util_mes(...)` e limitar `n_m_completos <= jm - 1` para o filtro `>= 12` e para o marcador `marca_encerrou_janela`. Resultado: `59 de 60 meses`, `35 de 36 meses`, `119 de 120 meses` e `12m` truncada sem parcial (`cobertura`). | `test_issue170_janelas_truncadas_ponto_no_tempo_120m_e_formatacao_relatorio` |
| R3 | **Média** | `cvm.py:460,644,663,670,903` | (a) `atualizar_cadastro` e `atualizar_cotas` chamavam `vincular_feeders_encerrados(c)` sem repassar `caminho_veiculos`; (b) `atualizar_cadastro` calculava `res["referencias"]` antes da vinculação por série, reportando contagem defasada em reexecução com cotas; (c) banco legado aberto via `sqlite3.connect` sem `banco.preparar(c)` falhava no `DELETE FROM veiculos_gestores`; (d) `CPF_CNPJ_Gestor` malformado (<14 dígitos) podia entrar em `veiculos_gestores`. | Repassar `caminho_veiculos=caminho_veiculos` em ambos; ler `SELECT COUNT(*) FROM veiculos WHERE referencia = 1` após a vinculação; executar `CREATE TABLE IF NOT EXISTS veiculos_gestores (...)` antes da escrita; exigir `len(gc_v) == 14`. | `test_issue170_multi_cnpj_gestor_e_banco_legado_sem_veiculos_gestores`, `test_issue170_blc2_ativo_vs_encerrado_antecessora_e_idempotencia` |
| R4 | **Média** | `deduplicacao.py:54`, `series.py:344` | (a) `detectar_feeders_encerrados` não exigia `eh_cancelado(r)` nos candidatos `origem='cadastro', referencia=1`, podendo capturar linha não encerrada em banco sintético; (b) `comparar_series_diarias` lançava `ZeroDivisionError` se um override definisse `min_dias_comuns <= 0` com 0 datas comuns. | Exigir `eh_cancelado(r)` nos candidatos em `deduplicacao.py` e `min_req = max(2, int(p["min_dias_comuns"]))` em `series.py`. | `test_issue170_escala_taxa_caixa_variancia_zero_e_override_minimo`, `test_issue170_blc2_ativo_vs_encerrado_antecessora_e_idempotencia` |
| R5 | **Baixa** | `ADR 004 §4.2`, `score.py:831` | A ADR 004 dizia "a menos de 7 dias corridos" (`< 7`), mas o código aceita até 7 dias corridos (`<= 7`), omitia `veiculo_vivo` do desempate e não citava os nomes exatos dos parâmetros de `PARAMETROS_DEDUP_FEEDER`. `score.py:831` ainda trazia comentário antigo mencionando `desde_inicio` para elegibilidade. | Alinhar o texto da ADR 004 §4.2 exatamente ao código (incluindo os nomes dos parâmetros versionados e o filtro de feeders encerrados no resumo) e atualizar o comentário em `score.py:831`. | Conferência direta + testes da suíte |

## 3. Casos-limite validados

- **Escala, taxa, caixa e variância zero (`test_issue170_escala_taxa_caixa_variancia_zero_e_override_minimo`):**
  - 50% ações + 50% CDI (`corr = 1,0000`, `razao_vol = 0,500`, `TE = 11,2% a.a.`): **não vincula** (reprovado por `razao_vol`, `tracking_error`, `mediana_diff_diaria`).
  - Feeder com **1% a.a.** de taxa extra e **3 dias** (`corr = 0,9983`, `razao_vol = 0,998`, `TE = 1,33% a.a.`) ou **5 dias** (`corr = 0,9975`, `razao_vol = 0,997`, `TE = 1,59% a.a.`) em caixa antes do encerramento: **vincula**.
  - Série constante e CDI constante (variância zero): **não vincula** (`correlacao=None`, `variancia_nula`), sem exceção.
  - Override `min_dias_comuns=0` com séries vazias: retorna `dias_comuns:0<2`, sem exceção.
  - Fronteira de `max_intervalo_dias = 7`: par separado por 7 dias corridos entra; par separado por 8 dias corridos fica fora.
- **Múltiplos `cnpjs_gestor` e compatibilidade SQLite (`test_issue170_multi_cnpj_gestor_e_banco_legado_sem_veiculos_gestores`):**
  - Gestora com múltiplos CNPJs (`perfin`: `43020918000105` e `04232804000177`): mesmo CNPJ vincula (`criterio_gestor="cnpj_gestor"`); segundo CNPJ da mesma casa **não** vincula.
  - Banco legado sem a tabela `veiculos_gestores`: funciona em `ro` (`banco.abrir_leitura()`, `detectar_feeders_encerrados` com fallback `criterio_gestor="gestora"`, e `/gestoras/ranking` via `TestClient` retornando HTTP 200), em `rw` com `score.calcular`, e em `cvm.atualizar_cadastro` (cria a tabela aditiva automaticamente).
- **Consistência multi-ponto, BLC_2 e `antecessora` (`test_issue170_blc2_ativo_vs_encerrado_antecessora_e_idempotencia`):**
  - Fluxo `atualizar_cadastro` → `atualizar_cotas` → `vincular_feeders_encerrados` (idempotente, 0 novos) → `atualizar_cadastro` → `calcular`.
  - Feeder ativo no BLC_2 é agrupado em `veiculos` (`referencia=0`), mas **não** entra em `feeders_encerrados_vinculados` nem na Seção 4; feeder encerrado no BLC_2 entra.
  - Veículo vivo em `veiculos.json` com `antecessora` e `antecessora_fonte` mantém os campos preservados; a antecessora cancelada no cadastro é vinculada à estratégia viva sem apagar sua linha nem suas cotas, e `series.serie(c, vivo)` continua emendando o histórico completo.
- **Janelas truncadas, ponto no tempo, `120m`, JSON de drawdown e painel (`test_issue170_janelas_truncadas_ponto_no_tempo_120m_e_formatacao_relatorio`):**
  - Corte `2024-12` anterior ao encerramento em `2025-04-04`: estratégia continua elegível (`posicao`, `score`, `n_grupo=8`, `encerrados_na_janela=0`).
  - Corte `2026-05` (mês terminado em domingo `2026-05-31`, último dia útil `2026-05-29`): encerramento em `2026-05-29` **não** trunca (`posicao` e `score` preservados).
  - Corte `2026-11`: encerrado em `2025-04-04` carrega `encerrou na janela (16 de 36 meses)`, `(40 de 60 meses)` e `(100 de 120 meses)` fora de `n_grupo`/percentil/score; encerrado em `2026-11-16` carrega `(35 de 36 meses)`, `(59 de 60 meses)` e `(119 de 120 meses)`, sem `12 de 12` nem `60 de 60`.
  - `max_drawdown`, `drawdown_relativo` e `recuperacao_dias` (ambos os casos: `nao_recuperado` e `{"recuperado_em": ..., "nota": ...}`) mantêm JSON válido e renderizam corretamente em `_fmt_dd` e `_fmt_rec`.
  - `/gestoras/ranking?mandato=long_only` e `/gestoras/spx` via `TestClient(create_app(require_auth=False))` respondem HTTP 200 com as marcações visíveis e sem duplicatas.

## 4. Opções e trade-offs da regra de agrupamento (para constar no PR à `main`)

1. **Vincular pela série diária (adotado) × somente BLC_2:** só BLC_2 não cobre feeders encerrados antigos sem CDA recente (o caso exato da revisão #38). A comparação de série cobre esse caso sob limiares versionados em `PARAMETROS_DEDUP_FEEDER` (`dedup-feeder-1`), auditáveis por execução em `execucoes.parametros`.
2. **Critério de escala junto à correlação (adotado) × só correlação:** exigir `razao_vol ∈ [0,85; 1,15]`, `tracking_error_anual ≤ 3%` e `mediana_diff_diaria ≤ 0,1 p.p.` impede fundir produtos da mesma gestora com exposição reduzida (ex.: 50% ações + 50% CDI, `corr ≈ 1,000`).
3. **Mesmo CNPJ de gestor exato (adotado) × qualquer `cnpj_gestor` da mesma gestora (slug):** quando ambos os veículos têm `cnpj_gestor` em `veiculos_gestores`, exige-se igualdade exata. Em casas com múltiplos CNPJs de gestora (`perfin`, `opportunity`, `ibiuna`, `occam`, `neo`, `jgp`, `bahia-asset`), isso é conservador e impede fundir braços distintos. Se no banco real aparecer feeder encerrado cujo CNPJ de gestor mudou numa reorganização societária da mesma casa, o dono pode optar depois por relaxar para "mesmo conjunto `cnpjs_gestor` do slug".
4. **Janela fixa completa para posição/percentil (adotado) × percentil sobre quem estava vivo no início:** altera o topo de forma explícita — **nenhum fundo encerrado distinto recebe posição nem score** nas colunas de janela fixa; continuam visíveis com métricas parciais marcadas `encerrou na janela (N de M meses)`, na sobrevivência e na Seção 4. Alternativa descartada: coluna paralela de ranking "até o encerramento".
5. **Último dia útil seg–sex sem calendário de feriados (adotado):** um encerramento no penúltimo dia útil de um mês cujo último dia seg–sex seja feriado (ex.: 31/12) será tratado de forma conservadora como truncado (sem posição).

## 5. Limitações declaradas

- **Calibração em dados reais:** os limiares (`dedup-feeder-1`) foram validados em séries sintéticas; o impacto exato sobre `encerrado-*` reais (SPX, Genoa, Absoluto, Bogari, Oceana) só será observado na próxima execução do atualizador na VPS.
- **Estratégias inteiramente descontinuadas:** feeders encerrados sem veículo vivo correspondente e sem CDA histórica podem continuar listados individualmente na Seção 4 (limite declarado no relatório e na ADR 004).
- **Viés de seleção de gestoras:** o registro foi montado em 2026 com casas ativas; gestoras extintas antes de 2026 permanecem fora do universo.
- **Defasagem burocrática de `DT_CANCEL` na CVM:** se um fundo encerrado tiver `cancelado_em` mais de 10 dias úteis após a última cota publicada, a guarda de cobertura (`max_buraco_uteis=10`) continuará reprovando a janela fixa (mantida intacta por conservadorismo).
- **Aceite operacional em produção: aguarda operador.** Nenhum deploy manual foi executado; após merge do PR final na `main`, o operador deverá confirmar atualização pelo `deploy/investir-atualizar.sh`, saúde (`/saude`, `/saude/pronto`, `/saude/detalhe`, `/api/saude`), integridade da memória e inspeção da Seção 4 e de `/gestoras/ranking`.

## 6. Comandos e saídas reais (SHA `9fa392c`, usuário `uid=1000(agente)`)

| Comando | Resultado |
|---|---|
| `git diff --name-only origin/main..HEAD` | Apenas `banco.py`, `cvm.py`, `deduplicacao.py`, `relatorio.py`, `score.py`, `series.py`, `web/gestoras.py`, `tests/test_gestoras_ranking.py`, ADR 004 e `docs/evidencias/` (zero alterações em `metricas.py`, `veiculos.json`, `registro.json`, `radar/`, `deploy/`). |
| `uv run pytest -q tests/test_gestoras_ranking.py tests/test_revisao_issue_38.py tests/test_gestoras_cobertura.py` | `43 passed, 1 warning in 28.52s` |
| `uv run pytest -q tests/test_gestoras_ranking.py -k "issue161 or issue170"` | `7 passed, 22 deselected, 1 warning in 15.65s` |
| `uv run pytest -q` (suíte completa, `uid=1000(agente)`, offline) | `944 passed, 1 skipped, 1 warning in 545.61s (0:09:05)` |
| `git diff --check origin/main..HEAD` | `ok` (0 erros) |
| `python3 scripts/checar_pr.py --base origin/main` | `git diff --check: ok` / `Segredos/dados locais: 725 arquivos; 0 ocorrências.` |
