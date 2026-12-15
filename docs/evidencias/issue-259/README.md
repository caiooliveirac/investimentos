# Evidências · Issue #259 (Missão #201 · r5r5_req2_req4)

- **Branch:** `agente/259-exigir-prova-especifica-de-cancelamento`
- **Base (`origin/mission/201`):** `6264be6a7bc8cc5320bb30b2346c42fb6b8bfe52`
- **Commit de código e testes:** `2aefc87142c9921375a013316ff7007fed3460ac`
- **Ambiente:** sandbox local descartável (sem rede real, sem acesso a produção/VPS, sem serviço pago).

## Escopo comprovado

1. **REQ-2 — Prova documental específica de cancelamento (`modelo.py`, `banco.py`, `fontes.py`)**
   - `trecho_sustenta_cancelamento(...)` e `interpretar_evento_chave(...)` exigem trecho não vazio, compatibilidade de emissor (`_emissor_compativel`), ao menos uma cláusula segmentada afirmando cancelamento (`detectar_sinal_revisao(cl) == 'cancelamento'`, nunca negado nem ausente) e perfil semântico compatível com a identidade afetada (recusando texto genérico sem categoria/identidade e cancelamento de outro evento/período/assunto do mesmo emissor, inclusive em frases multi-evento).
   - `banco.py` valida `_validar_prova_cancelamento(...)` em `registrar_revisao(..., sinal_revisao='cancelamento')` (contra a `evento_chave` e contra cada membro afetado, exigindo fonte oficial em `FONTES_OFICIAIS_CONFIRMACAO`, `trecho_conferido=True` e `conteudo_sha256`) e em `mudar_estado(..., 'invalidado', ...)` quando o alvo é oficial/documental (`origem` em `ipe`/`sec`/`ri`/`setorial` ou estado vigente `confirmado`).
   - `fontes.py` valida `trecho_sustenta_cancelamento` em `anexar_oficial(..., sinal_revisao='cancelamento')` e trata `ValueError` em `coletar_documentos_m7` e `coletar_ipe` sem abortar a coleta, registrando lacuna explícita (`tipo='falta_de_prova'`).

2. **REQ-4 — Bloqueio de data expressamente negada e separação confirmação × falta de prova (`modelo.py`, `fontes.py`, `banco.py`, `comandos.py`)**
   - `remover_datas_negadas(...)` e `contem_data_negada(...)` (EN e PT) integrados a `_limpar_datas_nao_vigentes`, `trecho_sustenta_evento`, `_escolher_intervalo_texto` e `_extrair_eventos_documento`.
   - Controles negativos cobertos: `has not scheduled ... for`, `will not hold ... on`, `no earnings call is scheduled for`, `is not on`, `does not plan/intend ... on`, `não realizará ... em`, `não há ... marcada para`, `não ocorrerá em`.
   - Controles positivos cobertos: negação de cancelamento/adiamento (`has not been cancelled`, `não será cancelada`, `sem adiamento`) continua confirmando a data vigente; frases de contraste (`will not hold on Nov 10, 2026; instead, will hold on Nov 19, 2026`, `não realizará em 10/11/2026, mas sim em 19/11/2026`) descartam a data negada e preservam a afirmada.
   - 8-K / IPE que só nega data não cria evento confirmado e registra lacuna explícita (`tipo='falta_de_prova'`, `codigo='data_negada_sem_confirmacao'`).
   - `banco.py`: `comprovado` sempre preenchido em `_enriquecer`; `calendario(..., estados=['confirmado'])` exclui registros com `confirmacao_sem_prova=True`; `detalhe()` anota cada entrada de `historico_estados` com `confirmacao_sem_prova`, `comprovado` e `status_exibicao` (`'Sem prova da data'`, nunca `'Confirmado'`, quando sem prova).
   - CLI (`proximos`, `listar`, `ver`) verificada em `test_req4_data_expressamente_negada_8k_nunca_vira_confirmado_motor_e_cli`.

3. **REQ-3 (apoio no banco) — Filtro por identidade explícita (`banco.py`, `modelo.py`)**
   - `normalizar_sujeito_filtro(...)` normaliza `empresa:cvm:<int>` / `cvm:<int>` e `empresa:sec:<cik10>` / `sec:<cik10>`.
   - `proximos_eventos` e `calendario` casam filtros explícitos exclusivamente pelo sujeito canônico (e filtram `lacunas_rodadas` pelo mesmo sujeito canônico), sem puxar outro emissor que compartilha o mesmo ticker; busca por ticker puro permanece funcional.

## Comandos executados e resultados

```text
uv run pytest -q tests/test_catalisadores.py -k "req2_cancelamento or req4_data_expressamente or req3_filtro_por_identidade"
3 passed, 41 deselected, 1 warning in 3.70s (exit 0)

uv run pytest -q tests/test_catalisadores.py tests/test_revisao_issue_38.py tests/test_gestoras_fontes.py
97 passed, 1 warning in 54.64s (exit 0)

uv run pytest -q
1136 passed, 1 skipped, 1 warning in 418.02s (0:06:58) (exit 0)

git diff --check
(exit 0, sem ocorrências)

python3 scripts/checar_pr.py --base origin/mission/201
git diff --check: ok
Segredos/dados locais: 823 arquivos; 0 ocorrências. (exit 0)
```

## Limitações e fronteira da parte

- Testes executados apenas em fixtures artificiais locais com HTTP simulado e bancos temporários descartáveis; não há execução contra rede real, patrimônio real ou VPS.
- A camada web (`/catalisadores`, link da empresa e briefing de voz) pertence à parte irmã #260 (`r5r5_req3_req4`) e não foi alterada aqui.
- Nenhuma migração destrutiva foi introduzida; todas as tabelas `gc_*` permanecem só-acréscimo.
