# Evidências — Issue #136 (Missão #115 · t5): Consolidação de `registro.json`, `veiculos.json` (CVM), docs e testes integrados

- **Data:** `2026-12-06`
- **Branch:** `agente/136-consolidar-registro-json-atualizar-veicu` (base: `origin/mission/115`)
- **Índice consolidado da missão #115:** [docs/evidencias/issue-115/README.md](../issue-115/README.md)
- **Status em produção:** **aguarda operador** (validação 100% local/offline; cadastro CVM consultado em `/tmp` e descartado sem commit; nenhum acesso à VPS).

## 1. Artefatos entregues

- [src/investir/gestoras/fontes/registro.json](../../../src/investir/gestoras/fontes/registro.json): registro canônico único consolidando as 32 gestoras originais + t2 (`br_boutiques.json`) + t3 (`br_institucionais.json`) + t4 (`internacionais.json`), com `cnpj_gestora` preenchido e validado na CVM para todas as 44 novas gestoras brasileiras (`76/76` BR preenchidas; `23/23` internacionais com `cnpj_gestora: []`).
  - Totais: **99 gestoras**, **97 fontes**, **82 gestoras com fonte ativa e verificada** (**84 fontes ativas**: 63 `integral`, 21 `efemera`), **13 gestoras pausadas/vetadas** (`metadados`, `llm=false`), **4 gestoras sem arquivo público** (`arx`, `tarpon`, `tempo`, `truxt`).
  - SHA-256 canônico: `fc0558d19b4df9558649f103054e7922606cc080259e9b1eb5b6dd050fba516d`.
- Shards temporários `src/investir/gestoras/fontes/catalogo/*.json` removidos (`registro.py` mantido tolerante à ausência/vazio de `catalogo/`).
- [src/investir/gestoras/ranking/veiculos.json](../../../src/investir/gestoras/ranking/veiculos.json): atualizado com **+37 novos gestores brasileiros** (**69 gestores BR** no total, **132 estratégias** — `69` `long_only`, `29` `long_bias`, `23` `macro`, `11` `long_short` — e **264 veículos**), validado programaticamente contra `registro_fundo_classe.zip` (CVM, `2026-12-05`).
  - SHA-256 canônico: `14f4e87902cd58694f9c42b91fc5e8977a8d1112ea0d54a7a204b73413a07bd4`.
  - **7 novas gestoras BR** (`miles`, `galt`, `bradesco-asset`, `santander-asset`, `safra-asset`, `western-asset`, `bnp-paribas-asset`) ficaram como **lacuna declarada** fora de `veiculos.json` por ausência de veículo flagship inequívoco ou encerramento histórico; **0 internacionais** incluídas em `veiculos.json`.
- [docs/radar-fontes.md](../../radar-fontes.md): atualizado com as contagens exatas de `registro.json` e documentação dos recursos novos (`sitemap_xml`, 2 etapas em `ListaHTML`, `JsonIndice` com `__NEXT_DATA__`/POST seguro, `RSS` com `extrair_pdf`, datas bilíngues EN/PT e carga modular tolerante a `catalogo/` ausente).
- [docs/evidencias/issue-115/README.md](../issue-115/README.md): índice consolidado da missão #115, tabelas quantitativas, cobertura CVM, lacunas declaradas e roteiro explícito **Pós-deploy (aguarda operador)**.
- Testes consolidados: removidos os 3 arquivos temporários dos shards (`tests/test_catalogo_*.py`) e incorporadas todas as invariantes e controles negativos/positivos em [tests/test_gestoras_fontes.py](../../../tests/test_gestoras_fontes.py), [tests/test_gestoras_cobertura.py](../../../tests/test_gestoras_cobertura.py) e [tests/test_gestoras_ranking.py](../../../tests/test_gestoras_ranking.py).

## 2. Verificações executadas e resultados

| Comando | Resultado |
|---|---|
| Consulta CVM `registro_fundo_classe.zip` (2026-12-05, em `/tmp`, 1 requisição com UA oficial, removido após uso) | `76/76` gestoras BR com `cnpj_gestora` confirmado em `registro_fundo.csv`; `37` novos gestores / `70` novas estratégias / `127` novos veículos verificados em `registro_classe.csv` (todos `Em Funcionamento Normal`, pertencentes ao CNPJ do gestor, zero `master` como referência) |
| `INVESTIR_HOME=/tmp/t5_validar_home uv run investir-gestoras fontes validar` | `ok: true`, `gestoras: 99`, `fontes: 97`, `ativas: 84`, `sem_arquivo: 4`, `overlay_erros: []` |
| `uv run pytest -q tests/test_gestoras_fontes.py tests/test_gestoras_cobertura.py tests/test_gestoras_ranking.py tests/test_adaptadores_expandidos.py tests/test_gestoras_teses.py tests/test_radar_trechos.py` | `152 passed, 1 warning in 29.10s` (100% offline) |
| `uv run pytest -q` (suíte completa offline) | `760 passed, 1 skipped, 1 warning in 444.59s` (skip apenas do smoke opt-in de rede) |
| `git diff --check` | Limpo (`exit 0`) |
| `python3 scripts/checar_pr.py --base origin/main` | `git diff --check: ok`; `0 ocorrências` |
| `python3 scripts/checar_pr.py --base origin/mission/115` | `git diff --check: ok`; `0 ocorrências` |

## 3. Controles negativos cobertos

- Nenhum arquivo residual em `src/investir/gestoras/fontes/catalogo/*.json`.
- Todas as 13 fontes pausadas/vetadas (`dynamo`, `opportunity`, `esh`, `logos`, `versa`, `safra-asset`, `western-asset`, `bnp-paribas-asset`, `fundsmith`, `oakmark`, `hosking-partners`, `artisan-partners`, `horizon-kinetics`) permanecem fora de `registro.fontes_ativas()` e retornam `pode_coletar(...) == (False, ...)`.
- Filtros editoriais rejeitam cartas de crédito privado, FIIs, FIDC, regulamentos/Stewardship e links de hosts bloqueados (`backend.riobravo.com.br`) enquanto aceitam as cartas válidas de RV/gestão.
- Validação cruzada em `tests/test_gestoras_ranking.py` garante que todo slug em `veiculos.json` existe em `registro.json`, possui `cnpj_gestora` brasileiro confirmado (impedindo entrada acidental de internacionais) e nenhum `master` é marcado com `referencia=true`.

## 4. Limitações e pendências

- **Aceite operacional (produção):** **aguarda operador** após merge na `main` e deploy automático via `deploy/investir-atualizar.sh` (roteiro completo em [docs/evidencias/issue-115/README.md](../issue-115/README.md#5-pós-deploy-aguarda-operador)).
- **Lacunas CVM:** as 7 gestoras BR novas sem veículo flagship inequívoco em `veiculos.json` permanecem registradas na tabela de lacunas declaradas da missão #115.
