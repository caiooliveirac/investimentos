# Fontes públicas para o terminal de research

Verificação feita em 2026-12-04 (sexta-feira), com requisições HTTP reais a partir deste ambiente. O detalhe de cada chamada está em [docs/evidencias/issue-10/sondas.md](evidencias/issue-10/sondas.md). Nenhuma chave, token ou senha foi criada ou gravada.

Regra prática para a arquitetura: só entra no caminho padrão o que é gratuito e cujo termo autoriza uso pessoal automatizado. Serviço pago, consenso licenciado e feed de market data com contrato ficam marcados **exige aprovação**. Citação da fonte é obrigatória quando a licença pede atribuição.

## Tabela

| Fonte | Gratuita? | Uso pessoal automatizado | Point-in-time | Cobertura | Prioridade |
|---|---|---|---|---|---|
| SEC submissions | sim, sem chave | sim, com User-Agent e até 10 req/s | sim (`acceptanceDateTime`, `filingDate`) | EUA | alta |
| SEC companyfacts / companyconcept | sim, sem chave | sim, mesma regra | sim (`filed` por fato; várias versões) | EUA | alta |
| SEC frames | sim, sem chave | sim, mesma regra | não (é o fato mais recente do período; o JSON testado não traz `filed`) | EUA | baixa para backtest; útil só como corte atual |
| SEC Form 4 e dataset 3/4/5 | sim, sem chave | sim, mesma regra | sim (data do negócio ≠ data do arquivamento) | EUA | alta |
| SEC busca textual (EFTS) e itens de 8-K | sim, sem chave | sim, mesma regra de acesso | sim (`file_date`; itens no hit) | EUA | alta |
| SEC Exhibit 99 | sim, sem chave | sim, mesma regra | sim (data do 8-K) | EUA | alta para release; transcrição integral é rara |
| CVM DFP e ITR | sim, sem chave | sim, licença ODbL | parcial (`DT_RECEB` da versão vigente; o número anterior some do CSV) | BR | alta |
| CVM FRE | sim, sem chave | sim, ODbL | parcial (`DT_RECEB`, `VERSAO`) | BR | alta |
| CVM IPE (fato relevante, calendário, release) | sim, sem chave | sim, ODbL | sim (`Data_Entrega` por versão; o documento em si costuma ser PDF) | BR | alta |
| CVM VLMO (sucessor do formulário 358) | sim, sem chave | sim, ODbL | parcial (data do negócio no analítico; entrega no índice) | BR | alta para insiders, com lacuna de nome |
| B3 COTAHIST | download público, sem chave | uso próprio do arquivo publicado; redistribuição é outro regime | a data do pregão está no registro; o arquivo do dia 03/12 saiu na mesma noite | BR, cotações | média |
| B3 JSON de empresas listadas | responde sem chave | backend do site, sem licença aberta publicada | não avaliado | BR | baixa |
| B3 calendário de eventos / UP2DATA | calendário público de resultados não apareceu; UP2DATA é produto | UP2DATA **exige aprovação** | o feed pago tem data de publicação | BR | não usar o pago |
| Comex Stat | sim, sem chave | sim (a própria API é o canal) | não (base vigente; há data de atualização da base) | BR, comércio agregado | média |
| ANP preços de combustíveis | sim, sem chave | sim (arquivos abertos) | data da coleta, sem vintage de revisão | BR, posto a posto | média |
| ANP produção de petróleo e gás | página pública respondeu | intenção de dado aberto | não verificado no arquivo | BR | média, arquivo ainda não lido |
| ANEEL dados abertos | sim, sem chave | sim, ODbL | `DatGeracaoConjuntoDados` no conjunto de tarifas | BR, energia elétrica | média |
| ClinicalTrials.gov API v2 | sim, sem chave | sim | datas de postagem do registro vigente; não há API de histórico | EUA (e estudos internacionais cadastrados) | média |
| openFDA | sim; chave gratuita só amplia a cota | sim, CC0 no dado, com teto | não (base vigente; `receivedate` é recebimento do relato) | EUA | média |
| USAspending | sim, sem chave | sim (DATA Act, API pública) | não na API de busca (estado vigente; data do prêmio ≠ divulgação) | EUA | média |
| FRED / ALFRED API | sim, com chave gratuita | sim, com os termos da API | sim (`vintage_dates`, `realtime_start` / `realtime_end`) | EUA e séries internacionais republicadas | alta para macro EUA |
| CSV de gráfico FRED/ALFRED | download do site, sem chave | o caminho suportado é a API | o CSV com `vintage_date` devolveu a vintage | EUA | apoio de prova; preferir a API |
| BCB SGS | sim, sem chave | sim (já usado na fase 1) | não (data do dado; a Selic meta pode vir com data futura) | BR | alta para o retrato de hoje; arquivar para o futuro |
| BCB Focus / Olinda Expectativas | sim, sem chave | sim | sim no histórico de `Data` (a série não apaga o dia anterior) | BR | alta |
| IBGE SIDRA / Agregados v3 | sim, sem chave | sim, com citação | não (número revisto vigente; sem data de divulgação no JSON) | BR | média |
| Transcrição de teleconferência | não há API gratuita abrangente | RI: só se o robots e o termo do site deixarem; SEC/CVM quando o arquivo foi protocolado | quando o documento está no EDGAR ou no IPE, a data de protocolo vale | BR e EUA, cobertura irregular | baixa como sistema; alta quando o arquivo existe na CVM ou na SEC |
| Calendário de resultados Nasdaq | o endpoint do site respondeu | não há licença de dado aberto; o payload traz consenso | `asOf` do dia da página | EUA | descartar; feed comercial **exige aprovação** |
| Quartr, Fiscal.ai, Finnhub pago e semelhantes | não | não testados de propósito | — | BR/EUA | **exige aprovação** |

## O que usar nas primeiras entregas

1. Estados Unidos, fundamentos e eventos: SEC submissions, companyfacts e o texto do 8-K/Exhibit 99. Para insiders, o Form 4 (XML) no dia, e o zip trimestral `form345` para a história.
2. Brasil, fundamentos e eventos: CVM DFP, ITR, FRE, IPE e VLMO. A data de corte é `DT_RECEB` ou `Data_Entrega`.
3. Macro com memória: Focus (Olinda) no Brasil e ALFRED nos Estados Unidos. SGS e SIDRA servem o retrato corrente; para replay, passar a gravar a resposta no dia em que ela foi lida.
4. Dado alternativo setorial, sem empresa nomeada no comércio exterior: Comex Stat, ANP (preço), ANEEL, ClinicalTrials.gov, openFDA, USAspending.
5. Preço brasileiro de tela: COTAHIST para uso próprio, sem republicar o arquivo.

Fica de fora do caminho padrão: frames da SEC como se fossem vintage, consenso de calendário (Nasdaq e afins), UP2DATA, e qualquer API que peça cartão.

## Piloto de indicadores de software

O Research Desk calcula, só para o setor de software e só com classificação sustentada, o crescimento anual da receita e a margem bruta do exercício. A unidade é percentual em fração. O contrato está em `src/investir/pesquisa/setorial.py` (`piloto-software-1`): operações enumeradas, sem expressão avaliada.

| Mercado | O que entra | Conta ou tag | Referência pública de demonstração |
|---|---|---|---|
| BR | DFP consolidado (`DRE_con`), moeda BRL, escala MIL ou UNIDADE já normalizada | receita `3.01`, lucro bruto `3.03` | TOTVS S.A. (TOTS3, CD_CVM 19992), zip [DFP 2025](https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/DFP/DADOS/dfp_cia_aberta_2025.zip). O SETOR_ATIV CVM é Comunicação e Informática, classificação ampla: sozinha não sustenta o piloto. No mercado, o setor é Programas e Serviços. |
| EUA | 10-K (e formas anuais do coletor) via companyfacts, moeda USD | receita na ordem do coletor; lucro bruto `GrossProfit` | Microsoft (MSFT, CIK 0000789019, SIC 7372), [companyfacts](https://data.sec.gov/api/xbrl/companyfacts/CIK0000789019.json). |

O número usa fatos consolidados já conhecidos na data de corte, dois exercícios de 12 meses comparáveis e o mesmo intervalo no numerador e no denominador da margem. Versão de documento com publicação posterior à data-base não entra. Receita recorrente e saúde de segmento não são calculadas: exigem dado próprio. Consolidação, calendário fiscal, aquisições e reconhecimento de receita ficam como limitação do indicador. Outro setor continua com cobertura pendente.

## SEC EDGAR

Documentação lida em 2026-12-04:

- Acesso e fair access: <https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data> (revisão indicada na página: 20 nov 2026). Teto de 10 requisições por segundo, somando todas as máquinas. O User-Agent tem de declarar quem pede, no formato de exemplo `Sample Company Name AdminContact@dominio`. `Accept-Encoding: gzip, deflate`.
- APIs: <https://www.sec.gov/page/edgar-application-programming-interfaces-old> (revisão indicada: 8 abr 2025). Sem autenticação e sem chave. JSON atualizado ao longo do dia. O zip em bloco (`companyfacts.zip`, `submissions.zip`) é republicado de madrugada, por volta das 3h ET.
- Página do desenvolvedor: <https://www.sec.gov/developer> (revisão indicada: 10 mar 2025). Bot não declarado é bloqueado.

Pedido sem User-Agent declarado recebeu HTTP 403, título “Your Request Originates from an Undeclared Automated Tool”. Uma sequência desses 403 levou a “Request Rate Threshold Exceeded”. O mesmo submissions da Apple, com User-Agent declarado (nome do projeto e um contato em formato de e-mail), recebeu HTTP 200. O contato real fica fora do repositório, no mesmo lugar em que o branch `claude/teses-guiadas` já espera `INVESTIR_SEC_UA`. Não há chave para gravar.

| Pedido | URL | O que voltou |
|---|---|---|
| Submissions | `https://data.sec.gov/submissions/CIK0000320193.json` | 200, Apple Inc., ticker AAPL, SIC 3571. Colunas de `filings.recent`: `accessionNumber`, `filingDate`, `reportDate`, `acceptanceDateTime`, `form`, `items`, `primaryDocument`. |
| Company concept | `https://data.sec.gov/api/xbrl/companyconcept/CIK0000320193/us-gaap/NetIncomeLoss.json` | 200, 341 fatos em USD. |
| Company facts | `https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json` | 200, 3,8 MB, 512 tags `us-gaap`. |
| Frames | `https://data.sec.gov/api/xbrl/frames/us-gaap/Assets/USD/CY2024Q3I.json` | 200, 5.752 empresas. Campos do item: `accn`, `cik`, `entityName`, `loc`, `end`, `val`. |
| Busca textual | `https://efts.sec.gov/LATEST/search-index?q=%22earnings%22&forms=8-K&dateRange=custom&startdt=2026-11-01&enddt=2026-11-07` | 200, total 2.002. O hit traz `file_date`, `items`, `adsh`, `file_type`. |
| Form 4 | `https://www.sec.gov/Archives/edgar/data/320193/000114036126046868/form4.xml` | 200, XML. |
| Exhibit 99.1 | `https://www.sec.gov/Archives/edgar/data/4977/000162828026070181/aflex991-q32026new.htm` | 200, release de resultado. |
| Dataset de insiders | `https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/2026q1_form345.zip` | 200, 13,8 MB, `Last-Modified: Tue, 07 Apr 2026`. |

Formato: JSON nas APIs; XML no Form 4; HTML no exhibit; TSV dentro do zip trimestral (`SUBMISSION.tsv`, `NONDERIV_TRANS.tsv`, `DERIV_TRANS.tsv`, `REPORTINGOWNER.tsv` e outros).

Frequência e defasagem: a API de submissions acompanha a disseminação (a página da API fala em atraso típico abaixo de um segundo; XBRL, abaixo de um minuto, maior em pico). Índices diários fecham à noite. Formulários 3, 4 e 5 aceitos depois das 22h ET podem sair no índice do dia útil seguinte. O zip trimestral de 2026q1 estava datado de 7 abr 2026.

Point-in-time:

- Submissions guarda `filingDate` (dia) e `acceptanceDateTime` (instante). No Form 4 testado: negócio em 2026-12-01, aceito em 2026-12-03T23:35:15Z, `filingDate` 2026-12-03. O código da operação é `S`, 2.398 ações ordinárias. A data do negócio não é a data em que o mercado soube.
- Companyfacts guarda cada versão com `filed`, `accn`, `form`, `fy`, `fp`, `end`. No lucro líquido anual da Apple com fim em 2025-09-27 há dois arquivamentos (2025-10-31 e 2026-11-03), os dois com valor 112.010.000.000. Em 49 de 56 fins de exercício anual o mesmo período aparece em mais de um accession. A consulta point-in-time escolhe o fato com `filed` menor ou igual à data de corte e, entre esses, o `filed` mais recente. Para o instante dentro do dia, cruzar o `accn` com `acceptanceDateTime` do submissions: o companyfacts só tem o dia.
- Frames, pela própria documentação, é “o último fato protocolado que melhor cabe no período”. O JSON testado não traz `filed`. Serve para um corte de hoje. Não serve para replay.
- Itens de 8-K vêm em `items` no submissions (texto `8.01,9.01` no 8-K da Apple de 2026-11-09) e como lista no EFTS (`["2.02","7.01","9.01"]` no exhibit da Aflac).

Termos: dado de arquivamento público dos EUA, disseminação descrita na política de privacidade ligada na página de acesso. O uso automatizado é permitido dentro do fair access. Não há chave. O User-Agent com contato é obrigatório.

## CVM

Portal CKAN <https://dados.cvm.gov.br/>. Os sete conjuntos consultados (`cia_aberta-doc-dfp`, `itr`, `fre`, `ipe`, `vlmo`, `cia_aberta-cad`, `fi-doc-cda`) vieram com `license_id` `odc-odbl`, `isopen: true`, título “Licença Aberta para Bases de Dados (ODbL) do Open Data Commons”, URL <http://www.opendefinition.org/licenses/odc-odbl>. Resumo oficial da licença: <https://opendatacommons.org/licenses/odbl/summary/>. Pode copiar, usar e criar obra a partir da base, com atribuição. Se uma versão adaptada da base for usada ou redistribuída em público, essa base adaptada também sai sob ODbL. Obra de análise (dossiê, número derivado) pede atribuição e não pede share-alike da obra. Plano institucional: <https://www.gov.br/cvm/pt-br/acesso-a-informacao-cvm/dados-abertos>.

Não há chave nem User-Agent especial. Não apareceu header de cota. Os zips anuais são o canal estável. O link `Link_Download` / `LINK_DOC` baixa o documento no ENET.

| Conjunto | URL do arquivo | O que foi lido |
|---|---|---|
| DFP | `https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/DFP/DADOS/dfp_cia_aberta_{ano}.zip` | 2026 (243 KB, 9 documentos) e 2025 (12,9 MB, 764 linhas de índice). Índice: `CNPJ_CIA`, `DT_REFER`, `VERSAO`, `DENOM_CIA`, `CD_CVM`, `DT_RECEB`, `LINK_DOC`. Demonstrativo: `CD_CONTA`, `DS_CONTA`, `VL_CONTA`, `ESCALA_MOEDA`, `ST_CONTA_FIXA`, `ORDEM_EXERC`. |
| ITR | `https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/ITR/DADOS/` | Listagem 2011–2026. O zip de 2026 tem 28 MB e data de diretório 29 nov 2026. Metadados ODbL lidos. O miolo do zip não foi aberto nesta rodada; o layout segue o mesmo portal do DFP. |
| FRE | `https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/FRE/DADOS/fre_cia_aberta_2026.zip` | 8,3 MB, 36 CSVs (capital, remuneração, partes relacionadas, administradores, distribuição de capital). Índice com `DT_RECEB`. Amostra: referência 2026-12-31, versão 1, recebimento 2026-05-29. |
| IPE | `https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/IPE/DADOS/ipe_cia_aberta_2026.zip` | 2,0 MB, 42.154 linhas, `Last-Modified: Sun, 29 Nov 2026`. Colunas: `Data_Referencia`, `Data_Entrega`, `Categoria`, `Tipo`, `Versao`, `Link_Download`. |
| VLMO | `https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/VLMO/DADOS/vlmo_cia_aberta_2026.zip` | Índice mais `vlmo_cia_aberta_con_2026.csv` (48.842 linhas). Dicionário em `.../VLMO/META/meta_vlmo_cia_aberta.zip`. |
| Cadastro | `https://dados.cvm.gov.br/dados/CIA_ABERTA/CAD/DADOS/cad_cia_aberta.csv` | 200. Metadado modificado em 2026-12-03. |

Frequência: os zips de 2026 que listamos estavam com data 29 nov 2026, cinco dias antes desta consulta. O dump aberto não é intradiário. O PDF do documento, pelo link do CSV, baixa na hora (testado).

Point-in-time:

- `DT_RECEB` no DFP/FRE e `Data_Entrega` no IPE/VLMO são a data de entrega/recebimento. No dicionário do VLMO, `Data_Entrega` está descrita como “Data de entrega/recebimento do documento”.
- O índice do DFP 2025 tem 77 pares `(CD_CVM, DT_REFER)` com mais de uma versão (até a versão 3). Exemplo: FASA, referência 2025-12-31, versão 1 recebida em 2026-06-16 e versão 2 em 2026-06-24. Na DRE consolidada, a conta 3.11 dessa companhia só aparece na versão 2. O índice lembra que houve reapresentação; o demonstrativo aberto testado guarda o número da versão vigente. Usar `DT_RECEB` dessa versão evita olhar um número antes de ele existir, e não recupera o número que o mercado viu na versão anterior. O comentário do coletor em `claude/teses-guiadas` está alinhado com esse teste.
- No IPE as versões convivem: 2.077 grupos de assunto têm mais de uma `Versao`, e `Data_Entrega` é de cada linha. Dá para escolher a versão já entregue na data de corte.

IPE, categorias mais frequentes no arquivo de 2026: valores mobiliários negociados e detidos (8.112), assembleia, reunião da administração, dados econômico-financeiros, comunicado ao mercado, fato relevante (2.317), calendário de eventos corporativos (593). Tipos úteis: press-release (1.601), apresentações a analistas (1.462). Fato relevante testado: Banco do Brasil, assunto de payout, `Data_Referencia` e `Data_Entrega` em 2026-01-19, versão 1. Calendário testado: o download devolveu PDF (`%PDF-1.4`, nome `001023000101012.pdf`), não uma tabela. O calendário brasileiro gratuito é esse PDF protocolado, com data de entrega, e não uma API de datas já parseadas.

VLMO é o conjunto “Valores Mobiliários Negociados e Detidos”, notícia da CVM de 27 jun 2023, categoria ainda rotulada “art. 11 da Instr. CVM nº 358”. É o sucessor aberto do formulário 358. O analítico tem cargo, tipo de movimentação, ativo, quantidade, preço, volume e `Data_Movimentacao`. Não há coluna de nome da pessoa. No arquivo de 2026, cargo preenchido em 48.605 de 48.842 linhas. Movimentos incluem “Compra à vista” (4.794) e “Venda à vista” (7.550). Amostra: Banco do Brasil, cargo “Conselho Fiscal ou Vinculado”, compra à vista em 2026-04-29, quantidade 100, preço unitário 0. Preço zerado aparece; não tratar zero como preço de tela. A data em que o mercado soube é a `Data_Entrega` do índice, não a `Data_Movimentacao`.

## B3

COTAHIST, arquivo diário testado:

`https://bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_D03122026.ZIP`

HTTP 200, 501.150 bytes, `Last-Modified: Thu, 03 Dec 2026 23:26:16 GMT`. Dentro, texto de largura fixa: header `00COTAHIST.2026BOVESPA 20261203`, 13.303 linhas, linha da PETR4 no pregão de 03/12/2026. O anual `COTAHIST_A2025.ZIP` respondeu 200 no HEAD. `COTAHIST_D28112026.ZIP` respondeu 404 (28 nov 2026 foi sábado). Página descritiva: <https://www.b3.com.br/pt_br/market-data-e-indices/servicos-de-dados/market-data/historico/mercado-a-vista/cotacoes-historicas/>. O texto da página diz que a série começa em 1986, na moeda e na forma de cotação da época, sem ajuste de inflação nem de proventos. O layout oficial está marcado como informação pública (`SeriesHistoricas_Layout.pdf`).

A B3 também tem política comercial de market data para distribuidores, com seção de dados históricos. Este levantamento não extraiu a tabela de preços vigente. O que ficou demonstrado é o download público do arquivo, sem chave. Uso próprio desse arquivo publicado cabe no caminho gratuito. Republicar o arquivo, montar feed ou servir terceiro é outro regime e **exige aprovação**. UP2DATA e o módulo iMercado de eventos são produto contratado; ficam fora.

Empresas listadas, backend do site (não é API documentada de dado aberto):

`https://sistemaswebb3-listados.b3.com.br/listedCompaniesProxy/CompanyCall/GetInitialCompanies/{base64}`

O corpo decodificado foi `{"language":"pt-br","pageNumber":1,"pageSize":2}`. HTTP 200, `totalRecords` 3.577, com `codeCVM`, `cnpj`, `companyName`. O cadastro CVM em ODbL cobre a necessidade de emissor (código, CNPJ, denominação) com licença explícita. O JSON da B3 fica como atalho frágil, prioridade baixa.

`GetListedCashDividends` respondeu 200 com página vazia para os corpos `tradingName=PETR` e `issuingCompany=PETR`. Não dá para depender desse formato. `eventsCalendarProxy/.../GetEvents` respondeu 404. Não há, neste teste, calendário público de resultados da B3. Proventos e agenda de companhia, quando interessarem, saem do IPE (calendário em PDF e fatos relevantes), não de um feed da B3.

## Comex Stat

Documentação: <https://api-comexstat.mdic.gov.br/docs>. Base `https://api-comexstat.mdic.gov.br`. Sem chave.

- `GET /general/dates/updated` → `{"updated":"2026-11-06","year":"2026","monthNumber":"10"}`. Em 4 dez 2026 a base ia até outubro, atualizada em 6 nov.
- `POST /general?language=pt` com fluxo `export`, NCM `27090010`, janeiro de 2024, detalhes `ncm` e `country`, métricas FOB e kg → 200. A linha da China traz `metricFOB` 2.545.966.912 e `metricKG` 4.876.517.040.

Formato JSON. A documentação diz que a API tem as mesmas limitações de tempo e de linhas das telas, e aponta os dados abertos brutos para extração grande: <https://www.gov.br/mdic/pt-br/assuntos/comercio-exterior/estatisticas/base-de-dados-bruta>. Atualização mensal, com defasagem de cerca de um mês neste teste (outubro visível em 4 de dezembro). Não há nome de empresa importadora ou exportadora. Não há data de publicação por linha; `updated` é a data da base inteira. Revisões da balança, quando existem, sobrescrevem. Para replay, arquivar a resposta.

Uso pessoal automatizado é o próprio propósito da API. Citar o MDIC / Comex Stat.

## ANP

Página de preços: <https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/serie-historica-de-precos-de-combustiveis> (HTML atualizado, na página, em 13 nov 2026). A pesquisa é semanal, por força do art. 8º da Lei 9.478/1997, segundo o texto da página. O HTML trouxe 230 arquivos. O zip do primeiro semestre de 2026 foi baixado:

`https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/arquivos/shpc/dsas/ca/ca-2026-01.zip`

HTTP 200, 8,3 MB. CSV `Preços semestrais - AUTOMOTIVOS_2026_01.csv`, 422.413 linhas, separador `;`. Colunas: região, estado, município, revenda, CNPJ da revenda, endereço, produto, data da coleta, valor de venda, valor de compra, unidade, bandeira. Amostra, sem repetir endereço: gasolina em Cruzeiro do Sul/AC, coleta em 02/01/2026, venda 7,97 R$/litro, bandeira Ipiranga. O arquivo identifica o posto (CNPJ e endereço). Serve para nível e dispersão de preço. Não republicar o cadastro de postos como produto.

A página de produção nacional (<https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/producao-de-petroleo-e-gas-natural-nacional>) respondeu 200 e o HTML não trouxe href de csv ou zip. O arquivo de produção não foi lido. Fica anotado, prioridade média, pendente de achar o arquivo na próxima passagem. Portal geral: <https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos>.

Não há chave. A data útil é “Data da Coleta”. Não há vintage de revisão no CSV. Atualização por arquivo semestral (o primeiro semestre de 2026 já estava publicado em 4 dez).

## ANEEL

Portal <https://dadosabertos.aneel.gov.br/>. CKAN, sem chave.

Conjunto `tarifas-distribuidoras-energia-eletrica`: `license_id` `odc-odbl`, metadado modificado em 2026-12-04T10:03:05Z. Recurso CSV com datastore ativo, modificado em 2026-12-04T10:01:56Z. Consulta:

`https://dadosabertos.aneel.gov.br/api/3/action/datastore_search?resource_id=fcf2906c-7c32-4b9b-a637-054e7a5234f4&limit=1`

HTTP 200, 335.669 registros. Campos incluem `DatGeracaoConjuntoDados` (na linha, `2026-12-04`), `SigAgente`, `NumCNPJDistribuidora`, `DatInicioVigencia`, `DatFimVigencia`, `VlrTUSD`, `VlrTE`. A vigência da tarifa é o intervalo regulatório; `DatGeracaoConjuntoDados` é o dia em que o conjunto foi gerado. O histórico de vigências está na tabela (a linha 1 começa em 2010). Não é um ALFRED: uma correção de tarifa passada pode reescrever a linha. Para replay fino, arquivar o CSV no dia.

SIGA (geração): conjunto `siga-sistema-de-informacoes-de-geracao-da-aneel`, também `odc-odbl`, metadado modificado em 2026-12-03. Não foi aberta uma linha do SIGA nesta rodada; a licença e a existência foram lidas no `package_search`.

Termo: ODbL, igual à CVM. Atribuição à ANEEL. Uso pessoal automatizado permitido. A página do portal descreve dado aberto com crédito à fonte, no marco do Decreto 8.777/2016.

## ClinicalTrials.gov API v2

Base <https://clinicaltrials.gov/api/v2/>. Especificação: <https://clinicaltrials.gov/api/oas/v2/ctg-oas-v2.yaml>. Sobre a API: <https://clinicaltrials.gov/data-api/about-api>. Termos do site: <https://clinicaltrials.gov/about-site/terms-conditions> (o HTML dos termos não renderizou texto útil neste ambiente; a API em si foi exercida).

- `GET /api/v2/version` → `apiVersion` 2.0.5, `dataTimestamp` 2026-12-03T10:00:05.
- `GET /api/v2/studies?query.term=semaglutide&pageSize=1` → estudo `NCT07772960`, status `RECRUITING`, primeira postagem 2026-08-19, última atualização postada 2026-11-04.
- `GET /api/v2/studies/NCT07772960` → 200, com `studyFirstPostDateStruct` e `lastUpdatePostDateStruct`.
- `GET /api/v2/studies/NCT07772960/history` → 404.

Sem chave. Nenhum header de cota na resposta. A página da API descreve atualização diária de segunda a sexta, em geral até 9h ET, e manda conferir `dataTimestamp`. Não foi publicado, nas páginas lidas, um número máximo de requisições. Uso pessoal automatizado é o uso previsto da API pública. O registro vigente tem as datas de postagem; a API testada não devolve versões antigas do protocolo. Para saber o que estava escrito numa data passada, é preciso ter arquivado o JSON.

## openFDA

Termos: <https://open.fda.gov/terms/>. Autenticação e cotas: <https://open.fda.gov/apis/authentication/>.

O dado, salvo aviso em contrário na documentação do conjunto, é domínio público com dedicação CC0. Dá para copiar, modificar e distribuir, inclusive para fim comercial, sem pedir licença. Atribuição é pedida, não exigida. Há exceção expressa para conteúdo GMDN, que não pode ser extraído para serviço comercial ou treino de IA sem licença do GMDN Agency. Evento adverso de medicamento não cai nessa exceção.

Cotas publicadas na página de autenticação: sem chave, 240 pedidos por minuto e 1.000 por dia, por IP; com chave gratuita, 240 por minuto e 120.000 por dia, por chave. A chave, se um dia for usada, fica fora do repositório. A chamada abaixo foi sem chave.

`GET https://api.fda.gov/drug/event.json?search=patient.drug.openfda.generic_name:semaglutide&limit=1`

HTTP 200, `last_updated` 2026-10-28, total 78.023 relatos. O `meta` traz `disclaimer`, `terms` e `license`. Não veio header numérico de cota. Em 4 dez 2026 a base de eventos estava carimbada em 28 out. Não há parâmetro de vintage. `receivedate` é o recebimento do relato na FDA, não a data em que aquela versão da base foi congelada. Snapshots para replay precisam ser gravados aqui, ou usados os downloads periódicos que a FDA publica à parte.

O disclaimer pede para não usar o openFDA como decisão de cuidado médico. Isso cabe no produto: é dado de pesquisa, não alerta clínico.

## USAspending

API <https://api.usaspending.gov/>. Documentação de endpoints: <https://api.usaspending.gov/docs/endpoints>. O README do código público (<https://github.com/fedspendingtransparency/usaspending-api>) diz que o dado federal é aberto e fornecido ao público no âmbito do DATA Act. Sem chave.

`POST https://api.usaspending.gov/api/v2/search/spending_by_award/` com período 2024-10-01 a 2024-12-31, tipos A–D, palavra `semiconductor`, `limit` 1. HTTP 200. O primeiro prêmio voltou com `Award ID` `SPE7MX21C0002`, recipiente BAE Systems Information and Electronic Systems Integration Inc., valor 328.573.678,35, agência Department of Defense, `Start Date` 2021-05-06. A mensagem da API lembra que a busca limita o início a 2007-10-01; o arquivo completo pede o download em bloco.

`limit` máximo observado em documentação de terceiros e no comportamento conhecido do endpoint é 100; este teste usou 1. Não há header de cota. Não há número oficial de pedidos por minuto na documentação lida. Tratar como serviço público: pouco paralelismo, pausa entre páginas, recuo em 5xx.

`Start Date` é o início do prêmio, não o dia em que o registro ficou visível. A busca devolve o estado vigente. Vintage, para replay, é o snapshot de banco que o próprio site oferece para download, arquivado por nós. Prioridade média para exposição de empresas americanas a contrato público (saúde, defesa, semicondutores), não para backtest diário.

## FRED e ALFRED

Termos da API: <https://fred.stlouisfed.org/docs/api/terms_of_use.html>, que incorporam os termos legais do site e a política de privacidade. A chave é gratuita e obrigatória para a API. Pedido sem `api_key` devolveu HTTP 400: “Variable api_key is not set”. A chave não foi criada nesta pesquisa e não deve ser commitada. Quando existir, fica em variável de ambiente.

Pontos dos termos que mudam a arquitetura:

- Séries de terceiros podem ter copyright. A nota da série com a palavra Copyright exige permissão do dono para qualquer uso além do pessoal. O Fed de St. Louis não dá essa permissão. PIB americano não está nesse grupo; muitos índices de mercado estão.
- É proibido replicar a experiência essencial dos sites FRED ou ALFRED.
- O aplicativo tem de exibir: “This product uses the FRED® API but is not endorsed or certified by the Federal Reserve Bank of St. Louis.”
- O Fed pode mudar o teto de pedidos sem aviso. A página de erros da API, citada por fontes secundárias em 2026, fala em 120 pedidos por minuto antes de HTTP 429. Esse número não está escrito nos termos. Tratar 120/min como teto operacional atual, não como contrato.
- Não esconder a identidade do aplicativo.

ALFRED é a mesma API com vintage. Endpoints úteis, todos com a chave: `fred/series/observations` com `realtime_start` e `realtime_end`, e `fred/series/vintagedates`. Documentação de entrada: <https://fred.stlouisfed.org/docs/api/fred/>.

Prova de que a vintage existe, sem chave, pelo CSV que o gráfico do site entrega:

- `https://fred.stlouisfed.org/graph/fredgraph.csv?id=GDP` → coluna `GDP`, 319 observações.
- `https://alfred.stlouisfed.org/graph/alfredgraph.csv?id=GDP&vintage_date=2020-01-31` → coluna `GDP_20200131`, 292 observações. O trimestre 2019-10-01 vale 21.734,266 nessa vintage e 21.933,217 na série vigente. Há 84 trimestres diferentes entre as duas séries.

O CSV demonstra o dado. O caminho de produção é a API, com chave fora do git e com o aviso de atribuição. O CSV de gráfico não é o contrato de uso automatizado.

Point-in-time: sim, e é a fonte certa para macro americano revisável (PIB, emprego, produção industrial). Sem a vintage, o número de hoje contaminaria o replay.

## BCB: SGS e Focus

SGS, já usado em `src/investir/sources/bcb.py`:

`https://api.bcb.gov.br/dados/serie/bcdata.sgs.432/dados/ultimos/3?formato=json`

HTTP 200. Em 4 dez 2026 os três pontos da Selic meta (série 432) vieram datados de 07, 08 e 09/12/2026, valor 13,75. A data do SGS, nessa série, é a vigência, e pode ser futura. A série 13522 (IPCA 12 meses) devolveu 01/10/2026 = 4,63, igual ao SIDRA do período 202610. A data do SGS é a referência do dado, não o dia da publicação. Não há vintage. IPCA mensal, uma vez publicado, quase não se revisa; outras séries do SGS se revisam e o JSON só mostra o valor vigente. Para o ritual de hoje, o SGS basta. Para replay, gravar a coleta.

Sem chave, sem header de cota. Uso pessoal automatizado já é o desenho da fase 1. Citar o Banco Central.

Focus / expectativas, OData:

`https://olinda.bcb.gov.br/olinda/servico/Expectativas/versao/v1/odata/ExpectativasMercadoAnuais?$top=2&$orderby=Data%20desc&$filter=Indicador%20eq%20'IPCA'&$format=json`

HTTP 200. Campos: `Indicador`, `Data`, `DataReferencia`, `Media`, `Mediana`, `DesvioPadrao`, `Minimo`, `Maximo`, `numeroRespondentes`, `baseCalculo`. Amostra: IPCA, `Data` 2026-11-27, referência 2026, mediana 5,1715, 147 respondentes, `baseCalculo` 0. O serviço lista também Top5, mensais, trimestrais, Selic e inflação em 12 e 24 meses.

`Data` é dia de semana e o histórico permanece (há linha em 23, 24, 25, 26 e 27 nov 2026). Há duas linhas por dia se não filtrar `baseCalculo`. Em 4 dez 2026 a `Data` mais nova do IPCA anual era 27 nov 2026, sete dias antes. Não existe um segundo campo “publicado em”. Para point-in-time, `Data` é o carimbo disponível, e a defasagem observada impede tratar a série como se estivesse em tempo real. Citar o Banco Central. Sem chave.

O portal <https://dadosabertos.bcb.gov.br/> publica muitos conjuntos do SFN sob ODbL. Isso não foi relido como licença específica do SGS ou do Olinda de expectativas; esses dois endpoints simplesmente respondem sem autenticação. A página institucional <https://www.bcb.gov.br/acessoinformacao/dadosabertos> depende de JavaScript e não devolveu o texto da licença neste ambiente.

## IBGE SIDRA

API de agregados v3: <https://servicodados.ibge.gov.br/api/v3/agregados/1737/metadados>. A API antiga do Sidra (<https://apisidra.ibge.gov.br/>) também respondeu, no agregado 1737. Sem chave.

Metadado do IPCA (tabela 1737): periodicidade mensal, início 197912, fim 202610. Variáveis 63 (variação mensal), 2265 (12 meses), 2266 (número-índice) e as acumulações de 3 meses, 6 meses e no ano.

`GET .../agregados/1737/periodos/-1/variaveis/63|2265?localidades=N1[all]` → outubro de 2026, variação mensal 0,14 e 12 meses 4,63. Em 4 dez 2026 o novembro ainda não estava na tabela, o que combina com a divulgação do IPCA por volta do dia 10 do mês seguinte.

O JSON não traz data de divulgação nem versão. O número é o vigente. IPCA mensal publicado não costuma ser reescrito; contas nacionais e PNAD, sim. Nas séries revisáveis, usar o valor de hoje para uma data antiga é look-ahead. O remedio é arquivar a resposta no dia da coleta. A página institucional do IBGE devolveu 403 neste ambiente; não há, neste dossiê, um parágrafo de licença copiado do site. O uso observado é API pública, sem chave, e a citação ao IBGE é o cuidado mínimo.

## Transcrições e calendários de resultados

Não existe uma API gratuita que cubra as teleconferências de Brasil e Estados Unidos.

O que é gratuito e permitido:

- SEC, Exhibit 99 de 8-K item 2.02. O arquivo da Aflac (4 nov 2026) é o release (“today reported its third quarter results”), com lucro contábil e ajustado. Não é a transcrição pergunta-e-resposta. Busca EFTS por `"conference call transcript"` em 8-K, de janeiro a novembro de 2026, devolveu 52 documentos. A amostra é o próprio 8-K, não um exhibit dedicado. Transcrição integral protocolada existe em alguns emissores e não é a regra.
- CVM IPE. No arquivo de 2026 há 2 assuntos com “transcrição” e “call”: MRV, “Transcrição Call de Resultados - 2T26”, categoria comunicado ao mercado, tipo apresentação a analistas, `Data_Entrega` 2026-08-17, com link de download. Press-release e apresentação são abundantes (1.601 e 1.462). O grosso do material de resultado brasileiro está aí, em PDF, com data de entrega.
- Site de RI. `robots.txt` da Petrobras (<https://www.investidorpetrobras.com.br/robots.txt>) permite o site e bloqueia `wp-admin`. O da Vale bloqueia caminhos de portal e impõe atraso a alguns bots, sem fechar a área de investidores. Isso não é uma licença de republicação. Baixar um PDF público de uma companhia, respeitando o robots, para arquivo pessoal, é complemento. Não é a base do sistema.

Calendário futuro:

- Brasil: categoria IPE “Calendário de Eventos Corporativos” (593 documentos no zip de 2026). O arquivo testado é PDF. A data em que o calendário passou a valer é `Data_Entrega`. Uma reapresentação (Banco do Brasil, versão 2) tem entrega própria.
- Estados Unidos: a SEC não publica calendário futuro. O item 2.02 confirma o resultado depois de divulgado. O endpoint `https://api.nasdaq.com/api/calendar/earnings?date=2026-12-03` respondeu 200 e trouxe `epsForecast` e número de estimativas (consenso). O `robots.txt` do Nasdaq pede `Crawl-delay: 30` e não licencia o dado. Consenso e dado de bolsa da Nasdaq são produto de contrato. Não usar. Feed equivalente **exige aprovação**.
- Quartr, Fiscal.ai e o degrau pago de agregadores de transcrição não foram chamados. São serviço pago. **Exige aprovação.**

## Fontes já referidas no repositório e ainda não liberadas

**Atualização M3 (2026-12-05):** as condições de Fundamentus, Yahoo e brapi foram reavaliadas em [termos-de-fontes.md](governanca/termos-de-fontes.md), com limites efetivos, flags de autorização e a pendência do Yahoo legado no Radar. A tabela abaixo preserva a fotografia da issue #10.

Confirmado em `git ls-remote`: não existe branch `producao`. Os coletores abaixo estão em `origin/claude/teses-guiadas` (9b2ceac), não no `main`.

| Fonte no branch | Situação nesta verificação |
|---|---|
| CVM DFP/ITR, CDA, SEC companyfacts/submissions, BCB SGS, COTAHIST | URLs batem com o que foi testado. CVM é ODbL, como o comentário do código diz. SEC exige o User-Agent que o código já deixa configurável. |
| Fundamentus (`resultado.php`) | Não li os termos. `robots.txt` respondeu 404. Não promover a raspagem até o termo ser lido. |
| Yahoo Chart (`query1.finance.yahoo.com`, Ibovespa no radar) | Não li os termos nesta rodada. Não promover. |
| brapi, citado no `SPEC.md` como meta de 1.000 req/mês | Não testei o plano vigente. Enquanto for serviço de terceiro com chave, tratar cota e termo antes de ligar. |
| Google Notícias, YouTube, Bluesky, no radar | Fora da lista desta missão. Continuam como estão no branch, sem novo aval. |

## Alternativas que não entram

- Qualquer consenso de lucro (Nasdaq, e o que um plano gratuito de vendor embute em calendário).
- UP2DATA, iMercado eventos, Área Logada da B3 para dado de mercado. A Área Logada é dado do próprio investidor, com contrato e autorização, e não é fonte pública de research.
- Frames da SEC como substituto de vintage.
- Transcrição “de graça” raspada de Seeking Alpha, Motley Fool ou agregador. Não testei esses sites de propósito.
