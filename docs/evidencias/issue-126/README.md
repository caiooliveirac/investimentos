# Evidências — Issue #126 (Missão #115 · t3)

Entrega principal da sondagem ao vivo e mapeamento de grandes gestoras, assets de bancos e multimercados brasileiros (lote 2):

- Catálogo versionado: `src/investir/gestoras/fontes/catalogo/br_institucionais.json` (**16 novas gestoras ativas e verificadas**, 18 fontes ativas + 3 gestoras vetadas/pausadas por `robots_veta_ia=true`).
- Relatório completo das 50+ casas sondadas, `robots.txt`, termos, amostras de extração em `/tmp` e motivos de descarte: [`docs/evidencias/issue-115/br-institucionais/README.md`](../issue-115/br-institucionais/README.md).
- Teste offline (sem rede): `tests/test_catalogo_br_institucionais.py`.

## Comandos de verificação local e resultados

| Comando | Resultado |
|---|---|
| `INVESTIR_HOME=/tmp/t3_cli_check uv run investir-gestoras fontes validar` | `ok: true` (`gestoras: 32`, `fontes: 28`, `ativas: 26`, `overlay_erros: []`) |
| `uv run pytest -q tests/test_catalogo_br_institucionais.py` | `5 passed` (offline) |
| `uv run pytest -q` | `712 passed, 1 skipped` (suíte completa, offline) |
| `git diff --check` | sem violações |
| `python3 scripts/checar_pr.py --base origin/main` | `git diff --check: ok` · `0 ocorrências` |

> **Nota operacional:** o aceite operacional em produção (coleta recorrente, backfill desde `2025-01` e verificação via `investir-gestoras fontes saude` após integração da missão #115) **aguarda integração e operador**.
