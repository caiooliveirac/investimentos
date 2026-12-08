# Evidências — missão #160 (revisão adversarial independente t2 / issue #174)

- **Missão**: #160 — *Agente: Pesquisa: tirar datas fixas do código (edição do Damodaran e janela da taxa-base EUA)*
- **Parte**: `t2` (revisão adversarial e QA, issue #174) · **Branch**: `agente/174-revisar-proveniencia-temporal-corrigir-b` (integra em `mission/160`)
- **Base comparada**: `origin/main` (`de4b1dab962752bdc348b301f2b8dbf9a6fe751c`)
- **Entrega revisada (`t1` / #164 / PR #173)**: `b3760eb5fd8b443c71fc4073a19ce90bde25f48f` (evidências originais em [../issue-164/README.md](../issue-164/README.md))
- **Revisão candidata com correções da `t2`**: `b2cec16f43e0f67022d3d69eccc199e9d1144693`
- **Data**: 07/12/2026 · **Usuário de execução**: `agente` (`uid=1000`, sem privilégio)

## 1. Auditoria de fronteira e cláusula "Não tocar"

Conferido via `git diff origin/main --stat` (ver [checagens.txt](checagens.txt)):

- **Arquivos de código alterados**: apenas `src/investir/pesquisa/{artefatos,dossie,mercado,sec,taxa_base}.py`, `docs/STOCK_PICKING.md` e testes (`tests/{fixtures_dossie,test_pesquisa,test_web}.py`).
- **Intactos (0 linhas alteradas)**:
  - `src/investir/pesquisa/valuation.py` (matemática do DCF e do reverso);
  - `src/investir/sec_contato.py` (contato e ritmo SEC);
  - `src/investir/pesquisa/fatos.py` e `taxa_base.series_br` (regras point-in-time M5);
  - guardas `INVESTIR_YAHOO_AUTORIZADO` e `INVESTIR_FUNDAMENTUS_AUTORIZADO`;
  - autenticação do painel, validação de origem de POSTs, permissões de serviços e política de RV.
- **Fontes externas**: nenhuma fonte nova introduzida; zero rede real nos testes; custo zero mantido.

## 2. Achados da revisão adversarial e correções aplicadas

1. **Parser HTML de edição do Damodaran aceitava texto dentro de `<script>`/`<style>` e falsos positivos de mês/ano (`src/investir/pesquisa/mercado.py`)**
   - *Achado*: `_data_edicao_pagina` removia tags com `<[^>]+>`, preservando o conteúdo interno de `<script>...</script>` e `<style>...</style>` (permitindo que um script com `"Date updated: 2099-01-01"` fosse aceito como edição). Além disso, `_normalizar_data_edicao` usava prefixo `[:3]` para meses (aceitando palavras como `"Apricot 2027"`, `"Decade 2027"`, `"5-Janitor-2027"`), aceitava anos de 3 dígitos (`"5-Jan-202"` → `"0202-01-05"`), anos fora de faixa (`"0001-01-01"`, `"9999-01-01"`) e sufixos colados (`"5-Jan-2027abc"`, `"5-Jan-2027-99"`).
   - *Correção*: remover blocos `<script>`, `<style>` e comentários HTML (`<!-- ... -->`, inclusive não fechados) antes de retirar demais tags; substituir busca por prefixo por tabela exata de meses válidos em inglês (`jan`/`january`…`dec`/`december`); restringir anos a 2 ou 4 dígitos em faixa plausível (`1990..2100`) com fronteira `(?![\w-])`; validar `coletado_em[:10]` via `date.fromisoformat` no fallback `_edicao_de`.
2. **Re-coleta HTTP redundante e risco de divergência de `sha256` em `dossie.montar` (`src/investir/pesquisa/mercado.py` + `src/investir/pesquisa/dossie.py`)**
   - *Achado*: `dossie.montar` chamava `M.pais`/`M.setor` e em seguida `M.edicao_damodaran` para os 4 arquivos. Quando o cache de 30 dias expirava e a página voltava idêntica (`INSERT OR IGNORE` preserva a primeira coleta), `edicao_damodaran` disparava um segundo GET HTTP por arquivo dentro da mesma montagem e podia teoricamente divergir do `sha256` dos `Dado`s usados se a página mudasse entre as chamadas.
   - *Correção*: criado `M.edicao_do_artefato(c, arquivo, sha)` para derivar a edição exatamente do `sha256` já carregado em `pais_d`/`setor`, sem nova consulta à rede.
3. **Fidelidade de rótulo e precisão de data em `damodaran_disponivel_em` e nas lacunas do dossiê (`mercado.py` + `dossie.py`)**
   - *Achado*: (a) `damodaran_disponivel_em` formatava edição mensal `"2026-01"` como `"Damodaran 2026-01-01"` (inventando dia `01` na mensagem); (b) a lacuna de mistura de datas (`dossie.py`) escrevia `"ERP de Damodaran é da edição AAAA-MM-DD"` mesmo quando a origem era `coletado_em` (omitindo `"coletada em"`); (c) o `max` de `data_damodaran` desempatava `"YYYY-MM"` e `"YYYY-MM-01"` pela ordem do dicionário.
   - *Correção*: preservar `"YYYY-MM"` nas mensagens de `damodaran_disponivel_em`; adicionar `EdicaoDamodaran.descricao_edicao` (`"edição AAAA-MM[-DD]"` vs `"edição coletada em AAAA-MM-DD"`) e usá-la nas lacunas do dossiê; desempatar `data_damodaran` de forma determinística por `(data, len(ed.data))`.
4. **Normalização de fuso horário em `artefatos.obter` (`src/investir/pesquisa/artefatos.py`)**
   - *Achado*: `artefatos.obter(..., agora=...)` subtraía `agora - datetime.fromisoformat(coletado_em)` sem normalizar `agora` para UTC, levantando `TypeError` se um chamador passasse `datetime` naive (enquanto `artefatos.registrar` fazia `.astimezone(UTC)`).
   - *Correção*: normalizar `agora = (agora or datetime.now(UTC)).astimezone(UTC)`.
5. **Frames SEC com valores não finitos/`bool` e bloqueio `config_sec` após cache parcial (`taxa_base.py` + `dossie.py`)**
   - *Achado*: (a) `series_us_detalhe` aceitava `bool` (`True` → `1.0`), `NaN` e `Infinity` em `x["val"]`, marcando o ano como válido em `ok_ano`; (b) em `dossie.montar`, quando `det["motivo"] == "config_sec"` acontecia após hits parciais de cache (`CY2014..CY2025` no cache fresco, `CY2026` bloqueado por falta de `INVESTIR_SEC_UA`), `amostra5` era não vazia mas `fonte_tb` afirmava `"; amostra vazia"` e nenhuma lacuna/ressalva PIT era registrada.
   - *Correção*: validar `isinstance(dados, list)`, rejeitar `bool` e exigir `math.isfinite(val)` em `series_us_detalhe`; em `dossie.montar`, distinguir amostra vazia de cache parcial bloqueado por configuração SEC, declarando lacuna e ressalva PIT.
6. **Observação documental herdada da `t1`**
   - `docs/evidencias/issue-164/suite-completa.txt` foi commitado vazio (0 bytes) na entrega `t1`. O registro de `t1` foi preservado como histórico e a saída real completa da suíte está registrada abaixo em [suite-completa.txt](suite-completa.txt).

## 3. Comandos executados e resultados reais

Ver saídas completas em [suite-completa.txt](suite-completa.txt) e [checagens.txt](checagens.txt).

| Comando | Resultado real | Exit code |
|---|---|---:|
| `uv run pytest -q tests/test_pesquisa.py` | `110 passed in 16.45s` | 0 |
| `uv run pytest -q` (suíte completa, `uid=1000(agente)`) | `981 passed, 1 skipped, 1 warning in 567.10s (0:09:27)` | 0 |
| `git diff --check` | limpo (sem saída) | 0 |
| `python3 scripts/checar_pr.py --base origin/main` | `git diff --check: ok · Segredos/dados locais: 726 arquivos; 0 ocorrências.` | 0 |
| `grep -rnE "DATA_DAMODARAN\|jan/2026\|min\(.*2026\|2014[-–]2025" src/investir/pesquisa/ docs/STOCK_PICKING.md` | 0 ocorrências | 1 (ausente = ok) |

Nota sobre o único teste `skipped` da suíte completa: `tests/test_gestoras_smoke.py` é intencionalmente pulado quando `INVESTIR_SMOKE_REDE != "1"` (confirma execução 100% offline, sem acesso à rede real).

## 4. Controles negativos e casos de borda verificados

| Controle negativo / caso de borda | Cobertura de teste | Comportamento comprovado |
|---|---|---|
| HTML malicioso / `<script>` / `<style>` / comentários / datas inválidas (`31-Feb-2027`, `29-Feb-2027`, `Apricot 2027`, `5-Jan-202`, `0001-01-01`, `5-Jan-2027abc`) / faixa histórica `1928-2025` / marcador no corpo da tabela | `tests/test_pesquisa.py::test_revisao_t2_damodaran_parser_html_nao_confiavel_e_bordas` (18 casos parametrizados) | Cai em fallback limpo `'Damodaran (NYU Stern), edição coletada em AAAA-MM-DD'`; nenhum texto cru/HTML/script vaza para rótulos ou mensagens; `<td>Date updated:</td><td>5-Jan-27</td>` extrai `2027-01-05`. |
| Primeira coleta preservada em re-coleta idêntica, isolamento de `_MEMO` entre bancos, 4 arquivos Damodaran com edições distintas (incl. fallback + anacronismo em `margin.html`) e sem double HTTP GET | `test_damodaran_sem_data_na_pagina_usa_primeira_coleta`, `test_revisao_t2_damodaran_4_arquivos_anacronismo_sem_recoleta_dupla_e_exportar` | 1 único GET por arquivo; `sha256` das séries = `edicoes_damodaran`; anacronismo (`2027-01-20 > 2027-01-15`) declarado em `point_in_time.limitacoes`; premissas e lacunas citam a edição real de cada arquivo. |
| Frame SEC `CY2026` ausente (404 em todas as tags) vs 1 tag 404 + outra 200 vs `NaN`/`Inf`/`bool` | `test_taxa_base_eua_2027_alcanca_cy2026_ou_declara_lacuna`, `test_dossie_eua_2027_janela_dinamica_e_lacuna_de_frame`, `test_revisao_t2_taxa_base_eua_tags_parciais_sem_ua_2027_cache_parcial_e_2013` | 404 em todas as tags → lacuna declarada `CY2026`, sem erro nem zero, amostra usa anos anteriores; se qualquer tag traz dado válido, ano não é ausente; `NaN`/`Inf`/`bool` ignorados. |
| `INVESTIR_SEC_UA` ausente em 2027 (banco limpo e com cache parcial) | `test_revisao_t2_taxa_base_eua_tags_parciais_sem_ua_2027_cache_parcial_e_2013` | Não crasha, não vaza UA nos logs nem no pacote, não gera falsa lacuna de frame ausente; com cache parcial não mente `"amostra vazia"`. |
| Consulta histórica (`em < hoje`) e `em.year <= 2014` (`2014` e `2013`) | `test_consulta_historica_em_2027_recusa_damodaran_e_frames`, `test_dossie_janela_vazia_em_2014_nao_inverte`, `test_revisao_t2_taxa_base_eua_tags_parciais_sem_ua_2027_cache_parcial_e_2013` | Zero chamadas a `sec.frame`; `LIMITACAO_FRAMES` em `point_in_time`; `damodaran_disponivel_em` recusa anacronismo e falta de prova histórica (e falha fechada em edição vazia/inválida); janela vazia sem intervalo invertido. |
| Pacote congelado legado (`data_damodaran: "2026-01"`, `'jan/2026'`, sem `edicoes_damodaran`) e preservação de `series` | `test_pacote_congelado_legado_reproduz_em_2027_sem_reetiquetar` | `dossie.reproduzir` (sem banco nem rede) reproduz exatamente o mesmo hash; linhas antigas em `series` preservadas ao lado das de 2027. |
| Compatibilidade com `/empresas/{ticker}` e `exportar.publico` (pacotes novos 2027 + fallback e pacotes legados) | `tests/test_web.py::test_ficha_pesquisa_compatibilidade_pacotes_2027_fallback_e_legado`, `test_revisao_t2_damodaran_4_arquivos_anacronismo_sem_recoleta_dupla_e_exportar` | HTTP 200 na ficha web e JSON público válido em ambos os formatos, sem dados privados (`PROIBIDO`) nem regressão de hash. |

## 5. Limitações conhecidas

- **Dados sintéticos e HTTP simulado**: todos os testes rodaram offline em diretórios temporários com `httpx.MockTransport` e relógio injetado; não há validação contra o site ao vivo do Damodaran nem contra a API real da SEC nesta revisão.
- **Formato futuro desconhecido do Damodaran**: se a página do NYU Stern mudar para um formato de data não coberto pelo parser (ou sem rótulo explícito antes do cabeçalho da tabela), o comportamento intencional é falhar fechado para `'edição coletada em AAAA-MM-DD'`, sem inventar edição.
- **Semântica pré-existente de cache**: re-coleta de conteúdo idêntico após 30 dias preserva a data original de primeira coleta (`INSERT OR IGNORE`), portanto uma nova chamada posterior voltará a revalidar a URL; 404 de frames SEC não é cacheado. (Dossiê agora faz no máximo 1 GET por arquivo Damodaran durante `dossie.montar`.)
- **Sem verificação visual em navegador**: conforme regra operacional, não foi aberto navegador para capturas de tela; o julgamento visual na ficha `/empresas/<ticker>` cabe ao dono no preview.

## 6. Status de aceite operacional

**Aceite operacional em produção (VPS): aguarda operador.**

- Nenhum deploy manual foi realizado; nenhum acesso à VPS, credenciais ou dados reais foi tentado.
- Após integração via PR na `main` (com workflow `.github/workflows/pr.yml` verde), cabe ao operador confirmar em produção: SHA e alvo do atualizador (`deploy/investir-atualizar.sh`), units e permissões, `/saude`, `/saude/pronto`, `/saude/detalhe`, `/api/saude`, integridade da memória, snapshots recuperáveis (`investir-copia`), frescor das rotinas e primeiro ciclo real com artefatos Damodaran e frames SEC.
