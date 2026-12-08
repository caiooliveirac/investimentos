# Issue #186 — integração da main na branch da missão #163

- Base anterior comum: `de4b1da`. Main integrada: `c129b3e` (#172, #177, #179). HEAD da missão: `07191cb`.
- Merge real (`git merge origin/main`), commit com dois pais.
- Conflito: apenas `tests/test_web.py`, hunk final. Main acrescentou
  `test_ficha_pesquisa_compatibilidade_pacotes_2027_fallback_e_legado` (#174/#179);
  a missão acrescentou o bloco "M6 critério 4 (issue #166)". Ambos mantidos, sem edição
  de conteúdo. O resto (fixtures de escopo de módulo copiadas por teste, #177) entrou
  automaticamente e os testes da missão passam com elas.

## Verificação

| Comando | Resultado |
| --- | --- |
| `uv run pytest -q tests/test_web.py tests/test_rv.py tests/test_mercado.py` | 164 passed |
| `uv run pytest -q` | 1010 passed, 1 skipped, 1 warning (Starlette/httpx preexistente) — [saída](suite-completa.txt) |
| `git diff --check` | ok |
| `python3 scripts/checar_pr.py --base origin/main` | 0 ocorrências — [saída](checar-pr.txt) |
