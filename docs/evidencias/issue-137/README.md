# Issue #137 — revisão independente

[Relatório consolidado da missão #116](../issue-116/README.md) contém achados,
controles, contagem por fonte no ambiente descartável e pendências.

## Verificação local

- `uv run pytest -q tests/test_radar_bluesky.py tests/test_radar_fontes_padrao.py tests/test_radar_vozes.py`: 23 passaram, 1 aviso.
- `uv run pytest -q tests/test_radar_bluesky.py tests/test_radar.py tests/test_radar_vozes.py tests/test_radar_fontes_padrao.py tests/test_saude.py`: 149 passaram, 1 aviso.
- `uv run pytest -q tests/test_radar_vozes.py tests/test_radar_fontes_padrao.py`: 14 passaram, 1 aviso.
- `uv run pytest -q tests/test_radar_bluesky.py`: 19 passaram.
- `git diff --check`: exit 0.
- `python3 scripts/checar_pr.py --base origin/main` e com `--base origin/mission/116`: exit 0, 667 arquivos, 0 ocorrências.
- `uv run pytest -q` (candidato de código `ce73a3395cf32822147806842158396d082f5d9a`, UID 1000, suíte offline): **741 passed, 1 skipped, 1 warning in 434.40s (0:07:14)**, exit 0. Aviso existente de depreciação Starlette/httpx.
- Checagens após incluir os dois relatórios: `git diff --check` exit 0; `python3 scripts/checar_pr.py --base origin/main` e com `--base origin/mission/116` exit 0, 669 arquivos, 0 ocorrências. Guarda heurística, não auditoria de todo o histórico.

O comando de coleta real separado, documentado no índice da missão, não fez
parte dos testes pytest. Não se publicou o SQLite, o JSON de fontes, textos
coletados nem logs brutos. Não se repetiu a consulta a fontes bloqueadas.

Limites: a verificação confirma disponibilidade e respeito ao robots na rodada,
não uma licença contratual irrestrita ou disponibilidade futura. A revisão
releu a política e a documentação de termos da t3; não é parecer jurídico nem
nova confirmação individual de cada contrato de fonte. Aceite operacional
e revisão visual **aguardam operador**.
