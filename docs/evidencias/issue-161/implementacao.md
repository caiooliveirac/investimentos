# Issue #161 · t1 (#168): feeder encerrado não duplica a estratégia viva nem disputa janela truncada

Corrige o achado A2 da revisão da missão #38 ([revisao.md](../../missoes/issue-38/revisao.md), linhas 107–111, 132 e 175).
Todas as provas abaixo usam **dados artificiais** gerados nos testes (sem rede real, sem dado de produção).

## O que mudou

| Arquivo | Mudança |
|---|---|
| `ranking/banco.py` | Tabela aditiva `veiculos_gestores (veiculo, cnpj_gestor)`. `veiculos` segue com as mesmas 20 colunas, `VERSAO_ESQUEMA=1`, journal `DELETE` e triggers só-acréscimo intactos. |
| `ranking/series.py` | `PARAMETROS_DEDUP_FEEDER` (versão `dedup-feeder-1`), `retornos_diarios_comuns` e `comparar_series_diarias` (função pura). |
| `ranking/deduplicacao.py` (novo) | `detectar_feeders_encerrados` (sem gravar) e `regra_referencia`. |
| `ranking/cvm.py` | `atualizar_cadastro` grava o CNPJ do gestor (RCVM 175 `CPF_CNPJ_Gestor` e legado `CPF_CNPJ_GESTOR`), mapeia master → estratégia e vincula pelo BLC_2 **nos dois cadastros** (`vinculado_feeder_blc2`, `referencia=0`); reaplica a vinculação por série quando já há cotas. Nova `vincular_feeders_encerrados`, chamada ao final de `atualizar_cotas`. |
| `ranking/score.py` | `PARAMETROS_PADRAO["deduplicacao_feeder_encerrado"]` (override parcial em `parametros` é mesclado); detecção em memória em `calcular`; janela fixa só elegível se completa; métricas parciais marcadas `encerrou na janela (N de M meses)`; `resumo["feeders_encerrados_vinculados"]`. |
| `ranking/relatorio.py` | "Elegíveis (janela completa ≥ 36m)"; marcador nas colunas de janela fixa; Seção 4 com a regra nova, a lista de vínculos e as colunas `36m parcial` / `60m parcial` dos encerrados. |
| `web/gestoras.py` | `/gestoras/ranking` põe `encerrou na janela (...)` na frente do resumo de ressalvas (o corte de 70 caracteres não o esconde). |
| ADR 004 | Emenda em §4.2, §4.5, §4.7 e §4.8; a frase "o percentil de cada janela é calculado sobre quem estava vivo no início" foi substituída pela regra da janela completa. |

Não tocados (conferido com `git diff --name-only origin/main...HEAD`): `ranking/metricas.py`, `ranking/veiculos.json`,
`gestoras/fontes/` (inclusive `registro.json`) e o padrão `reputacao_fonte="historico"` do Radar.

## Regra de comparação (parâmetros versionados)

Todos os critérios precisam passar; pares de datas comuns só contam se consecutivos a ≤ 7 dias corridos.

| Parâmetro | Valor | Por quê |
|---|---:|---|
| `min_dias_comuns` | 60 | ~3 meses de pregões; menos que isso não distingue fundos parecidos |
| `correlacao_min` | 0,985 | mesma carteira; fundos distintos do mesmo gestor ficam bem abaixo |
| `razao_vol_min` / `razao_vol_max` | 0,85 / 1,15 | sensível à escala: barra o fundo com metade da exposição |
| `tracking_error_anual_max` | 0,03 | tolera alguns pregões em caixa antes do encerramento |
| `mediana_diff_diaria_max` | 0,001 | o dia típico precisa ser praticamente igual |
| `dif_retorno_anual_max` | 0,05 | tolera taxa diferente entre feeders |
| `vol_diaria_min` | 1e-6 | variância (quase) nula nunca vincula; sem divisão por zero |

Gestor: se os dois veículos têm `cnpj_gestor` em `veiculos_gestores`, exige igualdade (divergente nunca vincula); se falta
em um dos lados, vale a mesma gestora (slug, que já vem do CNPJ do gestor no cadastro). Desempate: menor tracking error,
maior correlação, id da estratégia, id do veículo vivo.

## Números das séries artificiais (`_cenario_161`, comparadas ao veículo vivo)

| Caso | Dias comuns | Correlação | Razão vol | TE a.a. | Mediana |Δ| diária | Δ média a.a. | Vincula? | Reprovado por |
|---|---:|---:|---:|---:|---:|---:|---|---|
| feeder spx (taxa +0,5 p.p., 5 pregões em caixa) | 1141 | 0.9977 | 0.998 | 0.0140 | 0.000020 | -0.0070 | sim | — |
| feeder genoa vs genoa/macro | 1141 | 0.9989 | 0.999 | 0.0023 | 0.000020 | -0.0041 | sim | — |
| 50% exposição + 50% CDI | 1141 | 1.0000 | 0.500 | 0.1025 | 0.004456 | 0.0037 | não | razao_vol, tracking_error, mediana_diff_diaria |
| retornos distintos | 1141 | 0.0530 | 0.932 | 0.2728 | 0.011404 | 0.0954 | não | correlacao, tracking_error, mediana_diff_diaria, dif_retorno_anual |
| sobreposição curta | 55 | — | — | — | — | — | não | dias_comuns:55<60 |
| encerrado distinto spx (40m) | 890 | 0.7425 | 0.996 | 0.1461 | 0.006113 | -0.0049 | não | correlacao, tracking_error, mediana_diff_diaria |

## Testes adicionados (`tests/test_gestoras_ranking.py`)

- `test_issue161_calcular_direto_vincula_feeder_e_tira_janela_truncada`: banco sintético direto com `spx/long-only` e
  `genoa/macro` vivos, feeders `spx/encerrado-19294718000166` e `genoa/encerrado-35865432000140` (mandato inferido
  divergente, `long_bias`) e o encerrado distinto `spx/encerrado-11111111000111` (2021-11 a 2025-03). Confere, primeiro via
  `calcular` direto (detecção em memória) e depois via `vincular_feeders_encerrados` + `calcular`: uma entrada por
  estratégia, `n_grupo == 5` em long only e macro, posições 1–5, feeders fora de `sobrevivencia`
  (`long_only 60m = 6 vivos / 1 encerrado`, `macro 60m = 5 / 0`, nenhum `long_bias`), encerrado distinto com CAGR/excesso
  parciais de 60m e 36m, `motivo == "encerrou na janela (40 de 60 meses)"` (36m: `16 de 36`), `nota` no JSON do drawdown,
  `score=None`, `posicao=None`, nenhum percentil, e presença na Seção 4 do relatório.
- `test_issue161_controles_negativos_e_override_de_limiar`: função pura e ponta a ponta. Não vinculam: mesmo retorno com
  CNPJ de gestor diferente; 50% exposição + 50% CDI (correlação 1,0000, razão de vol 0,50); retornos distintos;
  sobreposição de 55 dias; série de variância nula; buraco > 7 dias. Override
  `{"deduplicacao_feeder_encerrado": {"min_dias_comuns": 10**6}}` desliga o vínculo sem perder os demais limiares, e mesmo
  assim o feeder truncado não ganha posição.
- `test_issue161_fluxo_cvm_cadastro_cotas_calcular_e_painel`: `atualizar_cadastro` (RCVM 175 + `cad_fi.csv` simulados por
  `httpx.MockTransport`), `atualizar_cotas` (INF_DIARIO HIST 2020 e mensais 2021-01..2026-11 gerados no teste) e `calcular`.
  Banco novo não vincula no cadastro (sem cotas); `atualizar_cotas` vincula 2; reexecutar o cadastro reaplica; controle
  com outro CNPJ de gestor da mesma casa continua `spx/encerrado-50000000000101`. Depois, `TestClient(create_app(require_auth=False))`
  em `/gestoras/ranking`: CNPJs dos feeders ausentes, `spx/long-only` e `genoa/macro` uma vez cada, linha do encerrado
  distinto com posição `—` e `encerrou na janela (40 de 60 meses)` visível.

Os três testes **falham no código anterior** (conferido trocando `score.py`, `cvm.py`, `relatorio.py` e `web/gestoras.py`
pela versão de `HEAD~1`): `spx/encerrado-19294718000166` aparece na tabela long only ao lado de `spx/long-only`.

## Opções e trade-offs da regra de agrupamento (para o PR)

1. **Vincular pela série (escolhido) × só pelo BLC_2.** Só o BLC_2 deixa escapar justamente o caso da revisão (feeder
   antigo sem CDA recente). A série cobre esse caso; o custo é depender de limiares, que ficaram versionados e testados
   com controles negativos.
2. **Critério de escala (escolhido) × só correlação.** Correlação sozinha junta um fundo com metade da exposição
   (correlação ≈ 1). Razão de vol, tracking error e mediana do desvio diário impedem isso.
3. **Janela truncada fora do percentil (escolhido) × percentil sobre quem estava vivo no início.** A regra antiga dava a
   um fundo de 40 meses a mesma coluna "60m" de quem tem 60; ele podia ficar à frente (genoa #1 em macro). Agora ninguém
   com janela incompleta ganha posição. Efeito no topo: **fundos encerrados distintos deixam de ter posição e score**
   (seguem visíveis, marcados, e contam na sobrevivência). Quem quiser comparar encerrados com vivos usa as métricas
   parciais, não a posição. Isso muda quem aparece no topo de forma intencional; alternativa não adotada: ranquear
   encerrados numa coluna própria "até o encerramento".
4. **Fechou no último pregão do mês de corte** (`encerrada_ate >= último dia útil seg–sex`) conta como janela completa.
   Feriado no último dia útil (ex.: 31/12) não é conhecido: um fundo encerrado no penúltimo dia útil desse mês seria
   marcado como truncado (efeito conservador: fica sem posição).
5. **Gestor sem CNPJ registrado em um dos lados** cai na mesma gestora (slug). O slug já vem do CNPJ do gestor no
   cadastro, então o risco é baixo; quando ambos têm CNPJ, a igualdade é exigida.

## Limitações

- Feeders encerrados de uma estratégia **inteiramente descontinuada** (sem veículo vivo para comparar) e sem CDA histórica
  ainda podem aparecer individualmente na Seção 4 (texto do relatório mantém o limite). Gestoras extintas antes de 2026
  continuam fora do universo (viés de seleção declarado).
- Os limiares foram calibrados em séries artificiais; o efeito no banco real (quantos `encerrado-*` serão vinculados
  em SPX, Genoa, Absoluto, Bogari e Oceana) só aparece na próxima execução do atualizador — **aguarda operador**.
- `calcular` não grava `veiculos` (só detecta em memória); o vínculo persistente vem de `atualizar_cotas`/`atualizar_cadastro`.

## Comandos e resultados

| Comando | Resultado |
|---|---|
| `uv run pytest -q tests/test_gestoras_ranking.py tests/test_revisao_issue_38.py tests/test_gestoras_cobertura.py` | 39 passed |
| `uv run pytest -q` (suíte completa, sem rede real) | 940 passed, 1 skipped em 8min47s |
| mesmos 3 testes `issue161` com `score.py`/`cvm.py`/`relatorio.py`/`web/gestoras.py` de `HEAD~1` | 3 failed (reproduzem o achado) |
| `git diff --check origin/main` | limpo |
| `python3 scripts/checar_pr.py --base origin/main` | sem achados (0 ocorrências) |
| `git diff --name-only origin/main -- ranking/metricas.py ranking/veiculos.json gestoras/fontes/ radar/` | vazio |
