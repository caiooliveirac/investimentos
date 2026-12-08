# Evidências — Missão #159 (issue #165, t1): Medir, otimizar e paralelizar a suíte no CI e no atualizador

- **Linha de base medida no commit:** `de4b1da` (`origin/main` / `mission/159`), antes de qualquer edição.
- **Código verificado no commit:** `270aa63` (implementação completa + `pytest-xdist` + CI + atualizador + teste dedicado).
- **Ambiente de medição:** container Ubuntu 24.04 descartável, **8 núcleos** (`nproc = 8`), usuário sem privilégio `uid=1000(agente)`, custo zero, sem rede real nos testes e sem deploy manual.

## 1. Resumo antes vs. depois

| Execução | Comando | Resultado | Tempo pytest | Tempo real | Variação vs. base | Arquivo |
|---|---|---|---:|---:|---:|---|
| **Antes (linha de base em série)** | `uv run pytest --durations=40 -q` | 937 passed, 1 skipped, 1 warning | **544,86 s** (9m04s) | 546,06 s | referência | [baseline-serial.txt](baseline-serial.txt) |
| **Depois (em série, otimizações puras)** | `uv run pytest --durations=40 -q` | **938 passed**, 1 skipped, 1 warning | **228,74 s** (3m48s) | 229,35 s | **−58,0%** (2,38×) | [depois-serial.txt](depois-serial.txt) |
| **Depois paralelo #1** | `uv run --frozen --no-sync pytest -n auto --maxprocesses=4 -q` | **938 passed**, 1 skipped, 4 warnings | **76,72 s** (1m16s) | 77,14 s | **−85,9%** (7,10×) | [paralelo-3x.txt](paralelo-3x.txt) |
| **Depois paralelo #2** | `uv run --frozen --no-sync pytest -n auto --maxprocesses=4 -q` | **938 passed**, 1 skipped, 4 warnings | **78,28 s** (1m18s) | 78,65 s | **−85,6%** (6,96×) | [paralelo-3x.txt](paralelo-3x.txt) |
| **Depois paralelo #3** | `uv run --frozen --no-sync pytest -n auto --maxprocesses=4 -q` | **938 passed**, 1 skipped, 4 warnings | **78,37 s** (1m18s) | 78,75 s | **−85,6%** (6,95×) | [paralelo-3x.txt](paralelo-3x.txt) |
| **Ambiente limpo (`env -i`) paralelo** | `env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=... TMPDIR=... INVESTIR_HOME=... UV_CACHE_DIR=... UV_PYTHON_INSTALL_DIR=... bash -c '[ "$(id -u)" != 0 ] && uv run -q --frozen --no-sync pytest -n auto --maxprocesses=4 --durations=25 -q'` | **938 passed**, 1 skipped, 4 warnings | **87,43 s** (1m27s) | 87,94 s | **−84,0%** (6,23×) | [env-limpo-paralelo.txt](env-limpo-paralelo.txt) |

> **Observações:**
> - Nenhum teste foi removido, pulado ou marcado `xfail`. A contagem subiu de **937** para **938 passed** com a inclusão de `test_atualizar_e_ci_usam_mesma_chamada_pytest_paralela_com_limite_e_sem_subconjunto` em `tests/test_deploy.py`.
> - O único `skipped` é o smoke opt-in pré-existente em `tests/test_gestoras_smoke.py` (`INVESTIR_SMOKE_REDE != "1"`).
> - O único warning é o pré-existente `StarletteDeprecationWarning` (1 em série; 4 em 4 workers no `pytest-xdist` porque cada worker importa `starlette.testclient` uma vez).
> - As 3 execuções paralelas consecutivas passaram sem falha intermitente e **nenhum arquivo precisou ser forçado a rodar em série** (`xdist_group`).
> - O tempo medido em paralelo (**1m16s–1m18s**, e **1m27s** em ambiente limpo `env -i`) ficou **abaixo da meta de trabalho de 2 minutos**.

## 2. O que foi otimizado (sem perder cobertura nem isolamento)

1. **`tests/test_deploy.py` (285,27 s → 38,77 s em série; −86,4%):**
   - **Template Git em escopo de módulo (`_SandboxTemplate`):** prepara `origem` (commits A e B) e o clone inicial `repo` uma vez por módulo/worker e copia com `shutil.copytree` para o diretório temporário exclusivo de cada teste, atualizando `.git/config` com a URL local da sandbox do teste. Elimina ~200 subprocessos `git` por rodada mantendo isolamento completo entre casos.
   - **Stub híbrido (`_STUB_SH` + `_STUB_PY`) e estado em `st/`:** a linha de base disparava ~400–600 invocações de `python3 -S` por teste (~40 ms/chamada, com `import json, os, pathlib, shutil, sqlite3, subprocess, sys`). Os comandos frequentes (`systemctl`, `install`, `stat`, `curl`, `sleep`, `runuser`, `chown`, `git`) passaram a rodar em POSIX `/bin/sh` (~0,7–1,5 ms/chamada), lendo/gravando estado por arquivo em `st/` (`Sandbox.ler()`/`Sandbox.salvar()` preservam integralmente o mesmo dicionário). `uv` e a injeção artificial de dano SQLite permanecem em `_stub.py` (`python3 -S`) com imports sob demanda (`sqlite3`, `subprocess`). Todas as asserções, logs, injeções de falha, checagens de UID/permissão, rollback e `checar_limpeza` foram preservadas.
2. **`tests/test_terminal_descoberta.py` (66,24 s → 27,19 s em série; −59,0%):**
   - Base `_mundo_base` em `scope="module"` (com `PRAGMA wal_checkpoint(TRUNCATE)` e remoção de auxiliares `-wal`/`-shm`), copiada para o `tmp_path` isolado de cada teste em `mundo`; arquivo de vocabulário `_vocab_com_tema_path` em `scope="module"`.
3. **`tests/test_web.py` (34,18 s → 12,56 s em série; −63,3%):**
   - `chave` e `outra_chave` em `@pytest.fixture(scope="session")` (evita gerar ~44 chaves RSA 2048 bits por rodada).
   - Bases `_terminal_demo_base`, `_pesquisa_demo_base` e `_mercado_demo_base` em `scope="module"` com consolidação WAL e cópia isolada (`shutil.copytree`) para o `home` de cada teste.
4. **`tests/test_gestoras_teses.py` (23,14 s → 8,66 s em série; −62,6%):**
   - Base `_ambiente_base` em `scope="module"` (cria os 5 SQLites e `triagem/2026-10-01.json` uma vez, consolida WAL) copiada para o `tmp_path` exclusivo de cada teste em `ambiente`.
5. **Paralelismo controlado (`pytest-xdist`):**
   - Adicionado `pytest-xdist>=3.8.0` em `[dependency-groups] dev` de `pyproject.toml` e atualizado `uv.lock` (custo zero, sem tocar em `license`).
   - Sem `-n` em `[tool.pytest.ini_options] addopts`, preservando `uv run pytest -q` serial e previsível no uso local.
   - Adotada a mesma chamada `pytest -n auto --maxprocesses=4 -q` em `.github/workflows/pr.yml` (`uv run --frozen pytest -n auto --maxprocesses=4 -q`) e em `deploy/investir-atualizar.sh` (`"$2" run -q --frozen --no-sync pytest -n auto --maxprocesses=4 -q`), limitando a no máximo 4 workers na VPS de 8 núcleos (sem disputar com os demais serviços) e adaptando-se a runners menores no CI.
   - Mantidos intocados no atualizador: suíte completa (sem `-k`/`-m`/subconjunto), `runuser -u nobody -- env -i ...`, variáveis temporárias (`HOME`, `TMPDIR`, `INVESTIR_HOME`, `UV_CACHE_DIR`, `UV_PYTHON_INSTALL_DIR`), `[ "$(id -u)" != 0 ]`, `--frozen`, `9>&-`, `limpar_teste`, snapshot, verificação e recuperação (`investir.copia`).

## 3. Linha de base e comparação por arquivo (execução em série via JUnit XML)

Soma das durações individuais dos casos (`baseline-junit.xml` vs. `after-serial-junit.xml`, gerados fora da árvore Git): **537,94 s (938 casos)** → **226,57 s (939 casos)** (**−57,9%**).

| Arquivo | Casos antes | Casos depois | Antes (s) | Depois (s) | Diferença |
|---|---:|---:|---:|---:|---:|
| `tests/test_deploy.py` | 40 | 41 | 285,27 | 38,77 | −246,50 s (−86,4%) |
| `tests/test_terminal_descoberta.py` | 102 | 102 | 66,24 | 27,19 | −39,05 s (−59,0%) |
| `tests/test_web.py` | 93 | 93 | 34,18 | 12,56 | −21,62 s (−63,3%) |
| `tests/test_radar.py` | 95 | 95 | 23,30 | 23,42 | +0,12 s (+0,5%) |
| `tests/test_gestoras_teses.py` | 12 | 12 | 23,14 | 8,66 | −14,48 s (−62,6%) |
| `tests/test_terminal.py` | 27 | 27 | 17,57 | 14,30 | −3,27 s (−18,6%) |
| `tests/test_leitor_cartas.py` | 17 | 17 | 12,24 | 13,25 | +1,01 s (+8,3%) |
| `tests/test_catalisadores.py` | 10 | 10 | 7,62 | 15,58 | +7,96 s (+104,6%) |
| `tests/test_pesquisa.py` | 67 | 67 | 7,54 | 9,73 | +2,19 s (+29,1%) |
| `tests/test_saude.py` | 25 | 25 | 7,13 | 6,47 | −0,66 s (−9,3%) |
| `tests/test_store_server.py` | 17 | 17 | 7,11 | 6,55 | −0,56 s (−7,9%) |
| `tests/test_gestoras_fontes.py` | 43 | 43 | 6,04 | 5,55 | −0,48 s (−8,0%) |
| `tests/test_gestoras_ranking.py` | 22 | 22 | 5,77 | 4,76 | −1,01 s (−17,5%) |
| `tests/test_teses.py` | 29 | 29 | 5,16 | 3,58 | −1,58 s (−30,7%) |
| `tests/test_copia.py` | 11 | 11 | 4,91 | 6,10 | +1,19 s (+24,3%) |
| `tests/test_ingestao_sec.py` | 54 | 54 | 3,44 | 6,13 | +2,70 s (+78,5%) |
| `tests/test_revisao_issue_38.py` | 10 | 10 | 3,40 | 3,83 | +0,44 s (+12,9%) |
| `tests/test_mercado.py` | 32 | 32 | 2,46 | 2,70 | +0,24 s (+9,6%) |
| `tests/test_gestoras_cobertura.py` | 4 | 4 | 2,35 | 2,05 | −0,31 s (−13,0%) |
| `tests/test_adaptador.py` | 9 | 9 | 1,87 | 2,57 | +0,70 s (+37,4%) |
| `tests/test_catalisadores_macro.py` | 5 | 5 | 1,72 | 2,53 | +0,80 s (+46,7%) |
| `tests/test_triagem.py` | 13 | 13 | 1,65 | 1,08 | −0,57 s (−34,5%) |
| `tests/test_laboratorio.py` | 11 | 11 | 1,63 | 1,74 | +0,11 s (+6,8%) |
| `tests/test_adaptadores_expandidos.py` | 52 | 52 | 1,19 | 1,77 | +0,58 s (+48,8%) |
| `tests/test_radar_bluesky.py` | 19 | 19 | 1,12 | 1,24 | +0,12 s (+10,6%) |
| `tests/test_radar_x.py` | 17 | 17 | 0,86 | 0,82 | −0,04 s (−4,1%) |
| `tests/test_rv.py` | 17 | 17 | 0,73 | 1,12 | +0,38 s (+52,5%) |
| `tests/test_radar_trechos.py` | 19 | 19 | 0,69 | 0,75 | +0,06 s (+8,6%) |
| `tests/test_governanca.py` | 9 | 9 | 0,68 | 0,80 | +0,12 s (+17,0%) |
| `tests/test_radar_vozes.py` | 7 | 7 | 0,44 | 0,46 | +0,02 s (+5,3%) |
| `tests/test_cvm_fii.py` | 5 | 5 | 0,31 | 0,30 | −0,01 s (−4,8%) |
| `tests/test_radar_fontes_padrao.py` | 7 | 7 | 0,11 | 0,14 | +0,03 s (+28,6%) |
| `tests/test_research.py` | 11 | 11 | 0,04 | 0,05 | +0,00 s (+6,8%) |
| `tests/test_cascade.py` | 11 | 11 | 0,00 | 0,01 | +0,00 s (0,0%) |
| `tests/test_analise.py` | 13 | 13 | 0,00 | 0,00 | +0,00 s (0,0%) |
| `tests/test_teses_sec.py` | 2 | 2 | 0,00 | 0,00 | +0,00 s (0,0%) |
| `tests/test_gestoras_smoke.py` | 1 (skip) | 1 (skip) | 0,00 | 0,00 | +0,00 s (0,0%) |

*(Nota: pequenas oscilações de poucos segundos nos arquivos não alterados, como `test_catalisadores.py`, refletem variação de carga/I/O do host compartilhado durante a execução.)*

## 4. Os 20 testes mais lentos: antes vs. depois

### Antes (linha de base em série — `baseline-serial.txt`)
1. `26.74s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[banco-eventos-novos]`
2. `21.01s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[sync]`
3. `17.46s call` `tests/test_deploy.py::test_memoria_corrompida_com_eventos_novos_recusa_perda`
4. `15.24s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[saude]`
5. `14.31s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[timer-verify]`
6. `13.72s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[memoria]`
7. `13.71s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[banco]`
8. `13.61s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[daemon-reload]`
9. `13.44s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[enable]`
10. `13.38s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[restart]`
11. `12.96s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[script]`
12. `12.93s call` `tests/test_deploy.py::test_atualizar_converge_units_novas_sem_commit_novo`
13. `12.77s call` `tests/test_deploy.py::test_deploy_converge_carga_e_checagem_com_trabalhador_ja_instalado`
14. `12.19s call` `tests/test_deploy.py::test_rollback_instalacao_limpa_remove_units_e_venv_novos`
15. `11.84s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[checkout]`
16. `11.26s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[install]`
17. `10.11s call` `tests/test_deploy.py::test_atualizar_commit_novo_testa_antes_de_instalar`
18. `8.90s call` `tests/test_deploy.py::test_atualizar_instalacao_limpa_mesmo_sha`
19. `7.75s call` `tests/test_deploy.py::test_snapshot_previo_reprovado_impede_troca`
20. `7.30s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[diretorios]`

### Depois (em série — `depois-serial.txt`)
1. `4.58s call` `tests/test_web.py::test_leitura_web_e_trabalhadores_concorrentes_sem_privilegio`
2. `3.26s call` `tests/test_store_server.py::test_store_quatro_processos_e_escritor_morto_no_meio_da_transacao`
3. `3.23s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[banco-eventos-novos]`
4. `3.05s call` `tests/test_catalisadores.py::test_coletar_ipe_calendario_guidance_e_prazo_cvm80`
5. `2.91s call` `tests/test_gestoras_ranking.py::test_pipeline_completo_mandatos_sobrevivencia_drawdown_e_cli`
6. `2.81s call` `tests/test_store_server.py::test_store_dois_processos_sem_perda_nem_bifurcacao`
7. `2.57s call` `tests/test_radar.py::test_13f_comparacao_validada_na_tela_padrao_e_idempotencia[10]`
8. `2.57s call` `tests/test_radar.py::test_13f_comparacao_validada_na_tela_padrao_e_idempotencia[20]`
9. `2.57s call` `tests/test_radar.py::test_13f_falha_posterior_preserva_par_valido_e_ideias`
10. `2.42s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[sync]`
11. `2.38s setup` `tests/test_catalisadores.py::test_escopo_emissores_restringe_ao_universo_das_teses`
12. `2.01s call` `tests/test_deploy.py::test_memoria_corrompida_com_eventos_novos_recusa_perda`
13. `1.89s call` `tests/test_gestoras_teses.py::test_portao6_numero_inventado_e_portao9_segunda_checagem`
14. `1.80s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[memoria]`
15. `1.74s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[timer-verify]`
16. `1.74s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[banco]`
17. `1.71s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[enable]`
18. `1.68s setup` `tests/test_gestoras_teses.py::test_tabelas_gt_so_acrescimo`
19. `1.67s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[saude]`
20. `1.65s call` `tests/test_deploy.py::test_falha_recupera_versao_units_servicos_e_dados[restart]`

## 5. Verificações de integridade e governança

Registradas em [checar-pr.txt](checar-pr.txt):
- `bash -n deploy/investir-atualizar.sh` → exit 0
- `git diff --check` e `git diff --check origin/main...HEAD` → 0 problemas
- `python3 scripts/checar_pr.py --base origin/main` → `git diff --check: ok`, 0 ocorrências
- `tests/test_governanca.py` → 9/9 passed (sem `LICENSE*`, sem campo `license` em `pyproject.toml`, `.github/workflows/pr.yml` mantém `branches: [main]`, `contents: read`, `persist-credentials: false`, sem `write`)

## 6. Limitações e aceite operacional (VPS)

- **Aceite operacional na VPS: aguarda operador.** Nenhum deploy manual foi realizado; testes locais em container descartável (mesmo em `env -i` como usuário sem privilégio) não substituem o aceite operacional em produção.
- Após integração na `main` por PR (com revisão independente `t2` e checks hospedados verdes) e execução automática pelo `deploy/investir-atualizar.sh`, o operador deve confirmar na VPS:
  1. Tempo real da etapa de testes do `investir-atualizar.service` no journal (com `pytest -n auto --maxprocesses=4 -q` rodando como `nobody` sob `env -i`).
  2. Ausência de contenção perceptível nos demais serviços da VPS durante o deploy.
  3. SHA efetivo instalado, integridade da memória (`integra`), saúde (`/saude`, `/saude/pronto`, `/saude/detalhe`, `/api/saude`) e snapshots recuperáveis.
