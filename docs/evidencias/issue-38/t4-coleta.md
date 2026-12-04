# Missão #38 · t4 · Evidência de coleta real somente leitura (issue #48)

> Executado em **2026-12-04** em `INVESTIR_HOME` temporário isolado (`/tmp/investir-t4-coleta-final`),
> com `lote=2`, `max_paginas=2`, respeitando `robots.txt`, `Crawl-delay`, intervalo mínimo de 5 s por host
> e User-Agent `investir-pessoal/0.1 (leitura de documento publico; uso pessoal)`.
> Resumo estruturado: [`docs/evidencias/issue-48/coleta-resumo.json`](../issue-48/coleta-resumo.json).

## Resumo executivo

- **Gestoras no registro versionado:** 32 (28 fontes cadastradas: 26 ativas, 2 pausadas/vetadas, 4 `sem_arquivo`).
- **Gestoras com documentos baixados e texto extraído (`pypdf`/`html`):** **23** (meta de aceite: ≥ 12).
- **Gestoras com documentos baixados:** **24** (inclui Constellation, baixado e classificado como `sem_texto` por ser PDF-imagem sem OCR).
- **Totais na rodada:** 1277 documentos indexados (1222 com data real identificada), 45 baixados, 44 com texto extraído, **0 erros de rede/extração**.
- **Respeito a proibições:** **0 requisições** a sites bloqueados (`dynamo`, `opportunity`), **0 requisições** a agregadores (`quemtembocainveste`, `endurion`, `ledge`, `plutocrata`), **0 requisições** a gestoras `sem_arquivo` (`arx`, `tarpon`, `tempo`, `truxt`).
- **Backup consistente (`backup.criar` + `backup.verificar`):** `ok=True` em `gestoras/fontes.sqlite`.
- **PDFs criptografados da Squadra:** verificados ao vivo com `pypdf` + `cryptography` — 2 cartas extraídas (18 e 30 páginas, 130.690 caracteres).

## Contagens e justificativa por gestora (32 gestoras)

| # | Gestora | Fonte / Adaptador | Estado | Retenção | Indexados | Baixados | Com texto | Com data | Janela observada | Observação / justificativa |
|---|---|---|---|---|---:|---:|---:|---:|---|---|
| 1 | `guepardo` | `guepardo/cartas` (`lista_html`) | `ativa` | `integral` | 118 | 2 | 2 | 118 | 2005-03-31 .. 2026-06-30 | OK |
| 2 | `squadra` | `squadra/cartas` (`lista_html`) | `ativa` | `integral` | 21 | 2 | 2 | 20 | 2010-01-31 .. 2026-08-23 | PDFs AES sem senha lidos integralmente via `pypdf` + `cryptography`. |
| 3 | `bogari` | `bogari/cartas` (`lista_html`) | `ativa` | `integral` | 35 | 0 | 0 | 35 | 2008-07-31 .. 2021-04-30 | 35 cartas indexadas e datadas (2008-07..2021-04); todas anteriores a `backfill_desde=2021-12`. |
| 4 | `hix` | `hix/cartas` (`lista_html`) | `ativa` | `integral` | 32 | 2 | 2 | 31 | 2012-12-31 .. 2026-07-31 | OK |
| 5 | `brasil-capital` | `brasil-capital/cartas` (`lista_html`) | `ativa` | `integral` | 39 | 2 | 2 | 39 | 2017-03-31 .. 2026-09-30 | OK |
| 6 | `ip-capital` | `ip-capital/relatorios` (`lista_html`) | `ativa` | `integral` | 8 | 2 | 2 | 6 | 2022-06-30 .. 2026-02-28 | OK |
| 7 | `dynamo` | `dynamo/cartas` (`lista_html`) | `pausada`/`vetada` | `metadados` | 0 | 0 | 0 | 0 | — | Bloqueado em t2: robots.txt veta agentes de IA (ClaudeBot, GPTBot, anthropic-ai, etc.). Pausado sem coleta até decisão do dono ou autorizaçã |
| 8 | `encore` | `encore/cartas` (`json_indice`) | `ativa` | `integral` | 10 | 2 | 2 | 3 | 2021-06-30 .. 2022-12-31 | OK |
| 9 | `real-investor` | `real-investor/relatorio-acoes` (`url_fixa`) | `ativa` | `integral` | 1 | 1 | 1 | 1 | 2026-11-30 .. 2026-11-30 | OK |
| 10 | `trigono` | `trigono/resenhas` (`wp_posts`) | `ativa` | `integral` | 125 | 2 | 2 | 125 | 2019-08-31 .. 2026-10-05 | Revalidado após ajuste de `data_ordem` (`rotulo_pagina` antes de `pdf_texto`): Out/2026 -> `2026-10-31`. |
| 11 | `constellation` | `constellation/relatorios` (`url_fixa`) | `ativa` | `integral` | 1 | 1 | 0 | 1 | 2026-10-31 .. 2026-10-31 | Baixado; PDF-imagem classificado como `sem_texto` (sem OCR nesta missão). |
| 12 | `spx` | `spx/laminas-acoes` (`url_fixa`) | `ativa` | `integral` | 1 | 1 | 1 | 1 | 2026-11-30 .. 2026-11-30 | OK |
| 13 | `arx` | — (`sem_arquivo`) | sem coleta | — | 0 | 0 | 0 | 0 | — | A ARX não publica cartas de gestão no site; só lâminas mensais ('Material de Divulgação') do mês corrente em URL fixa, e a página de comunic |
| 14 | `navi` | `navi/relatorios` (`wp_media`) | `ativa` | `integral` | 170 | 2 | 2 | 170 | 2023-12-31 .. 2026-11-30 | OK |
| 15 | `perfin` | `perfin/relatorios` (`wp_media`) | `ativa` | `efemera` | 40 | 2 | 2 | 2 | 2022-12-31 .. 2022-12-31 | Retenção efêmera (7d). Nota: texto da lâmina menciona 2022 antes do mês no rodapé (ver t4.md). |
| 16 | `atmos` | `atmos/cartas` (`lista_html`) | `ativa` | `integral` | 33 | 2 | 2 | 33 | 2010-06-30 .. 2025-06-30 | OK |
| 17 | `oceana` | `oceana/cartas` (`lista_html`) | `ativa` | `integral` | 24 | 2 | 2 | 23 | 2013-06-30 .. 2026-06-30 | OK |
| 18 | `sharp` | `sharp/cartas` (`lista_html`) | `ativa` | `efemera` | 8 | 2 | 2 | 8 | 2019-01-31 .. 2026-01-31 | Retenção efêmera (7d) por restrição de reprodução nos termos. |
| 19 | `absoluto` | `absoluto/cartas` (`lista_html`) | `ativa` | `integral` | 7 | 2 | 2 | 7 | 2019-12-31 .. 2026-03-31 | OK |
| 20 | `opportunity` | `opportunity/cartas` (`lista_html`) | `pausada`/`vetada` | `metadados` | 0 | 0 | 0 | 0 | — | Bloqueado em t2: Notas Legais vedam expressamente qualquer tipo de utilização, cópia ou reprodução sem autorização. |
| 21 | `az-quest` | `az-quest/cartas` (`lista_html`) | `ativa` | `integral` | 170 | 2 | 2 | 165 | 2021-01-31 .. 2026-12-31 | OK |
| 22 | `tarpon` | — (`sem_arquivo`) | sem coleta | — | 0 | 0 | 0 | 0 | — | A Tarpon não publica cartas no site; há apenas o relatório de performance mensal corrente (1 página, sem comentário de gestão) em URL fixa s |
| 23 | `tempo` | — (`sem_arquivo`) | sem coleta | — | 0 | 0 | 0 | 0 | — | Site estático antigo (PHP) com cotas, regulamentos e lâmina; não há cartas nem relatórios de gestão publicados. Cadastro no site só oferece  |
| 24 | `kinea` | `kinea/gama` (`wp_media`) | `ativa` | `integral` | 94 | 2 | 2 | 94 | 2023-06-30 .. 2026-11-30 | OK |
| 25 | `velt` | `velt/materiais` (`graphql`) | `ativa` | `integral` | 0 | 0 | 0 | 0 | — | Cartas aos cotistas exigem cadastro (não coletadas); materiais públicos via GraphQL exigem INVESTIR_VELT_DATOCMS_TOKEN. |
| 26 | `moat` | `moat/cartas` (`rss`) | `ativa` | `integral` | 15 | 2 | 2 | 15 | 2022-03-31 .. 2025-12-31 | OK |
| 27 | `alaska` | `alaska/cartas` (`lista_html`) | `ativa` | `efemera` | 132 | 2 | 2 | 132 | 2014-12-31 .. 2026-11-30 | Retenção efêmera (7d) por restrição de reprodução nos termos. |
| 28 | `verde` | `verde/acoes` (`json_indice`) | `ativa` | `integral` | 101 | 2 | 2 | 101 | 2018-06-30 .. 2026-10-31 | OK |
| 29 | `genoa` | `genoa/cartas` (`lista_html`) | `ativa` | `integral` | 78 | 2 | 2 | 78 | 2020-07-31 .. 2026-10-31 | OK |
| 30 | `truxt` | — (`sem_arquivo`) | sem coleta | — | 0 | 0 | 0 | 0 | — | O site não publica cartas de gestão, só lâminas mensais de rentabilidade em PDF e políticas. Robots permite. |
| 31 | `charles-river` | `charles-river/cartas` (`lista_html`) | `ativa` | `integral` | 3 | 2 | 2 | 3 | 2018-12-31 .. 2025-12-31 | OK |
| 32 | `organon` | `organon/cartas` (`lista_html`) | `ativa` | `integral` | 11 | 2 | 2 | 11 | 2021-06-30 .. 2026-06-30 | OK |

## Amostra de documentos baixados (com hash e páginas)

| Gestora | Data real | Origem da data | Extração | Páginas | Caracteres | Retenção | SHA-256 (12) | Título |
|---|---|---|---|---:|---:|---|---|---|
| `absoluto` | 2026-03-31 | `pdf_texto` | `pypdf` | 15 | 50024 | `integral` | `52fa9f6d2cae` | Carta Anual 2025 |
| `absoluto` | 2025-04-30 | `pdf_texto` | `pypdf` | 8 | 23832 | `integral` | `cdf30d03d2f2` | Carta Anual 2024 |
| `alaska` | 2026-11-30 | `pdf_texto` | `pypdf` | 2 | 6856 | `efemera` | `25ec351b84ee` | Novembro |
| `alaska` | 2026-10-31 | `pdf_texto` | `pypdf` | 2 | 6870 | `efemera` | `82a65ab2b5dc` | Outubro |
| `atmos` | 2025-06-30 | `rotulo_pagina` | `pypdf` | 6 | 20588 | `integral` | `462a5ba2db36` | Carta 33 - 1H25 |
| `atmos` | 2024-12-31 | `rotulo_pagina` | `pypdf` | 10 | 37060 | `integral` | `968a7d2ea52f` | Carta 32 - 2H24 |
| `az-quest` | 2026-12-31 | `nome_arquivo` | `pypdf` | 5 | 9470 | `integral` | `f8a007a70f99` | Carta do Gestor de Crédito - Análise de Crédito da Hapvida |
| `az-quest` | 2026-10-31 | `rotulo_pagina` | `pypdf` | 15 | 17636 | `integral` | `369536ae391b` | Carta do Gestor de Crédito – Outubro 2026 |
| `brasil-capital` | 2026-09-30 | `pdf_texto` | `pypdf` | 4 | 17668 | `integral` | `07573c1ea06d` | Carta 3T26 3T26 |
| `brasil-capital` | 2026-06-30 | `pdf_texto` | `pypdf` | 4 | 17629 | `integral` | `aeebda971c2d` | Carta 2T26 2T26 |
| `charles-river` | 2025-12-31 | `pdf_texto` | `pypdf` | 25 | 50746 | `integral` | `38d8e91795d7` | Carta 03 Dezembro 2025 Gestão ativa da exposição líquida |
| `charles-river` | 2022-12-31 | `pdf_texto` | `pypdf` | 22 | 49837 | `integral` | `68143f5fa775` | Carta 02 Dezembro 2022 Gestão de risco na seleção de investimento |
| `constellation` | 2026-10-31 | `nome_arquivo` | `sem_texto` | 1 | 0 | `integral` | `eac91ed4ccf5` | Relatório mensal |
| `encore` | 2022-12-31 | `rotulo_pagina` | `html` | 1 | 20495 | `integral` | `4c0eaab44a24` | Carta nº10 – Prestação de contas: Segundo semestre de 2022 |
| `encore` | 2022-06-30 | `rotulo_pagina` | `html` | 1 | 44162 | `integral` | `74e3c290f3cd` | Carta nº9 – Prestação de contas: Primeiro semestre de 2022 |
| `genoa` | 2026-10-31 | `nome_arquivo` | `pypdf` | 9 | 28019 | `integral` | `d3e6790f194d` | PDF |
| `genoa` | 2026-09-30 | `nome_arquivo` | `pypdf` | 8 | 25462 | `integral` | `22cd3f6cef60` | PDF |
| `guepardo` | 2026-06-30 | `pdf_texto` | `pypdf` | 13 | 41480 | `integral` | `4d5080e28149` | baixar pdf |
| `guepardo` | 2026-03-31 | `pdf_texto` | `pypdf` | 10 | 31755 | `integral` | `4951dbfaa701` | baixar pdf |
| `hix` | 2026-07-31 | `pdf_texto` | `pypdf` | 23 | 69282 | `integral` | `0a4e368930fd` | HIX CAPITAL – CARTA AOS INVESTIDORES / Jun 2026 |
| `hix` | 2026-06-30 | `rotulo_pagina` | `pypdf` | 20 | 42651 | `integral` | `1358c2d3790e` | GEO CAPITAL – CARTA AOS INVESTIDORES / Jun 2026 |
| `ip-capital` | 2026-02-28 | `pdf_texto` | `pypdf` | 18 | 33344 | `integral` | `1f2f966afd79` | Baixar PDF |
| `ip-capital` | 2025-03-31 | `pdf_texto` | `pypdf` | 21 | 34515 | `integral` | `bd1d9866346f` | Baixar PDF |
| `kinea` | 2026-11-30 | `nome_arquivo` | `pypdf` | 3 | 16640 | `integral` | `54775a81567b` | Carta-do-Gestor-Gama-Itau-Private-Sub-II-2026-11 |
| `kinea` | 2026-11-30 | `nome_arquivo` | `pypdf` | 3 | 16623 | `integral` | `9d3722c63a7d` | Carta-do-Gestor-Gama-Itau-Sub-III-2026-11 |
| `moat` | 2025-12-31 | `rotulo_pagina` | `html` | 1 | 12111 | `integral` | `df5217c1f258` | 2º Semestre 2025 |
| `moat` | 2025-06-30 | `rotulo_pagina` | `html` | 1 | 5789 | `integral` | `ac10ea8c7271` | 1º Semestre 2025 |
| `navi` | 2026-11-30 | `nome_arquivo` | `pypdf` | 1 | 4313 | `integral` | `354f99180291` | RelatórioNaviLOCruise_Nov26 |
| `navi` | 2026-11-30 | `nome_arquivo` | `pypdf` | 1 | 4401 | `integral` | `21d261bfacfe` | RelatórioNaviFender_Nov26 |
| `oceana` | 2026-06-30 | `pdf_texto` | `pypdf` | 11 | 23253 | `integral` | `3b0a5780aeea` | CARTA DE GESTÃO / 1º SEMESTRE |
| `oceana` | 2025-12-31 | `pdf_texto` | `pypdf` | 8 | 20295 | `integral` | `091f14527394` | CARTA DE GESTÃO / 2025 |
| `organon` | 2026-06-30 | `nome_arquivo` | `pypdf` | 23 | 60164 | `integral` | `86d32db6ff35` | Setembro de 2025 Mater Dei |
| `organon` | 2025-12-31 | `nome_arquivo` | `pypdf` | 30 | 66377 | `integral` | `c77a276e26a9` | Setembro de 2025 Ourofino |
| `perfin` | 2022-12-31 | `pdf_texto` | `pypdf` | 1 | 6882 | `efemera` | `1516142d73ba` | 10.Relatório Mensal – Perfin Foresight FIC FIA |
| `perfin` | 2022-12-31 | `pdf_texto` | `pypdf` | 1 | 6848 | `efemera` | `e30a67f67393` | 9.Relatório Mensal – Perfin Foresight FIC FIA |
| `real-investor` | 2026-11-30 | `pdf_texto` | `pypdf` | 1 | 5031 | `integral` | `0b0353184816` | Relatório de Gestão |
| `sharp` | 2026-01-31 | `pdf_texto` | `pypdf` | 13 | 38012 | `efemera` | `d8dbf63da381` | Carta Sharp Capital / janeiro 2026 |
| `sharp` | 2025-01-31 | `pdf_texto` | `pypdf` | 13 | 40447 | `efemera` | `8c0880c80acd` | Carta Sharp Capital / janeiro 2025 |
| `spx` | 2026-11-30 | `pdf_texto` | `pypdf` | 1 | 5395 | `integral` | `dc5e177ee0c0` | Lâmina: SPX FALCON FIC FIA |
| `squadra` | 2026-08-23 | `pdf_texto` | `pypdf` | 18 | 59359 | `integral` | `e8a87d70f473` | 2026 – 1º semestre |
| `squadra` | 2026-04-01 | `pdf_texto` | `pypdf` | 30 | 71331 | `integral` | `83a03a7eb374` | Carta enviada pela Squadra à Hapvida Participações e Investimento |
| `trigono` | 2026-10-05 | `api` | `html` | 1 | 49645 | `integral` | `4e8863cdb107` | A Pedra Filosofal dos Investimentos |
| `trigono` | 2026-10-31* | `rotulo_pagina*` | `html` | 1 | 24011 | `integral` | `33cc25a81da4` | Desempenho dos Fundos – Outubro de 2026 |
| `verde` | 2026-10-31 | `nome_arquivo` | `pypdf` | 3 | 9854 | `integral` | `6615a0bb5dac` | Verde AM Ações · Relatório de Gestão 2026-10 |
| `verde` | 2026-09-30 | `nome_arquivo` | `pypdf` | 3 | 10063 | `integral` | `27e56a06ab2e` | Verde AM Ações · Relatório de Gestão 2026-09 |

<sub>*Trígono revalidado imediatamente após ajustar `data_ordem` de `trigono/resenhas` para priorizar `nome_arquivo` e `rotulo_pagina` antes de `pdf_texto`, evitando que menções históricas no corpo do post sobrescrevessem Outubro/2026.</sub>

## Fila de leitura em rodízio (`pendentes_de_leitura`, amostra de 16 itens)

Na amostra de 16 itens retornados por `pendentes_de_leitura(c, limite=16, por_gestora=2)`, entraram **16 gestoras distintas** (1 documento por gestora na 1ª volta, nenhuma acima de 25%, excluindo `constellation` `sem_texto`, duplicatas e fontes sem permissão de LLM).

## Auditoria de hosts consultados

Total de 28 hosts oficiais (incluindo CDNs de mídia das próprias gestoras como `asset.realinvestor.com.br` e domínios `www.`): nenhuma requisição a `dynamo.com.br`, `opportunity.com.br`, `quemtembocainveste.com.br`, `endurion.com.br`, `ledge.com.br` ou `plutocrata.com.br`.

```text
http://charlesriver.com.br
https://asset.realinvestor.com.br
https://azquest.com.br
https://bogaricapital.com.br
https://brasilcapital.com
https://charlesriver.com.br
https://constellation.com.br
https://encore.am
https://hixcapital.com.br
https://ip-capitalpartners.com
https://organoncapital.com.br
https://sharpcapital.com.br
https://trigonocapital.com
https://www.absolutopartners.com
https://www.alaska-asset.com.br
https://www.atmoscapital.com.br
https://www.genoacapital.com.br
https://www.guepardoinvest.com.br
https://www.kinea.com.br
https://www.moat.com.br
https://www.navi.com.br
https://www.oceanainvestimentos.com.br
https://www.perfin.com.br
https://www.realinvestor.com.br
https://www.spxcapital.com.br
https://www.squadrainvest.com.br
https://www.velt.com
https://www.verdeasset.com.br
```
