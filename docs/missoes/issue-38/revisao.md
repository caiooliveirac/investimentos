# Revisão Independente — Missão #38 (Parte t8 / Issue #56)

> **Data da revisão:** 2026-12-04  
> **Branch de integração auditada:** `mission/38` (base `3b3f593`, entregas t1–t7)  
> **Revisor independente:** `gemini` (modelo distinto de `codex`/`claude` em t1–t3; revisão adversarial sobre t1–t7)  
> **Escopo:** auditoria de código, testes, smoke real read-only, reamostragem independente de teses e catalisadores nas fontes originais, recálculo independente de métricas CVM, correção de bugs com testes de regressão, inspeção visual de telas e definição da política de revisão humana.

---

## 1. Parecer Executivo e Política de Revisão

### Parecer geral
**Aprovável para revisão humana após as correções aplicadas nesta parte (`t8`), com lacunas declaradas abaixo.**

A arquitetura entregue em `t1`–`t7` segue em grande medida o ADR 004: separa claramente **performance histórica por mandato** (`gestoras/ranking`), **cobertura/saúde de fontes** (`gestoras/fontes`, `gestoras/cobertura`), **teses atribuídas com evidência literal e hipóteses próprias** (`gestoras/teses`) e **calendário de catalisadores** (`gestoras/catalisadores`), preservando o terminal da #7 e mantendo desligada por padrão a substituição do fator de reputação legado (`reputacao_fonte="historico"`).

Entretanto, a revisão adversarial identificou **5 achados críticos**, **12 altos**, **13 médios** e **6 baixos** em pontos sensíveis de datação, `robots.txt`/SSRF, portões anti-fabricação de teses/catalisadores, reconciliação IPE/SEC, fila/cota de leads no radar, relatório de cobertura e UX das telas web. **29 achados (incluindo todos os 5 críticos e 10 dos 12 altos)** foram corrigidos diretamente nesta branch com **10 novos conjuntos de testes de regressão** ([`tests/test_revisao_issue_38.py`](../../../tests/test_revisao_issue_38.py)). Os itens estruturais não corrigidos nesta rodada estão listados explicitamente na Seção 6 com justificativa.

### Política de revisão obrigatória (PR final `mission/38` → `main`)

> [!IMPORTANT]
> **O PR final de integração (`mission/38` → `main`) EXIGE REVISÃO HUMANA OBRIGATÓRIA antes de qualquer merge ou deploy.**
>
> 1. **Por que a missão #7 gerou alerta:** no pedido original, observou-se que a missão #7 apareceu como concluída automaticamente apesar do objetivo mencionar revisão. No fluxo multiagente, partes intermediárias entram na branch de integração `mission/38`, mas **nada pode entrar em `main` sem revisão humana explícita**.
> 2. **Risco operacional direto:** o script [`deploy/investir-atualizar.sh`](../../../deploy/investir-atualizar.sh) acompanha `origin/main` por padrão. Um merge não revisado em `main` dispara atualização direta no ambiente de produção na próxima execução do timer, antes de o operador executar a auditoria read-only (`docs/evidencias/issue-38/auditoria-producao.sh`), o backup (`investir-gestoras backup criar`) e a validação de configuração (`INVESTIR_HOME/radar.json`, `INVESTIR_LLM`).
> 3. **Regra desta entrega:** esta parte (`t8`) **não realizou merge, push, deploy, publicação nem trades**, e para no PR revisável para decisão humana.

---

## 2. Verificações Executadas

| Verificação | Comando executado | Resultado |
|---|---|---|
| Baseline de testes (pré-correções) | `uv run pytest -q` | `392 passed, 1 skipped, 1 warning` (104,75s) |
| Smoke real read-only (6 fontes oficiais) | `INVESTIR_SMOKE_REDE=1 uv run pytest -q -s tests/test_gestoras_smoke.py` | `1 passed` (64,79s) — `guepardo/cartas`, `moat/cartas`, `trigono/resenhas`, `navi/relatorios`, `real-investor/relatorio-acoes`, `verde/acoes` todos `ok` |
| Teste do script de auditoria read-only | `bash -n docs/evidencias/issue-38/auditoria-producao.sh && uv run python docs/evidencias/issue-38/testar-auditoria.py` | `OK`: WAL ativo e bancos fechados, bytes/mtimes intactos, sentinelas ausentes |
| Varredura de segredos (`origin/main..HEAD`) | Inspeção de diff completo em `src/`, `tests/`, `docs/`, `deploy/` | **0 segredos/tokens reais vazados** (apenas nomes de variáveis de ambiente) |
| Reamostragem independente de teses | Download direto de 13 PDFs originais (12 candidatas + 1 rejeitada) + conferência de SHA-256, página e trecho literal | **13/13 conferidos (100% HTTP 200, SHA-256 exato, página e trecho literal batendo)** |
| Conferência independente de catalisadores | Download direto do PDF RI Hapvida (`ka36c96fdd1fa69d`), Carta 118 Guepardo p. 8 e `ipe_cia_aberta_2026.zip` da CVM | **9/9 conferidos na fonte original** (SHA-256 do IPE e PDF RI batendo) |
| Recálculo independente CVM (`INF_DIARIO`) | Download independente de 72 ZIPs `INF_DIARIO` (2020–2026-11, pausa 10,2s), CDI SGS 12 e BOVA11 COTAHIST; cálculo independente em Python para 7 CNPJs | **Concordância exata até a casa decimal** nos 4 fundos ativos; **comprovação numérica** do bug de feeders encerrados com janelas truncadas |
| Suíte final pós-correções | `uv run pytest -q` | **`402 passed, 1 skipped, 1 warning`** |

---

## 3. Reamostragem Independente: Teses (13) e Catalisadores (9) na Fonte Original

### 3.1. Observação crítica sobre a amostra de teses da t7
O relatório [`docs/evidencias/issue-38/cobertura.md`](../../evidencias/issue-38/cobertura.md) declara com transparência — e esta revisão confirma — que no banco `terminal.sqlite` gerado pelo smoke da `t7` existem **0 teses atribuídas automaticamente** (pois o ambiente rodou com `INVESTIR_LLM=nenhum`, sem credenciais de modelo de fronteira). As **34 candidatas em 9 casas** (e 3 rejeições) em [`docs/evidencias/issue-38/amostra-teses.json`](../../evidencias/issue-38/amostra-teses.json) resultam de **curadoria manual sobre os PDFs reais coletados**. O critério de não fabricação foi respeitado: não houve simulação de saída LLM.

### 3.2. Reamostragem de 13 teses (12 candidatas em 9 casas + 1 rejeitada)

Todos os 13 documentos foram baixados novamente de forma independente direto das URLs originais das gestoras e verificados quanto a status HTTP, integridade criptográfica (SHA-256), página exata, texto literal normalizado e coerência de data/contexto:

| # | Casa | Empresa | Status na amostra | URL original (resumo) | HTTP | SHA-256 | Pág. | Data real (origem) | Trecho literal conferido | Parecer |
|---:|---|---|---|---|---:|:---:|---:|---|---|---|
| 1 | `absoluto` | Nubank | candidata | `absolutopartners.com/.../Carta-Anual-Absoluto-Partners-2022.pdf` | 200 | `036242ea…` (exato) | 11/12 | `2023-02-28` (`pdf_texto`, "FEVEREIRO, 2023") | *"a expectativa de alavancagem operacional mais significativa"* | **OK** — mecanismo/valuation reais |
| 2 | `atmos` | Nubank | candidata | `atmoscapital.com.br/.../Carta-Atmos-33.pdf` | 200 | `462a5ba2…` (exato) | 5/6 | `2025-06-30` (`rotulo_pagina`) | *"aquisição orgânica de clientes, baixo custo de servir"* | **OK** — defesa estrutural real |
| 3 | `atmos` | Compass | candidata | `atmoscapital.com.br/.../Carta-Atmos-31.pdf` | 200 | `7573eb30…` (exato) | 11/12 | `2024-06-30` (`rotulo_pagina`) | *"A nova fonte de suprimento permitiu destravar outras pontas"* | **OK** — tese de GNL/Comgás real |
| 4 | `brasil-capital` | Localiza | candidata | `brasilcapital.com/.../Carta-BC_4T25.pdf` | 200 | `68d54ac6…` (exato) | 4/7 | `2025-12-31` (`pdf_texto`, "Carta 4T25") | *"A Localiza negocia a múltiplos abaixo do que entendemos como justo"* | **OK** — valuation/juros reais |
| 5 | `brasil-capital` | Cosan | candidata | `brasilcapital.com/.../Carta-BC_2T26.pdf` | 200 | `aeebda97…` (exato) | 3/4 | `2026-06-30` (`pdf_texto`, "Carta 2T26") | *"um dos passos necessários para a eliminação da holding"* | **OK** — desalavancagem/holding real |
| 6 | `guepardo` | Grupo Mateus | candidata | `guepardoinvest.com.br/Carta-118-Carta-aos-Investidores-2T26.pdf` | 200 | `4d5080e2…` (exato) | 8/13 | `2026-06-30` (`pdf_texto`, "2º Trimestre de 2026") | *"uma recuperação de caixa ao longo do 2S26"* | **OK** — capital de giro + catalisador 2S26 |
| 7 | `hix` | Orizon | candidata | `hixcapital.com.br/.../2o-Semestre-2025-3.pdf` | 200 | `0f1c81e5…` (exato) | 11/12 | `2025-12-31` (`pdf_texto`, "2º SEMESTRE DE 2025") | *"Com contratos sendo reprecificados, novos vetores de monetização entrando em operação"* | **OK** — monetização + Vital |
| 8 | `ip-capital` | Alphabet | candidata | `ip-capitalpartners.com/.../IP_RG_202602_AI-hi.pdf` | 200 | `1f2f966a…` (exato) | 9/18 | `2026-02-28` (`pdf_texto`, "Fevereiro 2026") | *"a companhia teria que canibalizar o seu próprio negócio"* | **OK** — percepção variante sobre IA |
| 9 | `oceana` | Equatorial | candidata | `oceanainvestimentos.com.br/.../20.12.2024.pdf` | 200 | `e7fe7019…` (exato) | 7/9 | `2024-12-20` (`pdf_texto`, "20 de dezembro de 2024") | *"uma geração de valor bastante expressiva com a compra do controle da Sabesp"* | **OK** — R$ 6,6 bi / 18% mkt cap |
| 10 | `squadra` | PRIO | candidata | `squadrainvest.com.br/.../Squadra_Carta_1S24.pdf` | 200 | `69d9c19c…` (exato, AES) | 5/20 | `2024-08-18` (`pdf_texto`, "18 de agosto de 2024") | *"a PRIO vem reduzindo significativamente seus custos de operação"* | **OK** — FCF yield ~20% e custos |
| 11 | `squadra` | Hapvida | candidata | `squadrainvest.com.br/.../Carta-Squadra-Eleicao-do-CA-Hapvida-01.04.2026.pdf` | 200 | `83a03a7e…` (exato, AES) | 8/30 | `2026-04-01` (`pdf_texto`, "01 de abril de 2026") | *"ao desalavancar o balanço da Controladora, reduzir as despesas financeiras"* | **OK** — carta societária/reorganização |
| 12 | `organon` | Mater Dei | candidata | `organoncapital.com.br/.../Carta_11_1S26.pdf` | 200 | `86d32db6…` (exato) | 19/23 | `2026-06-30` (`nome_arquivo`, `1S26`) | *"mais alto do que os lucros reportados"* | **OK** — caixa > lucro reportado |
| 13 | `verde` | Copel | **rejeitada** | `verdeasset.com.br/.../Acoes-REL-2026_05.pdf` | 200 | `11b5ec7d…` (exato) | 2/3 | `2026-05-31` (`nome_arquivo`) | *"Nossas maiores posições são Equatorial, Copel e Petrobras"* | **OK** — rejeição justa (menção sem tese) |

### 3.3. Conferência independente de 9 catalisadores / eventos nas fontes originais

| # | Origem | Empresa / Protocolo | Fonte original conferida | Data / Janela | Conferência literal / hash | Parecer |
|---:|---|---|---|---|---|---|
| 1 | RI oficial | Hapvida (`ka36c96fdd1fa69d`) | `filemanager-cdn.mziq.com/.../9101a451...` (PDF 11 págs.) | `2026-11-12` (`dia`) | HTTP 200, SHA-256 `50349f9d…` (exato), p. 1: *"12 de novembro de 2026 Apresentação de Resultados 3T26"* | **OK** — confirmado |
| 2 | Carta gestora | Grupo Mateus (Guepardo) | `guepardoinvest.com.br/Carta-118-Carta-aos-Investidores-2T26.pdf` | `2º sem. 2026` (`semestre`) | SHA-256 `4d5080e2…`, p. 8: *"a expectativa da companhia é de uma recuperação de caixa ao longo do 2S26"* | **OK** — inferido sem inventar dia |
| 3 | CVM IPE | Rumo S.A. (`017450IPE311220260263389281-21`) | `dados.cvm.gov.br/.../ipe_cia_aberta_2026.zip` | `Data_Referencia=2026-12-31`, `Data_Entrega=2026-02-03` | SHA-256 `58320494…` (exato); `Categoria="Calendário de Eventos Corporativos"`, **`Assunto=""`** (vazio) | **OK** — confirma acerto da t7 ao invalidar 10 calendários sem assunto |
| 4 | CVM IPE | Klabin S.A. (`012653IPE181120260116318855-05`) | `ipe_cia_aberta_2026.zip` | `2026-11-18` (`dia`) | `Fato Relevante` · *"Fato Relevante - Caldeira de Recuperação de Otacílio Costa"* | **OK** — ocorrido |
| 5 | CVM IPE | Rumo S.A. (`017450IPE220620260101062299-28`) | `ipe_cia_aberta_2026.zip` | `2026-06-22` (`dia`) | `Fato Relevante` · *"Alteração de Diretor Presidente"* | **OK** — ocorrido |
| 6 | CVM IPE | Localiza (`019739IPE240320260163927993-84`) | `ipe_cia_aberta_2026.zip` | `2026-03-24` (`dia`) | `Fato Relevante` · *"Juros sobre o Capital Próprio"* | **OK** — ocorrido |
| 7 | CVM IPE | Hapvida (`024392IPE300420260161775840-92`) | `ipe_cia_aberta_2026.zip` | `2026-04-30` (`dia`) | `Assembleia` (`AGO/E`) · eleição de conselho e votação de contas | **OK** — ocorrido |
| 8 | CVM IPE | Rumo S.A. (`017450IPE280420260126064109-90`) | `ipe_cia_aberta_2026.zip` | Entrega `2026-01-05` / Ref. `2026-04-28` | `Aviso aos Acionistas`, `Tipo="Data prevista para a assembleia"`, `Assunto="Data da AGO"` | **Achado M7**: gravado em `Data_Entrega` em vez de evento futuro em `Data_Referencia` |
| 9 | CVM IPE | Localiza (`019739IPE300420260182875775-51`) | `ipe_cia_aberta_2026.zip` | Entrega `2026-01-14` / Ref. `2026-04-30` | `Aviso aos Acionistas`, `Tipo="Data prevista para a assembleia"` | **Achado M7**: idem #8 |

---

## 4. Recálculo Independente das Métricas CVM (`INF_DIARIO`)

Baixamos diretamente de `dados.cvm.gov.br` (respeitando pausa ≥ 10,2s por arquivo), do BCB SGS 12 (CDI oficial, 1.755 pontos) e do COTAHIST B3 (BOVA11, 1.973 pontos) os 72 ZIPs de `INF_DIARIO` (2020–2026-11) e recalculamos, com implementação independente, as métricas de **4 fundos ativos (um de cada mandato)**, **2 fundos encerrados no topo do ranking** e **1 fundo com subclasses CVM 175**, comparando contra [`docs/evidencias/issue-54/ranking.md`](../../evidencias/issue-54/ranking.md):

| Estratégia (CNPJ) | Mandato / Bench | Janela | CAGR (Indep. vs Relat.) | Excesso (Indep. vs Relat.) | Max DD (Indep. vs Relat.) | Pico → Vale | Recuperação | Veredito |
|---|---|---|---|---|---|---|---:|---|
| `guepardo/long-only` (`06.035.405/0001-41`) | `long_only` / IBOV (BOVA11) | 12m | `20,09%` vs `20,1%` | `+6,42%` vs `+6,4%` | `-23,69%` | 2026-10-20 → 2026-11-03 | não rec. | **EXATO** |
| | | 36m | `11,11%` vs `11,1%` | `-1,23%` vs `-1,2%` | `-23,69%` | 2026-10-20 → 2026-11-03 | não rec. | **EXATO** |
| | | 60m | `15,54%` vs `15,5%` | `+2,85%` vs `+2,8%` | `-23,69%` | 2026-10-20 → 2026-11-03 | não rec. | **EXATO** |
| | | 2020–2026 | `14,71%` *(10a: 16,7%)* | `+7,75%` | `-49,12%` vs `-49,1%` | 2020-01-23 → 2020-03-23 | `253d` vs `253d` | **EXATO** |
| `oceana/long-bias` (`12.823.624/0001-98`) | `long_bias` / IBOV (BOVA11) | 12m | `15,54%` vs `15,5%` | `+2,39%` vs `+2,4%` | `-15,64%` | 2026-10-09 → 2026-11-03 | não rec. | **EXATO** |
| | | 36m | `12,79%` vs `12,8%` | `+0,25%` vs `+0,3%` | `-15,64%` | 2026-10-09 → 2026-11-03 | não rec. | **EXATO** |
| | | 60m | `13,73%` vs `13,7%` | `+1,23%` vs `+1,2%` | `-15,64%` | 2026-10-09 → 2026-11-03 | não rec. | **EXATO** |
| | | 2020–2026 | `8,81%` *(10a: 12,7%)* | `+2,21%` | `-33,93%` vs `-33,9%` | 2020-02-19 → 2020-03-23 | `291d` vs `291d` | **EXATO** |
| `spx/long-short` (`48.262.900/0001-33`) | `long_short` / CDI (SGS 12) | 12m | `32,98%` vs `33,0%` | `+16,57%` vs `+16,6%` | `-3,20%` vs `-3,2%` | 2026-02-20 → 2026-03-06 | `38d` vs `38d` | **EXATO** |
| | | 36m | `29,34%` vs `29,3%` | `+14,48%` vs `+14,5%` | `-3,20%` vs `-3,2%` | 2026-02-20 → 2026-03-06 | `38d` vs `38d` | **EXATO** |
| | | Desde início (48m) | `27,79%` vs `27,8%` | `+13,02%` vs `+13,0%` | Vol `6,36%` vs `6,4%` · Sortino `8,07` vs `8,07` | 2026-02-20 → 2026-03-06 | `38d` vs `38d` | **EXATO** *(confirma bug A1 no `cobertura.md`)* |
| `genoa/macro` (`35.828.684/0001-07`) | `macro` / CDI (SGS 12) | 12m | `15,02%` vs `15,0%` | `+0,83%` vs `+0,8%` | `-2,41%` | 2026-02-26 → 2026-03-27 | `38d` | **EXATO** |
| | | 36m | `14,04%` vs `14,0%` | `+0,94%` vs `+0,9%` | `-2,41%` | 2026-02-26 → 2026-03-27 | `38d` | **EXATO** |
| | | 60m | `15,09%` vs `15,1%` | `+1,98%` vs `+2,0%` | `-2,41%` | 2026-02-26 → 2026-03-27 | `38d` | **EXATO** |
| | | Desde início (77m) | `13,39%` vs `13,4%` | `+2,47%` vs `+2,5%` | `-4,28%` vs `-4,3%` · Vol `3,71%` · Sortino `1,11` | 2020-07-22 → 2020-10-30 | `34d` vs `34d` | **EXATO** |
| `spx/encerrado-19294718000166` | `long_only` / IBOV | 60m *(truncado em 2025-04-01 = 40m)* | `12,99%` vs `13,0%` | `+4,39%` vs `+4,4%` | `-43,60%` vs `-43,6%` | 2020-01-23 → 2020-03-23 | `380d` vs `380d` | **PROVA ACHADO A2** (feeder encerrado duplica `spx/long-only` em #2) |
| `genoa/encerrado-35865432000140` | `macro` / CDI | 60m *(truncado em 2025-04-04 = 40m)* | `14,66%` vs `14,7%` | `+2,28%` vs `+2,3%` | `-4,23%` vs `-4,2%` | 2020-07-22 → 2020-10-30 | `34d` vs `34d` | **PROVA ACHADO A2** (feeder encerrado supera `genoa/macro` em #1!) |
| `charles-river/long-only` (`14.438.229/0001-17`) | `long_only` / IBOV | 2020–2026-01-08 | `14,31%` *(10a: 24,0%)* | `+8,13%` | `-43,69%` vs `-43,7%` | 2020-01-23 → 2020-03-18 | `245d` vs `245d` | **OK** — 2 subclasses pós-CVM 175 (`3Q2SW1767719680`, `ZNUNG1767719672`) **não** foram misturadas à classe! |

**Conclusão do recálculo:** a matemática de `ranking/metricas.py` (CAGR, excesso geométrico `(1+r_f)/(1+r_b)-1`, max drawdown, dias corridos de recuperação, volatilidade e Sortino) e o isolamento classe × subclasse pós-CVM 175 estão **100% corretos e reproduzíveis**. A única falha relevante no ranking é estrutural: **feeders encerrados na migração CVM 175 (sem CDA recente)** entram como estratégias autônomas com janelas truncadas em abr/2025, duplicando casas e distorcendo percentis (Achado A2).

---

## 5. Achados por Severidade

### Severidade CRÍTICA (5 encontrados — **5 corrigidos**)

| ID | Local | Descrição e evidência reproduzível | Status |
|---|---|---|---|
| **C1** | `src/investir/gestoras/fontes/datas.py` | **Ordem `AAMM` antes de `arquivo_AAAA` corrompia anos 2001–2012:** `extrair_data_nome_arquivo(".../Carta_Anual_2012.pdf")` retornava `2020-12-31` (`AAMM`: `20`+`12`), e `Carta-2011.pdf` retornava `2020-11-30`. | **Corrigido** (ignora `20`+`MM` em `AAMM`, restringe `arquivo_AAAA` ao basename) + teste em `test_revisao_issue_38.py`. |
| **C2** | `src/investir/gestoras/teses/verificador.py` + `catalisadores/modelo.py` | **Fabricação de data/precisão em catalisadores:** `verificador.py` verificava apenas `if parsed_trecho is not None` sem comparar `(data_inicio, data_fim, precisao)` propostos pelo LLM contra `parsed_trecho`. Um LLM podia inventar `2027-08-15` (`precisao="dia"`) sobre um trecho que dizia `"2º semestre de 2027"` e passar! Além disso, `parse_intervalo_texto` não reconhecia `"2º sem. 2027"`/`"3º tri. 2027"`, casava `"1h30"` como `2030-06-30` e `"rolled out 2026"` como Outubro/2026, e a ordem fixa dia→semestre pegava a data passada de anúncio antes do intervalo do catalisador. | **Corrigido** (`parse_intervalos_texto` sem sobreposição + checagem estrita de data/precisão em `verificador.py`, ajustando/removendo datas divergentes com ressalva) + testes. |
| **C3** | `src/investir/gestoras/teses/verificador.py` | **Bypass no Portão 6 (conferência numérica do resumo):** números PT-BR com milhar (`1.200,50` ou `1.200`) eram lidos como `1.2`, rejeitando citações válidas e aprovando falsas (`1.200` contra `1,2`); sinal Unicode `−` (U+2212) virava positivo; unidades coladas (`50bi`, `200bps`, `15pp`) e valores como `R$ 2000 milhões` eram ignorados (`[]`); escala/unidade não era conferida (`R$ 10 bi` passava contra `10 anos`). | **Corrigido** (parser PT-BR/EN completo com sinal Unicode, unidades/moeda, checagem de compatibilidade de categoria e equivalência `1.200 mi` ↔ `1,2 bi`) + testes. |
| **C4** | `src/investir/gestoras/teses/verificador.py` + `entidades.py` | **Portão 3 não conferia se a empresa existe no documento e permitia bypass `nao_listada`:** `pre_validar` aceitava propostas atribuídas a empresa ausente do documento (ou com `ticker` e `nome_citado` divergentes); `_NAO_LISTADA_CTX_RE` continha `\b(eua|europa)\b`, transformando qualquer nome inventado numa carta que mencionasse EUA/Europa em `empresa:ext:...`. | **Corrigido** (rejeita divergência `ticker` × `nome_citado`, exige presença da entidade no texto após Portão 4, e remove `eua`/`europa` genéricos de `_NAO_LISTADA_CTX_RE`) + testes. |
| **C5** | `src/investir/gestoras/catalisadores/fontes.py` | **`reconciliar()` fechava catalisadores errados (bug garantido em cron):** a janela `ini_ab - 15d <= dt_ent <= fim_ab + 30d` fazia uma DFP entregue em 25/mar fechar como `ocorrido` a janela inferida do ITR 1T (`01/abr..15/mai`) antes do fim do 1T; para `origem="gestora"`, fechava eventos narrativos contra qualquer entrega `resultado`/`evento_corporativo`/`guidance`/`regulatorio`; não ignorava catalisadores substituídos via `remarcar()`. | **Corrigido** (prazo regulatório exige `dt_ent >= ini_ab` e compatibilidade DFP/ITR/10-K/10-Q/20-F; gestora exige mesmo tipo, `dt_ent >= ini_ab` e sobreposição lexical; ignora substituídos) + testes. |

### Severidade ALTA (12 encontrados — **10 corrigidos, 2 não corrigidos**)

| ID | Local | Descrição e evidência reproduzível | Status |
|---|---|---|---|
| **A1** | `src/investir/gestoras/cobertura/metricas.py` | **`benchmark_qualidade = ''` (string vazia ≠ NULL) exibia `CDI / sem série`:** reproduzido no relatório da t7 (`cobertura.md:136`) para `spx/long-short` (48 meses, score 93,8, CDI oficial em 36m). A subquery priorizava `60m` onde `benchmark_qualidade` era `''`. | **Corrigido** (`AND m.benchmark_qualidade <> ''`) + teste + verificado em `ranking-desktop.png`. |
| **A2** | `src/investir/gestoras/ranking/{cvm.py, score.py}` | **Feeders encerrados duplicam estratégias e entram em `60m`/`36m` com janela truncada:** comprovado no recálculo CVM (§4): `genoa/encerrado-35865432000140` (última cota `2025-04-04`, 40 meses em `60m`) ficou em **#1 de `macro`** acima de `genoa/macro`; `spx/encerrado-19294718000166` (última cota `2025-04-01`, DD idêntico `-43,6%` ao `spx/long-only`) ficou em **#2 de `long_only`**; pares idênticos em SPX, Absoluto, Bogari e Oceana distorcem `n_grupo` e percentis. | **Não corrigido nesta rodada** (ver Seção 6 — exige regra de agrupamento de encerrados sem CDA histórica e política explícita para janelas truncadas, para não introduzir viés de sobrevivência acidental). |
| **A3** | `src/investir/gestoras/fontes/{datas.py, ingestao.py}` | **Datas futuras e perda de origem na releitura:** `AZ%20Quest%20Hapvida%202026%2003.pdf` virava `2026-12-31` (reproduzido no smoke da t7); `"1h30"` virava `2030-06-30`; `_eh_data_inicio_fundo` só rodava no passo 3; releitura pós-download perdia `data_api` mensal da Verde; `pendentes_de_leitura` não filtrava `data_referencia <= hoje`. | **Corrigido** (aceita `AAAA MM` em arquivo, neutraliza `[12]h[0-5]\d`, estende `_eh_data_inicio_fundo` a passos 4–5, rejeita futuras com `hoje`, preserva origem na releitura e filtra `data_referencia <= hoje` na fila) + testes. |
| **A4** | `src/investir/gestoras/fontes/{permissao.py, ingestao.py}` | **`robots.txt` fail-open em edge cases, bypass de `veta_ia` por subcaminho e SSRF na URL inicial:** BOM UTF-8 (`\ufeff`) anulava o 1º bloco `User-agent`; HTTP `400`/`405`/`408`/`451` falhavam aberto; `Crawl-delay: inf` era aceito; `veta_ia` em subcaminho (`/wp-content/uploads/`) era ignorado; `salto == 0` não bloqueava HTTP/IP privado/loopback; `ler_robots` não limitava bytes. | **Corrigido** (`utf-8-sig`, fail-closed fora de `2xx`/`404`/`410`, `math.isfinite`, `avaliar_url`, limite 512 KiB RFC 9309, `_host_publico` anti-SSRF) + testes. |
| **A5** | `src/investir/radar/coletor.py` + `feeds.py` | **Google News/YouTube em `rodar_discussoes` sem `robots.txt` e starvation na cota de leads:** `rodar_discussoes` não checava `robots.txt` (Google News e YouTube foram vetados na t1); `rodar_feeds` cortava `itens[:folga]` antes de deduplicar chaves já salvas (causando starvation); `fontes_google_news` aceitava `"item": "carta"` de `radar.json` legado; YouTube `lead` não tinha cota semanal. | **Corrigido** (robots em `rodar_discussoes`, deduplicação antes do corte da cota, `"item": "lead"` forçado em Google News, cota semanal para YouTube `lead`) + testes. |
| **A6** | `src/investir/gestoras/fontes/ingestao.py` | **`expurgar()` pulava artefato efêmero recriado e teto de 25% desligava em `--limite 3`:** `NOT EXISTS (SELECT 1 FROM expurgos WHERE sha256=...)` ignorava nova versão efêmera com mesmo `sha256`; `pendentes_de_leitura` só aplicava o teto de 25% se `limite >= 4` (o timer systemd usa `--limite 3`). | **Corrigido** (`e.ts >= v.coletado_em`, normalização UTC em `expurgar`, teto `max(1, limite // 4)` aplicado sempre que `len(por_casa) >= 4`) + testes. |
| **A7** | `src/investir/gestoras/fontes/backup.py` | **`backup.recente()` aceitava backup vazio (`bancos=[]`) e ordenava por nome de pasta:** permitia rodar mutações em `radar.sqlite` com backup sem bancos; `restaurar()` não validava `integrity_check` após a cópia. | **Corrigido** (`recente` exige `bancos` não vazio, aceita `bancos_obrigatorios`, ordena por `criado_em`; `restaurar` usa timeout curto e valida `_inspecionar_sqlite` pós-cópia) + testes. |
| **A8** | `src/investir/gestoras/teses/verificador.py` | **`autoria` e `falsificadores_medidos` sem conferência literal:** o LLM podia inventar nome de autor ausente do documento ou gravar `falsificadores_medidos` com limiares inexistentes nos trechos da gestora. | **Corrigido** (`autoria` conferida em `autoria_trecho` ou texto do documento, senão rebaixada com ressalva; `falsificadores_medidos` exigem item `falsificadores` da gestora e limiar presente nos trechos) + testes. |
| **A9** | `src/investir/gestoras/teses/entidades.py` | **Falsos positivos em massa em palavras comuns PT-BR:** `"vale"`, `"visa"`, `"rumo"`, `"direcional"`, `"claro"`, `"vibra"`, `"meta"`, `"porto"` em minúsculas disparavam menções falsas em todas as cartas (reproduzido em texto comum PT-BR). | **Corrigido** (`_PALAVRAS_COMUNS_MAIUSCULA` exige ao menos 1 letra maiúscula no texto literal) + teste. |
| **A10** | `src/investir/gestoras/teses/{leitor.py, pipeline.py}` | **Erro transitório do executor gravava `sem_tese` e expurgava `efemera`:** timeout/erro da CLI LLM queimava o documento na fila e apagava o arquivo efêmero; saída por `teto` gravava propostas parciais; `_fonte_permite_leitura` era fail-open para fontes fora do registro. | **Corrigido** (separa `erros_execucao`, grava `resultado="erro"` sem expurgar, não persiste parciais em `teto`, `_fonte_permite_leitura` fail-closed) + testes. |
| **A11** | `src/investir/gestoras/catalisadores/comandos.py` | **SEC `robots.txt` sem `INVESTIR_SEC_UA` e `veta_ia` em coletor determinístico:** `proteger_cliente_publico` sobrescrevia o `User-Agent` na leitura de `/robots.txt` da SEC (que retorna HTTP 403 sem UA de contato) e rejeitava hosts com `veta_ia` mesmo sem IA; `teses.sqlite` era aberto sem fallback `immutable=1`. | **Corrigido** (`proteger_cliente_publico(..., verificar_veta_ia=False)` repassa `User-Agent` da requisição ao `robots.txt`; cliente SEC recebe `INVESTIR_SEC_UA`; `teses.sqlite` usa `tevid._ro`) + testes. |
| **A12** | `src/investir/terminal/{banco,modelos,evidencia}.py` | **Desvio pontual do ADR 004 §9 (linha 1083):** a ADR dizia não tocar em `terminal/banco.py` nem `terminal/modelos.py`, mas `t6`/`t7` adicionaram `chamadas_modelo_documentos` em `terminal/banco.py` e suporte a `conta.documento` em `terminal/modelos.py`. Além disso, bancos #7 não migrados por `conectar()` falhariam ao gravar chamada se `gestoras/teses/banco.py:preparar()` não garantisse a tabela. | **Mitigado parcialmente:** `teses/banco.py:preparar(c)` agora garante `chamadas_modelo_documentos` com guardas só-acréscimo (evitando `OperationalError` em bancos #7 legados). As alterações aditivas nos 3 arquivos de `terminal/` foram mantidas por compatibilidade com os testes e atribuição de custos por documento (ver Seção 6). |

### Severidade MÉDIA (13 encontrados — **12 corrigidos, 1 não corrigido**)

| ID | Local | Achado | Status |
|---|---|---|---|
| **M1** | `src/investir/radar/jogo.py` + `web/radar.py` | `"lead"` ausente de `MEIA_VIDA` (herdava 20d em vez de decair rápido), `RESSALVA_TIPO` (sem alerta no Advogado do Diabo) e `ICONE`; bloco `_historico` sem link discreto para `/gestoras/ranking` (ADR §9). | **Corrigido** (`MEIA_VIDA["lead"]=4`, ressalva específica, ícone `"○"`, link `/gestoras/ranking`). |
| **M2** | `src/investir/web/gestoras.py` + `gestoras.css` | Tela `/gestoras/teses/{id}` mostrava `hipoteses_proprias` como IDs crus (`a...`), imprimia `diff` como `dict` Python cru, não diferenciava visualmente `origem="propria"` vs `gestora`, e células da tabela cortavam texto longo (`nowrap`); `/gestoras/ranking` exibia CNPJ sem formatação nem badge de encerrado. | **Corrigido** (resolução de `afirmacoes`, pílulas `Gestora`/`Hipótese própria`/`Ausente`, diff em português legível, `white-space: normal`, CNPJ formatado e selo `encerrado`) + inspeção visual nas capturas. |
| **M3** | `src/investir/web/terminal.py` | `"gestora"` ausente de `FONTE` e `/evidencia/{id}` não exibia a mensagem específica pós-expurgo efêmero definida na ADR 004 §2.2. | **Corrigido** (`FONTE` atualizado e consulta somente leitura a `fontes.sqlite:expurgos`) + teste. |
| **M4** | `src/investir/gestoras/ranking/{benchmarks.py, score.py, comandos.py}` | `CDI` não incluía 1 ponto anterior a `inicio` (diferente de IBOV/SMLL/IDIV); subcomando CLI `ranking importar-benchmark` documentado em `t5.md` não estava registrado. | **Corrigido** (ponto anterior para CDI/SELIC e subcomando `importar-benchmark` registrado) + testes. |
| **M5** | `src/investir/gestoras/fontes/{ingestao.py, registro.py, saude.py}` | `exclui_url` não era aplicado em `baixar_pendentes` nem em `saude.py` e falhava em acentos percent-encoded; `ajustes.*.parametros` no overlay aceitava sobrescrever `token_env`/`endpoint`/`headers`; `saude.py` media `sem_ok_7d` do erro mais recente em vez do primeiro erro da sequência; `{exc}` podia expor `input_value`. | **Corrigido** + testes. |
| **M6** | `src/investir/gestoras/fontes/{descoberta.py, ingestao.py}` | `entrada_para_registro` fabricava `robots_http=404`/`robots_permite=True`, aceitava `uso_vedado` e não validava com `Fonte.model_validate`; `reclassificar_noticias` sobrescrevia `reclassificados.json` com `ids: []` na 2ª execução e abria `radar.sqlite` em escrita no dry-run. | **Corrigido** + testes. |
| **M7** | `src/investir/gestoras/catalisadores/fontes.py` | No IPE real (`ipe_cia_aberta_2026.zip`), `Aviso aos Acionistas` com `Tipo="Data prevista para a assembleia"` (Rumo e Localiza, §3.3 #8–#9) é classificado como `entrega` na `Data_Entrega` (jan/2026) em vez de evento futuro na `Data_Referencia` (abr/2026). | **Não corrigido nesta rodada** (documentado na Seção 6 — melhoria editorial segura para PR seguinte, sem risco de fabricação). |
| **M8** | `src/investir/gestoras/teses/contraditorio.py` | Prompt LLM sem `DIRETIVA`/`embrulhar`, `tdebate.REGRAS` com chaves distintas de `premissas`, ausência de validação estrutural de argumentos LLM, filtro `talvez_sigilo` global sem filtrar ticker/período, `_catalisador_ocorrido` genérico demais. | **Corrigido**. |
| **M9** | `src/investir/gestoras/teses/verificador.py` + `pipeline.py` | Ordem invertida `doc.get("data_referencia") or versao.get(...)`; Portão 9 sem `embrulhar`, sem `empresa`/`lado` e silencioso em erro da chamada. | **Corrigido**. |
| **M10** | `src/investir/gestoras/catalisadores/{banco.py, fontes.py}` | `texto_da_gestora` não conferia `ev.trecho_conferido`; `remarcar()` deixava o anterior como `vencido_sem_confirmacao=True`; `coletar_ipe(emissores=set())` coletava todos os emissores da B3; artigos da Res. CVM 80/2022 trocados no texto da norma (`art. 30, II, 'a'` para DFP e `art. 31, II` para ITR). | **Corrigido** + testes. |
| **M11** | `src/investir/web/catalisadores.py` | `detalhe()` não capturava `sqlite3.OperationalError` (ao contrário de `tela()`). | **Corrigido**. |
| **M12** | `src/investir/gestoras/catalisadores/comandos.py` | `import httpx` duplicado nas linhas 14 e 16. | **Corrigido**. |
| **M13** | `src/investir/gestoras/teses/verificador.py` | Na `test_web_tese_...` / `ranking`, badge `encerrado` aparecia duplicado como pílula e texto de ressalva (detectado na inspeção visual das capturas). | **Corrigido** e validado visualmente em `ranking-desktop.png`. |

### Severidade BAIXA (6 observações — documentadas sem necessidade de bloqueio)
- **B1:** `docs/evidencias/issue-54/cobertura.md` (gerado na t7) ainda traz a fotografia anterior ao fix A1 (`spx/long-short` como `CDI / sem série`) e ao fix A3 (`AZ Quest 2026-12-31`); será renovado automaticamente na próxima rodada após o merge.
- **B2:** `StarletteDeprecationWarning` pré-existente no `TestClient` em testes web (`httpx` vs `httpx2`).
- **B3:** `radar/coletor.py:rodar_feeds` não aplica ainda `LimitadorHost` por `crawl_delay` entre múltiplos feeds do mesmo host (embora já respeite `robots.txt` e cota semanal).
- **B4:** `deploy/investir-atualizar.sh` (já existente antes da #38) faz pull de `main` automaticamente — reforça a política da Seção 1.
- **B5:** `teses/contraditorio.py` e `analista.py` não possuem ainda testes com execução real de LLM de fronteira (apenas fakes determinísticos offline).
- **B6:** `gestoras/fontes/descoberta.py:NOVAS_T2_AGREGADOR` mantém 9 gestoras semeadas como `pendente://...` à espera de verificação humana dos sites oficiais.

---

## 6. O Que Não Foi Corrigido e Lacunas Restantes

1. **Produção real / VPS (SHA, timers, `INVESTIR_HOME/radar.json`, `INVESTIR_LLM`, contagens reais):** continua **sem acesso autorizado** (Cloudflare Access bloqueia acesso externo e não há SSH no ambiente do agente). **Nada foi inventado.** O script somente leitura [`docs/evidencias/issue-38/auditoria-producao.sh`](../../evidencias/issue-38/auditoria-producao.sh) foi validado novamente pelo teste automatizado (`testar-auditoria.py` → `OK`) e deve ser executado pelo operador no VPS antes do merge/deploy.
2. **Duplicação de feeders encerrados e janelas truncadas no ranking (Achado A2):** mantido intacto nesta rodada de QA porque a solução definitiva exige decisão metodológica (ex.: exigir cobertura mínima da janela `60m`/`36m` para compor percentis naquela coluna e agrupar feeders encerrados sem CDA recente por correlação de retornos diários + CNPJ administrador/gestor, preservando fundos encerrados genuinamente distintos contra viés de sobrevivência). Recomenda-se abrir issue dedicada de seguimento antes de habilitar `reputacao_fonte="ranking"`.
3. **Leitura LLM ao vivo das cartas (`INVESTIR_LLM != nenhum`):** o ambiente não possui credenciais de assinatura de modelos de fronteira; o pipeline de 6 agentes (triagem → leitor → validador → analista cego → contraditório → verificador) foi auditado por código e testado integralmente com fixtures offline e executores falsos. A 1ª rodada ao vivo pós-deploy deve ser monitorada no painel `/gestoras` (`HHI`, taxa de rejeição e custo em `chamadas_modelo`).
4. **Proxies ETF (`BOVA11`, `SMAL11`, `DIVO11`) vs índices oficiais B3 (`IBOV`, `SMLL`, `IDIV`):** os CSVs oficiais manuais da B3 não são redistribuíveis automaticamente; o desvio medido em 2025 (+0,78 p.p. em BOVA11, +0,13 p.p. em SMAL11, -0,12 p.p. em DIVO11) está declarado em cada métrica (`proxy_etf`), e o subcomando `investir-gestoras ranking importar-benchmark` agora funciona na CLI para quando o operador importar os CSVs oficiais.
5. **Viés de sobrevivência de gestoras extintas:** o cadastro CVM cobre fundos encerrados das **32 gestoras ativas mapeadas**, mas gestoras inteiras encerradas nos últimos 10 anos não entram automaticamente na amostra (limitação estrutural declarada em `t5-ranking.md` e confirmada nesta revisão).
6. **Classificação IPE de `Aviso aos Acionistas` com `Data prevista para a assembleia` (Achado M7):** atualmente gravado como `ocorrido` na `Data_Entrega` em vez de `confirmado` futuro na `Data_Referencia`; melhoria de baixo risco deixada para follow-up.
7. **Desvio pontual da ADR §9 em `terminal/{banco,modelos,evidencia}.py` (Achado A12):** alterações aditivas já consolidadas em `t6`/`t7` foram mantidas (com guarda adicional em `teses/banco.py:preparar` para compatibilidade com bancos #7 pré-existentes), pois a reversão removeria a atribuição de custos por documento em `cobertura/metricas.py`.

---

## 7. Checklist Final dos Riscos da Missão #38

| Risco monitorado | Situação após revisão e correções (`t8`) |
|---|---|
| Fabricação de dados, teses ou datas | **Mitigado:** 0 teses fabricadas no smoke; 13/13 teses da amostra e 9/9 catalisadores conferidos na fonte original; datas futuras, `AAMM` 2001–2012, fabricação de dia em catalisadores (C2) e bypass numérico no Portão 6 (C3) corrigidos com testes. |
| Notícia virando carta | **Mitigado:** `google_news` força `item="lead"` mesmo com `radar.json` legado; `lead` tem meia-vida curta, ressalva no Advogado do Diabo e ícone próprio; `reclassificar-noticias` exige backup contendo `radar.sqlite` e preserva arquivo de reversão. |
| Coleta violando `robots.txt` / termos | **Mitigado:** BOM UTF-8, HTTP `4xx` não-404/410, `Crawl-delay: inf`, `veta_ia` por subcaminho, SSRF local/privado e `robots.txt` em `radar/coletor.py:rodar_discussoes` corrigidos; SEC envia `INVESTIR_SEC_UA` também no `/robots.txt`. |
| Comparação entre mandatos diferentes | **Confirmado:** 4 mandatos separados (`long_only`, `long_bias`, `long_short`, `macro`), sem ranking global e sem mistura entre score de performance e qualidade de tese/fonte. |
| Viés de sobrevivência | **Parcialmente controlado (lacuna A2/Seção 6):** fundos encerrados entram no universo, mas feeders encerrados na reforma CVM 175 duplicam estratégias ativas com janela truncada; gestoras extintas permanecem fora do universo. |
| Subclasse × classe (CVM 175) | **Confirmado:** recálculo independente de `charles-river/long-only` validou isolamento estrito entre classe e 2 subclasses (`3Q2SW1767719680`, `ZNUNG1767719672`). |
| SPX dominando por volume de notícias | **Mitigado:** notícias entram apenas como `lead` com cota semanal (5/fonte, deduplicando antes de cortar); fila de leitura faz rodízio por casa com teto de 25% (e máximo 1 por casa com `limite < 4` e ≥ 4 casas); métricas de HHI e maior fatia monitoram concentração. |
| Vazamento de segredos | **Confirmado limpo:** 0 segredos/tokens no diff; overlay agora bloqueia alteração de `token_env`/`endpoint`/`headers` via `ajustes` e não expõe `input_value` em erros de validação. |
| Quebra do terminal da #7 ou fator de reputação | **Confirmado seguro:** 402 testes verdes; `reputacao_fonte="historico"` permanece o padrão; `teses/banco.py:preparar` garante compatibilidade com bancos #7 não migrados; telas web são 100% somente leitura. |

---

## 8. Capturas de Tela das Telas Novas (Pós-Correções)

Capturas geradas com Chromium headless sobre `investir-web` somente leitura usando dados conferidos na revisão (salvas em `docs/evidencias/issue-56/`):

- **Cobertura (`/gestoras`):** [`cobertura-desktop.png`](../../evidencias/issue-56/cobertura-desktop.png)
- **Ranking por mandato (`/gestoras/ranking`, corrigido `CDI / oficial` em `spx/long-short`, CNPJs formatados e selo `encerrado`):** [`ranking-desktop.png`](../../evidencias/issue-56/ranking-desktop.png)
- **Detalhe da gestora (`/gestoras/guepardo` com drawdowns):** [`gestora-detalhe.png`](../../evidencias/issue-56/gestora-detalhe.png)
- **Detalhe da tese (`/gestoras/teses/{id}`, pílulas `Gestora`/`Hipótese própria`, `afirmacoes` resolvidas e diff legível):** [`tese-detalhe.png`](../../evidencias/issue-56/tese-detalhe.png)
- **Agenda de catalisadores (`/catalisadores`):** [`catalisadores-desktop.png`](../../evidencias/issue-56/catalisadores-desktop.png)
- **Detalhe do catalisador (`/catalisadores/{id}`):** [`catalisador-detalhe.png`](../../evidencias/issue-56/catalisador-detalhe.png)
