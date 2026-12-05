# Evidências — Issue #97 (Revisão independente t4 da M2 / #82)

Dossiê consolidado da missão e lista de conferência do operador (PENDENTE em produção): [`../issue-82/README.md`](../issue-82/README.md).

## Arquivos desta revisão

- Script reproduzível da demonstração em sandbox: [`demonstrar_m2.py`](demonstrar_m2.py)
- Métricas da demonstração: [`resumo-demo.json`](resumo-demo.json)
- Capturas de tela (Chromium headless sem GPU, painel local `127.0.0.1`, dados artificiais):
  - [`radar-13f-com-novidades.png`](radar-13f-com-novidades.png) — Radar padrão com `Gestores · SEC 13F` (com novidades, sem novidades e sem comparáveis) e pauta CDA reconstruída
  - [`radar-13f-sem-contato.png`](radar-13f-sem-contato.png) — Radar padrão com contato SEC inválido não vazio (0 requisições, valor não vazado)
  - [`radar-13f-sem-novidades.png`](radar-13f-sem-novidades.png) — Radar padrão com dois `13F-HR` válidos sem movimento novo
  - [`saude-por-fonte.png`](saude-por-fonte.png) — Saúde operacional por fonte (`/saude/detalhe`) e JSON [`saude.json`](saude.json)
  - [`desk-universo.png`](desk-universo.png) — Research Desk com contagem e cobertura do universo após duas cargas
- Saídas das duas rodadas de carga, contagem e falsificadores:
  - [`carga-rodada-1.json`](carga-rodada-1.json)
  - [`carga-rodada-2.json`](carga-rodada-2.json)
  - [`contagem.json`](contagem.json)
  - [`falsificadores.json`](falsificadores.json)
- Logs dos testes:
  - [`testes-focados.txt`](testes-focados.txt) (`271 passed, 1 warning`)
  - [`testes-completos.txt`](testes-completos.txt) (`482 passed, 1 warning`)
