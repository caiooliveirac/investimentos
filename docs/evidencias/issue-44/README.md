# Evidências da issue #44 (t3 da missão #38)

- `prototipo-registro.py`: protótipo descartável do schema do registro de fontes (ADR 004, §2). Lê o rascunho da t2 em `docs/evidencias/issue-38/fontes-candidatas.json`, não acessa a rede e não é importado por `src/`.
- `prototipo-registro.txt`: saída da execução de 2026-12-04.
- `registro-exemplo.json`: quatro gestoras no schema proposto (Guepardo, Dynamo, Sharp e Tempo), uma de cada regime de permissão.
- `pytest.txt`: resultado da suíte nesta branch.

Reproduzir:

```bash
uv run --no-sync python docs/evidencias/issue-44/prototipo-registro.py
uv run pytest -q
```
