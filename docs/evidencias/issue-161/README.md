# Evidências · Missão #161 — Ranking de gestoras (deduplicação de feeders encerrados e janelas truncadas)

Índice consolidado das partes da missão #161 (correção do achado A2 de [docs/missoes/issue-38/revisao.md](../../missoes/issue-38/revisao.md)):

| Parte | Issue | Escopo | Evidência |
|---|---|---|---|
| **t1** (implementação) | [#168](../issue-168/README.md) | Deduplicação de feeders encerrados (BLC_2 + série diária com limiares versionados), tabela aditiva `veiculos_gestores`, exigência de janela fixa completa para posição/percentil/score, preservação de encerrados distintos na sobrevivência e Seção 4, emenda à ADR 004. | [implementacao.md](implementacao.md) |
| **t2** (revisão adversarial) | [#170](../issue-170/README.md) | Auditoria independente de fronteiras/invariantes, lógica estatística, compatibilidade SQLite (`ro`/`rw`), BLC_2 ativo vs encerrado, ponto no tempo, janelas `36m`/`60m`/`120m`, ADR 004, correções cirúrgicas e testes de regressão offline. | [revisao.md](revisao.md) |

## Estado operacional

- **Validação local (offline, dados artificiais):** aprovada após revisão adversarial independente (`uv run pytest -q`: **944 passed, 1 skipped**; `git diff --check` limpo; `python3 scripts/checar_pr.py --base origin/main`: 0 ocorrências).
- **Produção (VPS):** **aguarda operador** — agentes não fazem deploy manual nem acessam o banco real; após integração por PR na `main` e execução do atualizador automático (`deploy/investir-atualizar.sh`), o operador confirma SHA, saúde autenticada, integridade da memória, lista de vínculos na Seção 4 e ausência de `*/encerrado-*` com posição em `/gestoras/ranking`.
