# ADR 001 · Base das PRs e reconciliação de #1–#6

Estado: proposta (2026-12-04, missão #7, t4).

## Contexto
A auditoria (t1) recomendou empilhar sobre `claude/teses-guiadas` (`9b2ceac`), que contém #1–#5 e a oficina (#6). A PR da t1 entrou em `mission/7` por squash. Resultado: `mission/7` (`9aebddc`) tem **a mesma árvore de código** de `9b2ceac` (diff vazio em `src`, `tests`, `deploy`, `pyproject.toml`, `uv.lock`) e mais 13 documentos, mas `9b2ceac` não é seu ancestral.

## Decisão
- t5, t6 e t7 empilham sobre `mission/7`.
- Integração com `main` sem squash. Primeiro, PR #6 por avanço rápido ou merge commit (`main` é ancestral de `9b2ceac`). Depois, PR final da missão com merge commit. `git merge-tree --write-tree origin/claude/teses-guiadas mission/7` termina sem conflito.
- Nenhum esquema existente muda; o terminal cria bancos novos. Não há migração de dados.

## Consequências
- #1–#5 ficam integradas com histórico assim que #6 entrar em `main`. Se o Caio pular esse passo, a PR final leva o código, e #1–#6 são fechadas à mão com referência a esta ADR.
- A promoção para produção continua bloqueada pelo SHA desconhecido do Magalu (auditoria), independentemente desta ADR.

## Descartado
- Partir de `9b2ceac` direto: perderia os documentos t1–t3 da missão.
- Reaplicar #1–#6 uma a uma: duplica deltas de uma linhagem já linear.
- Squash na PR final: apaga a autoria por parte.

Evidência: [../../evidencias/issue-14/base.txt](../../evidencias/issue-14/base.txt).
