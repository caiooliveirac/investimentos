# Evidências — Issue #125 (Missão #115 · t2)

Índice das evidências da etapa **t2** da missão #115 (mapeamento e validação ao vivo de gestoras brasileiras independentes de ações — lote 1 — e rechecagem de `arx`, `tarpon`, `tempo`, `truxt`).

## Relatório principal da sondagem ao vivo

- [Evidências detalhadas de `br-boutiques` e rechecagem de 4 casas](../issue-115/br-boutiques/README.md)

## Verificações executadas localmente (2026-12-06)

1. **Validação ao vivo ponta a ponta do catálogo final** (script descartável em `/tmp`, `INVESTIR_HOME=/tmp/final_live_home`, `permissao.UA`, `>= 5s`/host):
   - **25/25 fontes aprovadas** (`22/22` ativas verificadas com `robots.txt` índice+CDN permitido e sem veto IA, listagem `>= 1` documento, download HTTP 200 sem desafio/login, extração `pypdf`/`html` entre 5.952 e 70.079 caracteres e datação válida via `datas.datar`; `3/3` vetadas por `robots.txt` confirmadas como `pausada`/`vetada`/`metadados`/`llm=false`).
2. **Validação CLI do registro:**
   - Comando: `uv run investir-gestoras fontes validar`
   - Resultado: `ok: true`, `overlay_erros: []` (no estado pré-merge da t1 carrega as 32 de `registro.json`; o teste offline valida o schema combinado de `registro.json` + `catalogo/br_boutiques.json` e a integração com `registro.carregar_versionado()`).
3. **Teste offline do catálogo:**
   - Comando: `uv run pytest -q tests/test_catalogo_br_boutiques.py`
   - Resultado: `4 passed in 0.20s` (100% offline).
4. **Suíte completa de testes:**
   - Comando: `uv run pytest -q`
   - Resultado: `711 passed, 1 skipped` (100% offline, código de saída `0`).
5. **Checagens de higiene e segurança:**
   - Comandos: `git diff --check` e `python3 scripts/checar_pr.py --base origin/main`
   - Resultado: sem violações, sem credenciais, sem SQLite/PDFs/arquivos de `$INVESTIR_HOME`.
