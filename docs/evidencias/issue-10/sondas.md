# Sondas HTTP — issue 10

Data da coleta: 2026-12-04, a partir deste ambiente. O catálogo que interpreta estes números está em `docs/fontes-publicas.md`. Nenhuma chave foi criada. Contatos em formato de e-mail foram omitidos.

Houve duas passagens na SEC. A primeira, com User-Agent de biblioteca (`python-httpx/0.29.0`) ou sem contato, recebeu HTTP 403. A segunda, com User-Agent no formato exigido pela SEC (nome do projeto e um contato real, que não entra no repositório), recebeu HTTP 200. O mesmo padrão vale para `www.sec.gov`. A variável prevista no branch `claude/teses-guiadas` é `INVESTIR_SEC_UA`.

## Primeira passagem (76 chamadas)

| # | Nome | Método | HTTP | Bytes | URL |
|---:|---|---|---:|---:|---|
| 0 | `sec_submissions_aapl` | GET | 403 | 4819 | `https://data.sec.gov/submissions/CIK0000320193.json` |
| 1 | `sec_companyconcept_ni` | GET | 403 | 4819 | `https://data.sec.gov/api/xbrl/companyconcept/CIK0000320193/us-gaap/NetIncomeLoss.json` |
| 2 | `sec_companyfacts_aapl` | GET | 403 | 4819 | `https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json` |
| 3 | `sec_frames` | GET | 403 | 4819 | `https://data.sec.gov/api/xbrl/frames/us-gaap/NetIncomeLoss/USD/CY2024.json` |
| 4 | `sec_efts_8k` | GET | 403 | 4819 | `https://efts.sec.gov/LATEST/search-index?q=%22results%20of%20operations%22&forms=8-K&dateRange=custom&start...` |
| 5 | `sec_ua_default_biblioteca` | GET | 403 | 4819 | `https://data.sec.gov/submissions/CIK0000320193.json` |
| 6 | `sec_form4_follow` | GET |  |  | `submissions-followup` |
| 7 | `sec_insider_page` | GET | 403 | 1925 | `https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets` |
| 8 | `cvm_pkg_cia_aberta-doc-dfp` | GET | 200 | 9719 | `https://dados.cvm.gov.br/api/3/action/package_show?id=cia_aberta-doc-dfp` |
| 9 | `cvm_pkg_cia_aberta-doc-itr` | GET | 200 | 9559 | `https://dados.cvm.gov.br/api/3/action/package_show?id=cia_aberta-doc-itr` |
| 10 | `cvm_pkg_cia_aberta-doc-fre` | GET | 200 | 19049 | `https://dados.cvm.gov.br/api/3/action/package_show?id=cia_aberta-doc-fre` |
| 11 | `cvm_pkg_cia_aberta-doc-ipe` | GET | 200 | 10134 | `https://dados.cvm.gov.br/api/3/action/package_show?id=cia_aberta-doc-ipe` |
| 12 | `cvm_pkg_cia_aberta-doc-vlmo` | GET | 200 | 7932 | `https://dados.cvm.gov.br/api/3/action/package_show?id=cia_aberta-doc-vlmo` |
| 13 | `cvm_pkg_cia_aberta-cad` | GET | 200 | 3525 | `https://dados.cvm.gov.br/api/3/action/package_show?id=cia_aberta-cad` |
| 14 | `cvm_pkg_fi-doc-cda` | GET | 200 | 15976 | `https://dados.cvm.gov.br/api/3/action/package_show?id=fi-doc-cda` |
| 15 | `cvm_search_vlmo` | GET | 200 | 31062 | `https://dados.cvm.gov.br/api/3/action/package_search?q=valores+mobiliarios+negociados&rows=5` |
| 16 | `cvm_dir_DFP` | GET | 200 | 3611 | `https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/DFP/DADOS/` |
| 17 | `cvm_dir_ITR` | GET | 200 | 3495 | `https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/ITR/DADOS/` |
| 18 | `cvm_dir_FRE` | GET | 200 | 3611 | `https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/FRE/DADOS/` |
| 19 | `cvm_dir_IPE` | GET | 200 | 4423 | `https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/IPE/DADOS/` |
| 20 | `cvm_dir_VLMO` | GET | 200 | 2694 | `https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/VLMO/DADOS/` |
| 21 | `cvm_dir_DADOS` | GET | 200 | 1742 | `https://dados.cvm.gov.br/dados/CIA_ABERTA/CAD/DADOS/` |
| 22 | `cvm_cadastro_amostra` | GET | 200 | 1496680 | `https://dados.cvm.gov.br/dados/CIA_ABERTA/CAD/DADOS/cad_cia_aberta.csv` |
| 23 | `bcb_sgs_selic` | GET | 200 | 115 | `https://api.bcb.gov.br/dados/serie/bcdata.sgs.432/dados/ultimos/3?formato=json` |
| 24 | `bcb_sgs_ipca12` | GET | 200 | 75 | `https://api.bcb.gov.br/dados/serie/bcdata.sgs.13522/dados/ultimos/2?formato=json` |
| 25 | `bcb_focus_ipca` | GET | 200 | 572 | `https://olinda.bcb.gov.br/olinda/servico/Expectativas/versao/v1/odata/ExpectativasMercadoAnuais?$top=2&$ord...` |
| 26 | `bcb_focus_service` | GET | 200 | 1147 | `https://olinda.bcb.gov.br/olinda/servico/Expectativas/versao/v1/odata/` |
| 27 | `ibge_meta_ipca` | GET | 200 | 1047 | `https://servicodados.ibge.gov.br/api/v3/agregados/1737/metadados` |
| 28 | `ibge_ipca` | GET | 200 | 217 | `https://servicodados.ibge.gov.br/api/v3/agregados/1737/periodos/202410/variaveis/63?localidades=N1[all]` |
| 29 | `ibge_sidra_help` | GET | 200 | 418 | `https://apisidra.ibge.gov.br/values/t/1737/n1/all/v/63/p/last?formato=json` |
| 30 | `comex_updated` | GET | 200 | 133 | `https://api-comexstat.mdic.gov.br/general/dates/updated` |
| 31 | `comex_general` | POST | 200 | 2091 | `https://api-comexstat.mdic.gov.br/general?language=pt` |
| 32 | `anp_precos_pagina` | GET | 200 | 356356 | `https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/serie-historica-de-precos-de-combustiveis` |
| 33 | `anp_dados_abertos` | GET | 200 | 312994 | `https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos` |
| 34 | `anp_producao_pagina` | GET | 200 | 58927 | `https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/producao-de-petroleo-e-gas-natural-nacional` |
| 35 | `aneel_search` | GET | 200 | 75236 | `https://dadosabertos.aneel.gov.br/api/3/action/package_search?q=tarifas%20de%20aplica%C3%A7%C3%A3o&rows=3` |
| 36 | `aneel_siga` | GET | 200 | 16689 | `https://dadosabertos.aneel.gov.br/api/3/action/package_search?q=SIGA%20gera%C3%A7%C3%A3o&rows=2` |
| 37 | `ctg_version` | GET | 200 | 71 | `https://clinicaltrials.gov/api/v2/version` |
| 38 | `ctg_studies` | GET | 200 | 391 | `https://clinicaltrials.gov/api/v2/studies?query.term=semaglutide&pageSize=1&fields=NCTId,BriefTitle,LastUpd...` |
| 39 | `openfda_event` | GET | 200 | 1819 | `https://api.fda.gov/drug/event.json?limit=1` |
| 40 | `usaspending_award` | POST | 200 | 854 | `https://api.usaspending.gov/api/v2/search/spending_by_award/` |
| 41 | `usaspending_agencies` | GET | 200 | 52983 | `https://api.usaspending.gov/api/v2/references/toptier_agencies/` |
| 42 | `fred_sem_chave` | GET | 400 | 162 | `https://api.stlouisfed.org/fred/series?series_id=GDP&file_type=json` |
| 43 | `fred_vintage_sem_chave` | GET | 400 | 162 | `https://api.stlouisfed.org/fred/series/vintagedates?series_id=GDP&file_type=json` |
| 44 | `fred_csv_grafico` | GET | 200 | 6419 | `https://fred.stlouisfed.org/graph/fredgraph.csv?id=GDP` |
| 45 | `alfred_csv_vintage` | GET | 200 | 5861 | `https://alfred.stlouisfed.org/graph/alfredgraph.csv?id=GDP&vintage_date=2020-01-31` |
| 46 | `b3_empresas_listadas` | GET | 200 | 672 | `https://sistemaswebb3-listados.b3.com.br/listedCompaniesProxy/CompanyCall/GetInitialCompanies/eyJsYW5ndWFnZ...` |
| 47 | `b3_proventos_petr4` | GET | 200 | 83 | `https://sistemaswebb3-listados.b3.com.br/listedCompaniesProxy/CompanyCall/GetListedCashDividends/eyJsYW5ndW...` |
| 48 | `b3_COTAHIST_D03122026.ZIP` | HEAD | 200 | 0 | `https://bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_D03122026.ZIP` |
| 49 | `b3_COTAHIST_D02122026.ZIP` | HEAD | 200 | 0 | `https://bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_D02122026.ZIP` |
| 50 | `b3_COTAHIST_D01122026.ZIP` | HEAD | 200 | 0 | `https://bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_D01122026.ZIP` |
| 51 | `b3_COTAHIST_D28112026.ZIP` | HEAD | 404 | 0 | `https://bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_D28112026.ZIP` |
| 52 | `b3_COTAHIST_A2025.ZIP` | HEAD | 200 | 0 | `https://bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_A2025.ZIP` |
| 53 | `b3_calendario_feriados_pagina` | GET | 200 | 395669 | `https://www.b3.com.br/pt_br/solucoes/plataformas/puma-trading-system/para-participantes-e-traders/calendari...` |
| 54 | `nasdaq_earnings` | GET | 200 | 10359 | `https://api.nasdaq.com/api/calendar/earnings?date=2026-12-03` |
| 55 | `nasdaq_robots` | GET | 200 | 2132 | `https://www.nasdaq.com/robots.txt` |
| 56 | `robots_www.investidorpetrobras.com.br` | GET | 200 | 497 | `https://www.investidorpetrobras.com.br/robots.txt` |
| 57 | `robots_vale.com` | GET | 200 | 448 | `https://vale.com/robots.txt` |
| 58 | `robots_ri.magazineluiza.com.br` | GET | 404 | 103 | `https://ri.magazineluiza.com.br/robots.txt` |
| 59 | `robots_www.fundamentus.com.br` | GET | 404 | 1249 | `https://www.fundamentus.com.br/robots.txt` |
| 60 | `termo_sec_fair` | GET | 403 | 1925 | `https://www.sec.gov/os/accessing-edgar-data` |
| 61 | `termo_sec_faq` | GET | 403 | 1925 | `https://www.sec.gov/os/webmaster-faq` |
| 62 | `termo_fred` | GET | 200 | 49433 | `https://fred.stlouisfed.org/docs/api/terms_of_use.html` |
| 63 | `termo_fred_api` | GET | 200 | 37190 | `https://fred.stlouisfed.org/docs/api/fred/` |
| 64 | `termo_alfred` | GET | 404 | 0 | `https://alfred.stlouisfed.org/docs/api/alfred/` |
| 65 | `termo_openfda` | GET | 200 | 130895 | `https://open.fda.gov/terms/` |
| 66 | `termo_openfda_auth` | GET | 200 | 118721 | `https://open.fda.gov/apis/authentication/` |
| 67 | `termo_ctg` | GET | 200 | 94251 | `https://clinicaltrials.gov/about-site/terms-conditions` |
| 68 | `termo_ctg_about` | GET | 200 | 94251 | `https://clinicaltrials.gov/data-api/about-api` |
| 69 | `termo_usa` | GET | 200 | 2918 | `https://www.usaspending.gov/about` |
| 70 | `termo_bcb` | GET | 200 | 2871 | `https://www.bcb.gov.br/acessoinformacao/dadosabertos` |
| 71 | `termo_ibge` | GET | 403 | 5673 | `https://www.ibge.gov.br/acesso-informacao/institucional/o-ibge.html` |
| 72 | `termo_comex` | GET | 200 | 221757 | `https://www.gov.br/mdic/pt-br/assuntos/comercio-exterior/estatisticas/base-de-dados-bruta` |
| 73 | `termo_cvm_plano` | GET | 200 | 338084 | `https://www.gov.br/cvm/pt-br/acesso-a-informacao-cvm/dados-abertos` |
| 74 | `termo_nasdaq` | GET | 404 | 142159 | `https://www.nasdaq.com/terms-of-use` |
| 75 | `termo_b3_marketdata` | GET | 200 | 45055 | `https://www.b3.com.br/pt_br/market-data-e-indices/servicos-de-dados/market-data/` |

Notas da primeira passagem, só o que a resposta trouxe:

- CVM `package_show` dos conjuntos DFP, ITR, FRE, IPE, VLMO, cadastro e CDA: HTTP 200, `license_id` `odc-odbl`, `isopen` true.
- Cadastro `cad_cia_aberta.csv`: HTTP 200, 1.496.680 bytes, 2.683 linhas, `Last-Modified: Fri, 04 Dec 2026 04:12:34 GMT`. Cabeçalho começa em `CNPJ_CIA;DENOM_SOCIAL;...;CD_CVM`. O arquivo traz endereço e e-mail de responsável; o produto não deve republicar esse cadastro de pessoas.
- SGS 432, últimos 3: `[{"data":"07/12/2026","valor":"13.75"}, {"data":"08/12/2026","valor":"13.75"}, {"data":"09/12/2026","valor":"13.75"}]`.
- SGS 13522, últimos 2: `01/09/2026` = 4,58 e `01/10/2026` = 4,63.
- Focus IPCA anual, `$top=2` sem filtrar `baseCalculo`: `Data` 2026-11-27, referência 2026, mediana 5,1715, 147 respondentes, `baseCalculo` 0. A segunda linha do mesmo recorte era a referência 2027, mediana 5,1885 (consulta posterior, mesmo dia).
- SIDRA v3 tabela 1737: periodicidade mensal, início 197912, fim 202610. Pedido do período 202410, variável 63: Brasil 0,56. API legada `p/last`: valor 0,14 (mês mais recente da base, outubro de 2026).
- Comex `GET /general/dates/updated`: `updated` 2026-11-06, ano 2026, mês 10. `POST /general` NCM 27090010, exportação, janeiro de 2024: China `metricFOB` 2545966912 e `metricKG` 4876517040.
- ANP preços: página 200, 230 links de arquivo. Página de produção nacional: 200 e zero links csv/zip no HTML.
- ANEEL `package_search`: tarifas e SIGA com `license_id` `odc-odbl`.
- ClinicalTrials.gov `GET /api/v2/version`: `apiVersion` 2.0.5, `dataTimestamp` 2026-12-03T10:00:05. Estudos `semaglutide`, `pageSize` 1: `NCT07772960`, `RECRUITING`, primeira postagem 2026-08-19, última atualização 2026-11-04.
- openFDA `GET /drug/event.json?limit=1` sem chave: HTTP 200, `last_updated` 2026-10-28, total 21.054.159. Sem header numérico de cota.
- USAspending `POST /api/v2/search/spending_by_award/` `limit` 1, palavra semiconductor, 2024-10-01 a 2024-12-31: `SPE7MX21C0002`, BAE Systems Information and Electronic Systems Integration Inc., 328573678.35, Department of Defense, `Start Date` 2021-05-06.
- FRED `fred/series` e `fred/series/vintagedates` sem `api_key`: HTTP 400, mensagem `Variable api_key is not set`.
- CSV vigente do PIB: HTTP 200, 6.419 bytes, `Last-Modified: Wed, 25 Nov 2026 13:57:17 GMT`, coluna `GDP`. Vintage `vintage_date=2020-01-31`: HTTP 200, 5.861 bytes, `Last-Modified: Thu, 30 Jan 2020 14:05:41 GMT`, coluna `GDP_20200131`. Comparação posterior: 84 trimestres diferentes; 2019-10-01 vale 21734.266 na vintage e 21933.217 na série vigente.
- B3 empresas listadas, página 1 tamanho 2: HTTP 200, `totalRecords` 3577. Proventos em dinheiro com `tradingName` PETR4: `totalRecords` 0. COTAHIST HEAD: D03122026, D02122026 e D01122026 HTTP 200; D28112026 (sábado) HTTP 404; A2025 HTTP 200. `Last-Modified` do D03122026: Thu, 03 Dec 2026 23:26:16 GMT.
- Nasdaq `api/calendar/earnings?date=2026-12-03`: HTTP 200, `asOf` Thu, Dec 3, 2026, colunas incluem `epsForecast` e `# of Ests`. `robots.txt` HTTP 200. `https://www.nasdaq.com/terms-of-use` HTTP 404.
- robots: Petrobras investidores HTTP 200; Vale HTTP 200; RI Magazine Luiza HTTP 404; Fundamentus HTTP 404.
- Páginas institucionais: termos FRED HTTP 200; documentação da API FRED HTTP 200; documentação ALFRED no host alfred HTTP 404; termos e autenticação openFDA HTTP 200; termos e about-api do ClinicalTrials.gov HTTP 200 com HTML que não entregou o texto da licença; USAspending about HTTP 200; dados abertos BCB HTTP 200 em casca JavaScript; IBGE institucional HTTP 403; base bruta MDIC HTTP 200; plano de dados abertos da CVM HTTP 200; market data B3 HTTP 200.


## Segunda passagem (User-Agent declarado e arquivos abertos)

Estas chamadas saíram depois do 403. O User-Agent levava o nome do projeto e um contato em formato de e-mail. O endereço não é reproduzido aqui.

| Pedido | HTTP | Bytes | O que a resposta confirmou |
|---|---:|---:|---|
| `GET https://data.sec.gov/submissions/CIK0000320193.json` | 200 | 163.708 | `date: Fri, 04 Dec 2026 10:12:46 GMT`. Entidade Apple Inc., ticker AAPL, SIC 3571. `filings.recent` traz `filingDate`, `reportDate`, `acceptanceDateTime`, `items`, `accessionNumber`, `primaryDocument`. |
| Form 4 recente da Apple no submissions | 200 (dentro do JSON) | — | `filingDate` 2026-12-03, `reportDate` 2026-12-01, `acceptanceDateTime` 2026-12-03T23:35:15.000Z, accession `0001140361-26-046868`. |
| 8-K recente da Apple no submissions | 200 (dentro do JSON) | — | `filingDate` 2026-11-09, `reportDate` 2026-11-05, `acceptanceDateTime` 2026-11-09T21:30:40.000Z, `items` `8.01,9.01`. Não é resultado (item 2.02). |
| `GET .../companyconcept/.../NetIncomeLoss.json` | 200 | 51.221 | 341 fatos em USD. Em 49 de 56 fins de exercício anual o mesmo período aparece em mais de um accession. Fim 2025-09-27: valor 112.010.000.000 em 2025-10-31 (`0000320193-25-000079`) e de novo em 2026-11-03 (`0000320193-26-000026`). |
| `GET .../companyfacts/CIK0000320193.json` | 200 | 3.859.564 | 512 tags `us-gaap`. Cada fato tem `filed` (dia), `accn`, `form`. |
| `GET .../frames/.../EntityCommonStockSharesOutstanding/shares/CY2024Q3I.json` | 404 | 371 | `NoSuchKey`. |
| `GET .../frames/us-gaap/Assets/USD/CY2024Q3I.json` | 200 | 767.050 | 5.752 linhas. Chaves do item: `accn`, `cik`, `entityName`, `loc`, `end`, `val`. Não há `filed`. |
| `GET .../000114036126046868/000114036126046868-index.json` | 404 | 849 | O índice com o accession e o hífen não existe. |
| `GET .../000114036126046868/index.json` | 200 | 555 | Diretório do arquivamento. O XML está em `form4.xml`. |
| `GET .../320193/000114036126046868/form4.xml` | 200 | 3.294 | `text/xml`. Emissor Apple, ticker AAPL. Proprietário no cargo de oficial, não diretor. `periodOfReport` e `transactionDate` 2026-12-01, código `S`, 2.398 ações ordinárias. Os valores vêm aninhados em `<value>`. O elemento de preço existe; o valor numérico não foi isolado nesta leitura. |
| EFTS `"results of operations"`, 8-K, 2026-11-03 a 2026-11-07 | 200 | 63.472 | `hits.total.value` 2.155. O hit traz `file_date`, `items`, `adsh`, `file_type`. |
| EFTS `"earnings"`, 8-K, 2026-11-01 a 2026-11-07 | 200 | 66.704 | total 2.002. Amostra escolhida: Aflac, `file_type` `EX-99.1`, `file_date` 2026-11-04, itens `2.02`, `7.01`, `9.01`, adsh `0001628280-26-070181`. |
| EFTS `"conference call transcript"`, 8-K, 2026-01-01 a 2026-11-30 | 200 | 32.146 | total 52. A amostra é o próprio 8-K, não um exhibit de transcrição. |
| `GET` do EX-99.1 da Aflac | 200 | 446.438 | Texto do release: a companhia “today reported its third quarter results”; lucro líquido de US$ 303 milhões. Não é a transcrição da pergunta e resposta. |
| Página de datasets de insiders | 200 | 131.287 | Há links para zips `YYYYqN_form345.zip`, inclusive `2026q1`. |
| Listagem de diretório `.../insider-transactions-data-sets/` | 404 | 14 | O zip precisa do nome do trimestre. Não há índice de diretório. |
| `GET .../2026q1_form345.zip` | 200 | 13.874.904 | `Last-Modified: Tue, 07 Apr 2026 11:43:35 GMT`. Arquivos: `SUBMISSION.tsv`, `REPORTINGOWNER.tsv`, `NONDERIV_TRANS.tsv`, `NONDERIV_HOLDING.tsv`, `DERIV_TRANS.tsv`, `DERIV_HOLDING.tsv`, `FOOTNOTES.tsv`, `OWNER_SIGNATURE.tsv`, mais metadado e readme. Cabeçalho de `DERIV_TRANS.tsv` inclui `ACCESSION_NUMBER`, `TRANS_DATE`, `TRANS_CODE`, `TRANS_SHARES`, `TRANS_PRICEPERSHARE`, `TRANS_ACQUIRED_DISP_CD`. As colunas de `SUBMISSION.tsv` não foram impressas. |
| `GET` DFP 2026 zip | 200 | 243.348 | `Last-Modified: Sun, 29 Nov 2026 10:16:21 GMT`. Índice com 9 linhas, `DT_RECEB` e `VERSAO`. Amostra: Jalles Machado, `DT_REFER` 2026-03-31, versão 1, `DT_RECEB` 2026-06-16. DRE e balanço em milhares de reais. |
| `GET` DFP 2025 zip | 200 | 12.906.854 | Índice: 764 linhas, 77 pares `(CD_CVM, DT_REFER)` com mais de uma versão, máximo 3. Energisa versão 3, referência 2025-12-31, recebimento 2026-03-13. FASA: versão 1 em 2026-06-16 e versão 2 em 2026-06-24. Na DRE consolidada, a conta 3.11 só aparece na versão 2, valor -23420, ordem `ÚLTIMO`, fim 2025-12-31. |
| `GET` ITR diretório | 200 | — | Arquivos `itr_cia_aberta_2011.zip` a `2026.zip`. O de 2022, na listagem, estava em 29 nov 2026 com cerca de 31 MB. O miolo do zip de ITR não foi aberto. |
| `GET` FRE 2026 zip | 200 | cerca de 8,3 MB | 36 CSVs. Índice: 2.570 linhas, mesmas colunas do DFP, com `DT_RECEB`. Amostra: `DT_REFER` 2026-12-31, versão 1, `DT_RECEB` 2026-05-29. |
| `GET` IPE 2026 zip | 200 | 1.959.685 | 42.154 linhas. 2.077 grupos de assunto com mais de uma `Versao`. Categorias: valores mobiliários art. 11 (8.112), fato relevante (2.317), calendário de eventos corporativos (593). Tipos: press-release 1.601, apresentações a analistas 1.462. Apresentação 38.667, reapresentação espontânea 3.450, reapresentação por exigência 37. Filtro “transcrição” e “call”: 2 assuntos. Um deles é a MRV, “Transcrição Call de Resultados - 2T26”, entrega 2026-08-17. Um filtro mais largo com a palavra “transcrição” pega dezenas de ofícios e estatutos; não são teleconferências. |
| Download do calendário IPE do Banco do Brasil (protocolo 1463038) | 200 | 36.725 | `Content-Type: text/html`, mas o corpo começa com `%PDF-1.4` e o nome é `001023000101012.pdf`. |
| `GET` VLMO 2026 zip | 200 | 651.290 | `Last-Modified` do arquivo: Sun, 29 Nov 2026 11:55:03 GMT. Analítico: 48.842 linhas. Cargo preenchido em 48.605. Compra à vista 4.794, venda à vista 7.550. Amostra de compra: Banco do Brasil, cargo Conselho Fiscal ou Vinculado, `Data_Movimentacao` 2026-04-29, quantidade 100, `Preco_Unitario` 0. Não há coluna de nome da pessoa. O índice tem `Data_Entrega` (amostra Banco do Brasil, posição consolidada, entrega 2026-02-09). |
| Dicionário VLMO `meta_vlmo_cia_aberta.zip` | lido | 1.188 | `Data_Entrega` descrita como data de entrega/recebimento. |
| `GET` COTAHIST_D03122026.ZIP (corpo, não só HEAD) | 200 | 501.150 | Texto interno `COTAHIST_D03122026.TXT`, 3.285.841 bytes, latin-1, 13.303 linhas. Header `00COTAHIST.2026BOVESPA 20261203`. Linha da PETR4 no pregão de 03/12/2026. |
| Proventos B3 com `tradingName` PETR e com `issuingCompany` PETR | 200 | — | `totalRecords` 0 nos dois. |
| `GetListedSupplementCompany/PETR` | 200 | 0 | Corpo vazio. |
| `eventsCalendarProxy/.../GetEvents` | 404 | 2.784 | Não há esse calendário no caminho testado. |
| Focus com histórico de vários dias, IPCA anual | 200 | — | Há linha em 23, 24, 25, 26 e 27 nov 2026 (dias de semana). Sem filtrar `baseCalculo`, cada dia devolve duas linhas (147 e 51 respondentes em 27 nov). |
| IBGE `periodos/-1` variáveis 63 e 2265 | 200 | 450 | Período 202610: variação mensal 0,14 e 12 meses 4,63. Igual ao SGS 13522 de 01/10/2026. |
| ANEEL datastore, `limit` 1 | 200 | 1.601 | `total` 335.669. Linha 1: `DatGeracaoConjuntoDados` 2026-12-04, agente CPFL JAGUARI, vigência 2010-02-03 a 2011-02-02, `VlrTUSD` 1,85, `VlrTE` 0,00. |
| openFDA semaglutide, sem chave | 200 | 29.623 | `date: Fri, 04 Dec 2026 10:16:25 GMT`, `last_updated` 2026-10-28, total 78.023. Sem header de cota numérica. |
| ClinicalTrials.gov `GET /api/v2/studies/NCT07772960/history` | 404 | — | Não há esse histórico na API v2 testada. |

## O que não foi possível, e por quê

- API FRED/ALFRED com vintage: a chave gratuita é obrigatória e não foi registrada. A prova da vintage é o CSV do gráfico, que não é o contrato de automação.
- Texto da seção 7.10 da política comercial de market data da B3: o PDF existe e está citado no catálogo; o texto da seção não foi extraído.
- Arquivo de produção de petróleo e gás da ANP: a página respondeu 200 e o HTML não tinha href de csv ou zip.
- Miolo do zip de ITR: a listagem e a licença ODbL foram lidas; as linhas do demonstrativo trimestral não.
- Colunas de `SUBMISSION.tsv` do dataset 3/4/5 e o preço unitário do Form 4 da Apple: o arquivo e o XML foram baixados; esses dois campos não foram impressos.
- Parágrafo de licença do IBGE: a página institucional devolveu 403.
- Licença específica do SGS e do Olinda de expectativas: a página do Banco Central não entregou texto útil (JavaScript). O fato verificado é que os dois endpoints respondem sem chave.
- Termos do ClinicalTrials.gov: a página respondeu 200 e o HTML não trouxe o texto. A API pública foi exercida.
- Especificação OAS do ClinicalTrials.gov: não foi baixada.
- Fundamentus, Yahoo Chart e brapi: não houve leitura de termo nesta rodada. Não entram como fonte liberada.
