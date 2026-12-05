# Evidências da issue #99 (M3/t5 — revisão adversarial e demonstração integrada)

Os artefatos canônicos desta revisão estão consolidados em
[docs/evidencias/issue-83/revisao/](../issue-83/revisao/README.md), sem duplicar
capturas PNG ou logs:

- [Relatório da revisão (defeitos corrigidos, itens conferidos e pendências humanas)](../issue-83/revisao/README.md)
- [Roteiro executável da demonstração integrada](../issue-83/revisao/demonstrar.cjs)
- [Saída da demonstração integrada em diretório descartável](../issue-83/revisao/demonstracao.txt)
- Capturas dos estados da memória e recuperação (dados artificiais, todas < 110 KB):
  - [Memória ausente](../issue-83/revisao/memoria-ausente.png)
  - [Memória vazia](../issue-83/revisao/memoria-vazia.png)
  - [Memória íntegra (60 eventos de 2 escritores concorrentes)](../issue-83/revisao/memoria-integra.png)
  - [Memória adulterada (/memoria)](../issue-83/revisao/memoria-adulterada.png)
  - [Memória adulterada (/ — Hoje)](../issue-83/revisao/hoje-adulterada.png)
  - [Memória recuperada após snapshot e restauração offline](../issue-83/revisao/memoria-recuperada.png)
  - [Memória ilegível](../issue-83/revisao/memoria-ilegivel.png)
- [Testes focados exigidos pelos critérios de aceite](../issue-83/revisao/testes-focados.txt)
- [Suíte completa (`uv run pytest --durations=10 -q`)](../issue-83/revisao/suite-completa.txt)
- [Checagens de diff, segredos e pré-checagem da `origin/main`](../issue-83/revisao/checagens.txt)

Todas as execuções usam dados artificiais e diretórios temporários descartáveis,
sem acesso à VPS, credenciais ou patrimônio real. Aceite em produção permanece
explicitamente pendente do operador.
