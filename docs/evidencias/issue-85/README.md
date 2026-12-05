# Issue #85 — Evidências da implementação t1

A escrita da memória reserva a transação antes de ler o hash anterior. O registro da oficina retoma
a versão e as objeções já gravadas, sem duplicá-las, com recusa explícita de hash inexistente.

Os artefatos desta issue estão consolidados no diretório de sua missão (#83), sem duplicar logs:

- [Descrição antes/depois e limites](../issue-83/t1/README.md)
- [Testes focados](../issue-83/t1/testes-focados.txt)
- [Controle negativo com o append original](../issue-83/t1/controle-negativo-concorrencia.txt)
- [Suíte completa](../issue-83/t1/suite-completa.txt)
