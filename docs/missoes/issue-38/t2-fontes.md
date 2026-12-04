# Missão #38 · t2 · Fontes oficiais de 32 gestoras (issue #40)

> Consulta: **2026-12-04**. Rascunho legível por máquina: [`fontes-candidatas.json`](../../evidencias/issue-38/fontes-candidatas.json).
> As URLs foram reconsultadas com `curl` na mesma data ([`reverificacao-urls.json`](../../evidencias/issue-38/reverificacao-urls.json)).
> Cópias dos robots.txt: [`robots/`](../../evidencias/issue-38/robots/). CNPJs conferidos no cadastro CVM: [`cvm-classes-selecionadas.json`](../../evidencias/issue-38/cvm-classes-selecionadas.json), a partir de `registro_fundo_classe.zip` baixado em 2026-12-04.

## Resumo

- Foram verificadas **32 gestoras**: as 27 candidatas da issue mais 5 que já estão no CDA do radar (Verde, Genoa, Truxt, Charles River e Organon).
- Status: **15 `ok`**, **11 `parcial`**, **2 `bloqueado`** (Dynamo e Opportunity) e **4 `sem_arquivo`** (ARX, Tarpon, Tempo e Truxt).
- **29 gestoras têm 3 ou mais documentos reais datados** listados. Das 15 com status `ok`, todas têm arquivo oficial útil, o que supera a meta de 12.
  As exceções têm justificativa individual:
  - SPX: as cartas exigem cadastro.
  - Tempo e Truxt: não publicam cartas.
- O pedido citava 3 arquivos diretos no `padrao.json`. O potencial real é de **15 arquivos `ok`**, mais 8 `parcial` coletáveis com ressalva:
  - relatórios mensais via API WordPress: Navi, Perfin, AZ Quest e Velt;
  - snapshot mensal de URL fixa: Real Investor e Constellation;
  - restrição de reprodução: Sharp e Alaska.
- **A Dynamo, hoje uma das 3 fontes diretas do radar, tem robots.txt que veta agentes de IA**: ClaudeBot, Claude-User, anthropic-ai, GPTBot, CCBot e outros (ver [`robots/dynamo.txt`](../../evidencias/issue-38/robots/dynamo.txt)). A coleta atual usa um user-agent genérico e passa pelo `User-agent: *`. Como o texto vai para agentes LLM, a classificação aqui é `bloqueado`, até o dono decidir (ver "Decisões para a t3").

## Política de coleta aplicada (para t3/t4)

| Nível | Critério | Gestoras | Status |
|---|---|---|---|
| Livre | Robots permite o caminho e não há cláusula contra coleta ou reprodução | maioria | conforme o arquivo |
| Restrição de reprodução | O robots permite, mas o aviso legal veda "copiar/reproduzir" sem autorização | Sharp, Alaska, Perfin, Tarpon | `parcial` (Sharp, Alaska); Perfin `parcial` por outro motivo; Tarpon `sem_arquivo`. Uso: indexar e guardar **metadados, hash, link e trecho curto citado**. Não republicar nem redistribuir o PDF. Guardar cópia integral só com autorização. |
| Vetado | Os termos vedam "qualquer tipo de utilização", o robots veta agentes de IA, ou a carta exige cadastro/login | Opportunity, Dynamo, SPX (cartas), Velt (cartas) | `bloqueado` ou `parcial` só na parte pública |

Este documento não tira conclusões sobre o significado jurídico dos avisos. Eles foram aplicados de forma conservadora e uniforme. Sharp e Alaska têm cláusulas equivalentes e receberam o mesmo status, o que corrige a classificação inicial da pesquisa (`bloqueado` e `ok`, respectivamente; o JSON guarda `status_pesquisa`).

## Achados técnicos que mudam o coletor

1. **A data real raramente vem da pasta de upload do WordPress.**
   - Organon: as 11 cartas estão em `/2026/07/`, porque foram reenviadas.
   - Perfin: a pasta corresponde ao mês seguinte ao de referência.
   - Encore: o `published_at` dos itens antigos é 2021-01-29 para todos.

   O coletor deve preferir, nesta ordem: o texto da 1ª página do PDF, o nome do arquivo e o rótulo da página, nunca a pasta. Fica registrado de qual fonte a data veio.
2. **URLs fixas são sobrescritas todo mês** (Tarpon, ARX, Real Investor, Constellation, lâminas SPX). O histórico só existe se o próprio coletor fizer um snapshot mensal com hash, e sem backfill possível.
3. **APIs públicas WordPress dão o histórico que a página esconde**: Navi, Perfin e Kinea usam `/wp-json/wp/v2/media?search=...`; a Brasil Capital usa `admin-ajax.php?action=alm_get_posts`. A Verde tem índice JSON estático por fundo em `/public/fundos/data/relatorios/<id>.json`, e a Velt usa GraphQL (DatoCMS). Todos esses caminhos são permitidos pelo robots.
4. **Vários PDFs são imagem** e exigem OCR (Constellation, AZ Quest recentes). Os PDFs da Squadra são criptografados: o `pypdf` precisa do pacote `cryptography`.
5. **Armadilhas de rede:**
   - Os PDFs da Guepardo dão 404 em `HEAD` e 200 em `GET`.
   - As cartas antigas da HIX apontam para o IP `54.226.246.61`, que não responde; trocar o host por `hixcapital.com.br` funciona.
   - O certificado TLS da Truxt vem sem a cadeia intermediária e o curl falha com erro 60. Validamos com o intermediário DigiCert oficial, sem desativar a verificação.
   - A Opportunity responde 416 a pedidos com `Range`.
6. **A carta da casa nem sempre é a carta do fundo de ações.** Verde, Genoa, Kinea, Opportunity e SPX são casas principalmente macro. É preciso identificar o fundo de ações de cada uma (Verde AM Ações, Genoa Arpa, Kinea Gama, Opportunity Lógica, SPX Falcon/Patriot) e não comparar macro com Ibovespa.
7. **Frequência baixa ou arquivo parado.**
   - A Bogari não publica desde abr/2021.
   - A Encore parou as cartas escritas em 2022 (agora só há vídeo).
   - A Absoluto e a Sharp publicam uma carta por ano.
   - A Squadra passou a uma carta pública por ano.

   O peso por volume deve levar isso em conta, senão casas como a SPX dominam pelo volume de notícias.

## Decisões para a t3 (arquitetura)

- **Dynamo:** respeitar o veto a agentes de IA. Opções: (a) guardar só link e metadados com um coletor sem LLM; (b) o dono pede autorização à gestora; (c) retirar `Dynamo (cartas)` do `padrao.json`. Recomendo **(a)** até haver (b).
- **Sharp, Alaska, Perfin e Tarpon:** decidir se o banco local pode guardar o PDF integral (cópia privada) ou só hash, trecho e link. A recomendação conservadora é a segunda opção.
- **Snapshots mensais:** para fontes de URL fixa, a t4 precisa de um job mensal com hash, porque o backfill é impossível.
- **Agregadores:** o Quem Tem Boca Investe proíbe "scraping massivo, automação de coleta", e o Endurion e o Plutocrata vetam IA e raspagem. Servem só para descoberta **manual** de gestoras novas. O que foi descoberto está na seção "Gestoras novas para a próxima rodada".

## Cobertura por gestora (tabela-mestre)

| # | Gestora | Mandato principal | URL de cartas/relatórios | Tipo | Data real | Profundidade | Login | Status |
|---|---|---|---|---|---|---|---|---|
| 1 | Guepardo Investimentos | long only | https://www.guepardoinvest.com.br/cartas-da-gestora/ | lista HTML | no nome do arquivo: Carta-<n>-Carta-aos-Investidores-<MesAA/nTAA>.pdf  | 2005-03 (carta nº1) até 2T26 (nº118); ~118 cartas | não | **ok** |
| 2 | Squadra Investimentos | long bias | https://www.squadrainvest.com.br/cartas/ | lista HTML | rótulo na página ('2026 – 1º semestre') e no nome do arquivo (Squadra_ | carta de 2009 (jan/2010) até 1S26 (ago/2026); ~20 cartas; no | não | **ok** |
| 3 | Bogari Capital (Bogari Gestão de Investimentos Ltda.) | long only | https://bogaricapital.com.br/biblioteca/cartas/ | lista HTML | no rótulo da página: 'Carta Bogari 35 – Saúde (Abr/21)'. URL só traz p | 2008-07 (carta 01) até 2021-04 (carta 35); 35 cartas, aprox. | não | **ok** |
| 4 | HIX Capital (HIX Investimentos Ltda.) | long only | https://hixcapital.com.br/index.php/conteudo/ | lista HTML | rótulo na página ('HIX CAPITAL – CARTA AOS INVESTIDORES / Jun 2026') e | Dez/2012 até Jun/2026 (1S26); ~28 cartas semestrais HIX + 3  | não | **ok** |
| 5 | Brasil Capital (BC Gestão de Recursos Ltda.) | long only | https://brasilcapital.com/cartas-de-gestao/ | lista HTML | rótulo/título '3T26' na página e no nome do arquivo (Carta-BC_3T26.pdf | 1T17 até 3T26; 39 cartas trimestrais (filtro por ano 2017-20 | não | **ok** |
| 6 | IP Capital Partners (Investidor Profissional Gestão de Recursos Ltda.) | long only | https://ip-capitalpartners.com/relatorios/ | lista HTML | rótulo na página ('RELATÓRIO DE GESTÃO FEVEREIRO 2026', antigos '1º Tr | 1999-03 até 2026-02; ~90 relatórios (trimestrais até ~2019,  | não | **ok** |
| 7 | Dynamo Administração de Recursos Ltda | long only | https://www.dynamo.com.br/pt/cartas-dynamo | lista HTML | Na página só há número e título (sem data). Data real no texto do PDF: | Cartas 24 a 131 visíveis (≈11 páginas x 10 ≈ 105 cartas); as | não | **bloqueado** |
| 8 | Encore Asset Management | long bias | https://encore.am/midias/?categoria=cartas&q=&ano=&mes=&sort=published_desc&page=1&lang=br | JS | Campo published_at do JSON é confiável só para itens recentes (ex.: Co | Cartas: nº1 (Nosso Manifesto, ~2021) a nº10 (2º semestre de  | não | **parcial** |
| 9 | Real Investor Asset Management Ltda | long only | https://www.realinvestor.com.br/fundos/real-investor-fic-fif-acoes-rl | lista HTML | No nome do arquivo/URL (ex.: /funds/2026.11/Relatorio-de-Gestao-Real-I | Apenas o mês corrente (nov/2026) por fundo; sem histórico pú | não | **parcial** |
| 10 | Trígono Capital Ltda | long only | https://trigonocapital.com/resenhas | WordPress/RSS | No slug/título do post ('desempenho-dos-fundos-outubro-de-2026'), no d | Dez/2019 até out/2026 (≈14 páginas de blog, ~80+ posts mensa | não | **ok** |
| 11 | Constellation Investimentos e Participações | long only | https://constellation.com.br/pra-voce/acoes/ | lista HTML | No nome do arquivo (ex.: /wp-content/uploads/2026/11/Outubro-2026-–-Co | Apenas o mês mais recente (out/2026). Restam lâminas antigas | não | **parcial** |
| 12 | SPX Capital (SPX Gestão de Recursos Ltda.) | macro | https://www.spxcapital.com.br/acoes/ | outro | Na 1ª página do PDF da lâmina ('FALCON SPX RL FIF CIC AÇÕES novembro/2 | Apenas o mês corrente (nov/2026) das lâminas; cartas mensais | sim | **parcial** |
| 13 | ARX Investimentos Ltda (grupo BNY) | long only | https://www.arxinvestimentos.com.br/pt/fundos/equities/arx-income-fic-fia.html | outro | No texto do PDF: 'Data base:30/11/2026. Material de Divulgação.' A URL | Apenas o mês corrente (data base 30/11/2026). Sem cartas. | não | **sem_arquivo** |
| 14 | Navi Capital | long only | https://www.navi.com.br/navi-capital/ | WordPress/RSS | No nome do arquivo (relatorionavilo_nov26.pdf = nov/2026; sufixos -1 à | Relatórios mensais de 2023-12 (RelatorioNaviLO_Dez23.pdf; há | não | **parcial** |
| 15 | Perfin (Perfin Equities – estratégia Perfin Foresight) | long only | https://www.perfin.com.br/equities/ | WordPress/RSS | Prefixo numérico do arquivo = mês de referência; pasta /uploads/AAAA/M | Relatórios mensais de 2024-08 (upload 2024-09) até 2026-10;  | não | **parcial** |
| 16 | Atmos Capital | long only | https://www.atmoscapital.com.br/cartas.php | lista HTML | Na página (rótulo do link: 'Carta 33 - 1H25', 'Carta 32 - 2H24', 'Cart | 2010 (Carta 1 - 2Q10) até 1H25 (Carta 33); 34 links (inclui  | não | **ok** |
| 17 | Oceana Investimentos | long bias | https://www.oceanainvestimentos.com.br/carta-de-gestao/ | lista HTML | No nome do arquivo (Carta-de-Gestao-Oceana-Investimentos-2026S1.pdf, - | 2013 (carta 5 anos) e 2014S1 até 2026S1; ~23 cartas, semestr | não | **ok** |
| 18 | Sharp Capital | long only | https://sharpcapital.com.br/relatorios-de-gestao/ | lista HTML | No nome do arquivo (Carta-Sharp-Capital-janeiro-2026.pdf) e na 1ª pági | Cartas anuais de janeiro/2019 (primeira como Sharp Capital)  | não | **parcial** |
| 19 | Absoluto Partners | long only | https://www.absolutopartners.com/documentos | lista HTML | Nome do arquivo tem o ano de referência (Carta-Anual-Absoluto-Partners | Cartas anuais de 2019 (publicada 2020-02) a 2025 (publicada  | não | **ok** |
| 20 | Opportunity (Opportunity Asset / Opportunity Total / Opportunity Lógica) | macro | https://www.opportunity.com.br/Home/Destaques | lista HTML | No parâmetro pub= (data de publicação) e no nome do PDF (CartaGestao_2 | Listado: 2026-02 a 2026-11 (10 cartas mensais). Por padrão d | não | **bloqueado** |
| 21 | AZ Quest Investimentos | long only | https://azquest.com.br/comunicacao-gestor.php | lista HTML | rótulo MM/AAAA na página ao lado de cada título (ex.: 'Carta Mensal -  | 2021 até 2026-10, ~170 PDFs (contagem por ano no nome: 2021: | não | **parcial** |
| 22 | Tarpon Investimentos (Tarpon Gestora de Recursos / Tarpon Public Equities) | long only | https://tarpon.com.br/laminas-e-outros | outro | nem no nome do arquivo nem na página; no texto do PDF ('Patrimônio Líq | sem arquivo histórico: apenas relatório de performance mais  | não | **sem_arquivo** |
| 23 | Tempo Capital Gestão de Recursos | long only | https://tempocapital.com.br/ | outro | só lâmina com mês no nome do arquivo (Lamina_Novembro2026.pdf); texto  | nenhuma carta publicada; só lâmina corrente | não | **sem_arquivo** |
| 24 | Kinea Investimentos (Itaú) — parte de ações | macro | https://www.kinea.com.br/fundos/fundo-acoes-gama/ | WordPress/RSS | no nome do arquivo (ex.: Carta-do-Gestor-Gama-Geral-Sub-I-2026-11.pdf  | Carta do Gama: 2023-06 até 2026-11, ~42 mensais (nomes mudar | não | **ok** |
| 25 | VELT Partners Investimentos (ex-M Square) | long only | https://www.velt.com/funds | JS | campo 'date'/'title' do GraphQL (ex.: 2026-10-30 'Outubro 2026'), nome | material de divulgação mensal de 2013-01 até 2026-10 (166 PD | não | **parcial** |
| 26 | Moat Capital Gestão de Recursos | long only | https://www.moat.com.br/feed/ | WordPress/RSS | slug/título do post (ex.: /4o-trimestre-2024/, /2o-semestre-2025/) + p | cartas trimestrais 1T2015 a 4T2024 e semestrais 1S2025 e 2S2 | não | **ok** |
| 27 | Alaska Asset Management (Alaska Investimentos Ltda.) | long bias | https://www.alaska-asset.com.br/cartas/ | lista HTML | no caminho do arquivo (ex.: /pdf/cartas/Mensais/2026/novembro26.pdf; / | 4T2014 até 2026-11: trimestrais 2014-2015, semestrais 2016-2 | não | **parcial** |
| 28 | Verde Asset Management | macro | https://www.verdeasset.com.br/#/performance | JS | No JSON (ano, mes) e no nome do arquivo: /public/files/rel_gestao/118/ | Verde AM Ações: 2018-06 até 2026-10 (101 relatórios). Fundo  | não | **ok** |
| 29 | Genoa Capital | macro | https://www.genoacapital.com.br/relatorios.html | lista HTML | No nome do arquivo com mês abreviado PT + ano 2 dígitos: docs/CartaMen | Cartas mensais de Jul/2020 a Out/2026 (~76 links; Mai/22 com | não | **ok** |
| 30 | Truxt Investimentos | long bias | https://www.truxt.com.br/fundos/long-bias/ | WordPress/RSS | Só nas lâminas: texto do PDF 'NOVEMBRO - 2026' / 'TRUXT LONG BIAS FIM, | Nenhuma carta pública. Lâminas mensais: a API de mídia lista | não | **sem_arquivo** |
| 31 | Charles River Capital | long only | https://charlesriver.com.br/conteudo/ | WordPress/RSS | Cartas: data na página (rótulo 'Dezembro 2025') e na capa do PDF ('dez | 3 cartas temáticas (2018-12, 2022-12, 2025-12). Relatórios d | não | **parcial** |
| 32 | Organon Capital | long only | https://organoncapital.com.br/cartas/ | lista HTML | No nome do arquivo: Carta_11_1S26.pdf = carta nº 11, 1º semestre de 20 | 11 cartas semestrais: 1S21 (Carta 01) até 1S26 (Carta 11). | não | **ok** |

### Política de coleta e justificativa individual

- **Guepardo Investimentos** — `ok`: Arquivo público completo (118 cartas desde 2005) numa única página HTML, datas no nome do arquivo e na 1ª página do PDF; robots só bloqueia /wp-admin/.
- **Squadra Investimentos** — `ok`: Cartas públicas desde 2009 numa única página, robots permite tudo, sem login. Frequência baixa (1 carta/ano nos anos recentes).
- **Bogari Capital (Bogari Gestão de Investimentos Ltda.)** — `ok`: Arquivo público de 35 cartas com data no rótulo, robots permite (Crawl-delay: 1). Porém o arquivo está parado desde abr/2021 — pouco valor para monitoramento contínuo.
- **HIX Capital (HIX Investimentos Ltda.)** — `ok`: Arquivo público com ~28 cartas semestrais datadas desde 2012 numa página; robots permite. Atenção: links antigos apontam para IP cru.
- **Brasil Capital (BC Gestão de Recursos Ltda.)** — `ok`: 39 cartas trimestrais públicas desde 2017 com data no nome; robots permite tudo; histórico completo acessível via endpoint Ajax Load More sem login.
- **IP Capital Partners (Investidor Profissional Gestão de Recursos Ltda.)** — `ok`: Arquivo público de relatórios de gestão desde 1999 com paginação server-side simples; robots permite; sem login.
- **Dynamo Administração de Recursos Ltda** — `bloqueado`: Arquivo público e completo de PDFs com data no texto, sem login. Porém o robots.txt bloqueia explicitamente todos os crawlers de IA (ClaudeBot, Claude-User, anthropic-ai, GPTBot etc.); só o User-agent genérico '*' é liberado. Se o coletor do projeto for considerado agente de IA, a coleta deve ser evitada; decisão de política precisa ser tomada antes de automatizar. | Revisão de política (t2): robots.txt da Dynamo veta explicitamente agentes de IA (ClaudeBot, Claude-User, anthropic-ai, GPTBot, CCBot...). Os agentes de tese do projeto usam LLM, então tratamos como vetado para leitura automatizada por IA até haver decisão do dono ou autorização da gestora. O curinga User-agent: * libera o resto, então dá para guardar link e metadados com um coletor comum, mas o texto não deve ir para o LLM. O padrao.json atual já raspa essa página: é um risco a decidir na t3.
- **Encore Asset Management** — `parcial`: Sem login e robots permite /midias/; há um endpoint JSON paginável com texto integral das 10 cartas. Mas as cartas escritas pararam em 2022 (nº10), alguns links de PDF estão quebrados (404 / host site.encore.am inexistente / Carta 10 aponta para PDF da Carta 9), e o conteúdo recente é só vídeo mensal no YouTube, com published_at falso nos itens antigos.
- **Real Investor Asset Management Ltda** — `parcial`: Relatórios de gestão mensais públicos, datados no nome e no PDF, robots liberado e sem login; porém o site só expõe o relatório do mês corrente de cada fundo (sem arquivo histórico), então a coleta precisa ser contínua (snapshot mensal).
- **Trígono Capital Ltda** — `ok`: Blog WordPress público com comentários mensais dos gestores em HTML + PDF desde dez/2019 até out/2026, datas no slug, no JSON-LD e no PDF; robots não restringe /resenhas nem /wp-content/uploads; sem login.
- **Constellation Investimentos e Participações** — `parcial`: Relatórios mensais públicos e sem login, robots liberado, mas só o mês corrente fica linkado (sem histórico), o PDF é imagem sem texto (exige OCR) e a gestora não publica cartas discursivas no site — a 'Biblioteca' é só resenha de livros.
- **SPX Capital (SPX Gestão de Recursos Ltda.)** — `parcial`: SPX é principalmente macro; o braço de ações (Falcon long bias, Patriot long only, liderado por Leonardo Linhares segundo o site) só tem lâminas mensais públicas do mês corrente. A carta mensal é distribuída por e-mail mediante cadastro ('ASSINE NOSSA CARTA MENSAL') e a aba 'Relatórios e Cartas' está oculta — não há arquivo público de cartas.
- **ARX Investimentos Ltda (grupo BNY)** — `sem_arquivo`: A ARX não publica cartas de gestão no site; só lâminas mensais ('Material de Divulgação') do mês corrente em URL fixa, e a página de comunicação reúne links de imprensa externa. robots.txt não existe (404).
- **Navi Capital** — `parcial`: Só relatórios mensais de performance (1 página, sem texto de gestão); a seção 'Cartas' existe mas está vazia. Arquivo histórico acessível via API pública do WordPress desde 2023-12; robots não proíbe.
- **Perfin (Perfin Equities – estratégia Perfin Foresight)** — `parcial`: Publica só relatórios mensais de performance (1 página), sem cartas de gestão; histórico desde 2024-08 recuperável pela API pública do WordPress. Robots permite; rodapé proíbe reprodução/redistribuição.
- **Atmos Capital** — `ok`: Arquivo completo de cartas semestrais (33 cartas desde 2010) numa lista HTML estática, sem login. Sem robots.txt (404) e sem termos restritivos encontrados. Datas vêm do rótulo da página (semestre), não do PDF.
- **Oceana Investimentos** — `ok`: Arquivo público completo de cartas de gestão desde 2013 numa única página HTML; datas no nome do arquivo e na 1ª página. Robots não restringe o caminho; sem termos restritivos encontrados.
- **Sharp Capital** — `parcial`: Tecnicamente aberto (8 cartas anuais datadas, robots permite, sem login), mas o aviso legal do rodapé veda cópia/reprodução do conteúdo sem autorização escrita — pelo critério do brief (termos proíbem) fica bloqueado; reavaliar se a política do projeto tratar leitura/indexação interna como permitida. | Revisão de política (t2): restrição de reprodução: o robots permite, mas o aviso legal veda copiar/reproduzir sem autorização. Uso recomendado: ler para indexar, guardar só metadados, hash, link e trecho curto citado; não republicar nem redistribuir o PDF. Para guardar cópia integral, pedir autorização.
- **Absoluto Partners** — `ok`: Cartas anuais públicas 2019-2025 numa lista HTML, com data no PDF/URL; robots permite e não há termos restritivos encontrados. Frequência anual (poucos documentos).
- **Opportunity (Opportunity Asset / Opportunity Total / Opportunity Lógica)** — `bloqueado`: Cartas mensais abertas e bem datadas, robots sem restrição, mas as Notas Legais vedam expressamente 'qualquer tipo de utilização, cópia, reprodução' do material sem autorização. Além disso a carta é da estratégia macro (Opportunity Macro/Total), não do fundo de ações Lógica.
- **AZ Quest Investimentos** — `parcial`: Arquivo público, sem login, com ~170 PDFs datados (rótulo MM/AAAA) desde 2021; porém robots.txt não existe de fato (responde 200 com o texto 'Página não encontrada.'), nomes de arquivo inconsistentes e PDFs recentes em imagem (exige OCR). Carta específica de ações é rara; a carta mensal da casa cobre RV.
- **Tarpon Investimentos (Tarpon Gestora de Recursos / Tarpon Public Equities)** — `sem_arquivo`: A Tarpon não publica cartas no site; há apenas o relatório de performance mensal corrente (1 página, sem comentário de gestão) em URL fixa sobrescrita a cada mês, e a página de Publicações está vazia. Disclaimer proíbe reprodução sem autorização.
- **Tempo Capital Gestão de Recursos** — `sem_arquivo`: Site estático antigo (PHP) com cotas, regulamentos e lâmina; não há cartas nem relatórios de gestão publicados. Cadastro no site só oferece 'informações de cotas diárias'.
- **Kinea Investimentos (Itaú) — parte de ações** — `ok`: Cartas mensais do fundo de ações long only (Kinea Gama) públicas em /wp-content/uploads/ (permitido no robots, exceto *sumario*.pdf), com mês no nome e no PDF, ~42 edições desde 2023-06 descobríveis via wp-json. Kinea é principalmente multimercado/macro (Atlas); a carta macro da casa sai no blog.
- **VELT Partners Investimentos (ex-M Square)** — `parcial`: Só relatórios de performance mensais (material de divulgação) são públicos, com histórico longo e data confiável, mas a página é JS (DatoCMS GraphQL) e as cartas de gestão vão só por e-mail mediante cadastro.
- **Moat Capital Gestão de Recursos** — `ok`: Cartas trimestrais/semestrais públicas desde 2015 (PDF) e 2019 (posts WordPress) com RSS e sitemap, robots permissivo, sem login; data no slug/título e pubDate. Falta só uma página de listagem visível.
- **Alaska Asset Management (Alaska Investimentos Ltda.)** — `parcial`: Página única de cartas com 132 PDFs públicos de 2014 a 2026-11, data no caminho e no PDF, robots permissivo, sem login. Disclaimer restringe reprodução (não a leitura/coleta) — atenção ao uso. | Revisão de política (t2): restrição de reprodução: o robots permite, mas o aviso legal veda copiar/reproduzir sem autorização. Uso recomendado: ler para indexar, guardar só metadados, hash, link e trecho curto citado; não republicar nem redistribuir o PDF. Para guardar cópia integral, pedir autorização.
- **Verde Asset Management** — `ok`: Relatórios de gestão mensais públicos em PDF, com índice JSON completo por fundo (sem login). Sem robots.txt (404) e sem cláusula proibindo coleta. A página é SPA, mas os JSONs são estáticos e podem ser lidos direto.
- **Genoa Capital** — `ok`: Arquivo completo de cartas mensais desde 2020, em PDF numa só página estática, sem login e sem robots.txt. A carta é da casa (majoritariamente macro); o fundo de ações (Arpa, long biased) tem só 3 relatórios semestrais (até 2022) e lâmina mensal.
- **Truxt Investimentos** — `sem_arquivo`: O site não publica cartas de gestão, só lâminas mensais de rentabilidade em PDF e políticas. Robots permite.
- **Charles River Capital** — `parcial`: Só 3 cartas temáticas, espaçadas (2018, 2022, 2025), e o relatório de desempenho mensal mais recente; sem arquivo histórico linkado. Robots e termos não proíbem.
- **Organon Capital** — `ok`: 11 cartas semestrais públicas em uma página, com número e semestre no nome do arquivo, sem login, e robots permite. (O schema não tem 'carta semestral'; usei 'carta trimestral' como o tipo mais próximo.)


## CNPJs (cadastro CVM, 2026-12-04)

Todos os CNPJs abaixo foram confirmados no `registro_fundo_classe.zip` da CVM: a classe existe, está em funcionamento normal e o gestor registrado é a gestora. Os CNPJs lidos no site da gestora estão nos JSONs, com o campo `cnpj_verificado_em`. Quando o site e a CVM diferem, normalmente o site mostra o FIC/feeder e a tabela mostra o master. Exemplo: Trígono, cujo site mostra 29.177.013/0001-12 (FIC), que consta da tabela. **Ainda não verificado:** a relação master/feeder entre as classes, que fica para a t5 via CDA.

| Gestora | CNPJ gestora (CVM) | Classe principal (CVM) | CNPJ classe | ANBIMA | Mandato (site) |
|---|---|---|---|---|---|
| Guepardo Investimentos | 07.078.144/0001-00 | GUEPARDO INSTITUCIONAL MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕE | 14.213.077/0001-54 | Ações Livre | long only |
|  |  | GUEPARDO MASTER FUNDO DE INVESTIMENTO EM AÇÕES | 12.987.189/0001-37 | Ações Livre |  |
|  |  | GUEPARDO FUNDO DE INVESTIMENTO EM COTAS DE FUNDO DE INVESTIMENTO EM AÇ | 06.035.405/0001-41 | Ações Livre |  |
| Squadra Investimentos | 09.267.871/0001-40 | SQUADRA MASTER LONG-BIASED FUNDO DE INVESTIMENTO FINANCEIRO EM ACOES | 09.412.648/0001-40 | Ações Livre | long bias |
|  |  | SQUADRA MASTER LONG-ONLY FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES | 09.288.254/0001-21 | Ações Livre |  |
|  |  | SQUADRA LONG-BIASED FUNDO DE INVESTIMENTO FINANCEIRO EM COTAS DE FUNDO | 09.285.146/0001-03 | Ações Livre |  |
| Bogari Capital (Bogari Gestão de Investimentos Ltda.) | 08.947.719/0001-46 | BOGARI VALUE MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES - RESPON | 15.165.493/0001-97 | Ações Valor/Crescimento | long only |
|  |  | BOGARI VALUE FIC FIF EM AÇÕES - RESPONSABILIDADE LIMITADA | 08.323.402/0001-39 | Ações Valor/Crescimento |  |
| HIX Capital (HIX Investimentos Ltda.) | 14.205.023/0001-47 | HIX CAPITAL MASTER FUNDO DE INVESTIMENTO EM AÇÕES | 28.767.201/0001-38 | Ações Livre | long only |
|  |  | HIX CAPITAL FUNDO DE INVESTIMENTO EM COTAS DE FUNDOS DE INVESTIMENTO E | 07.317.588/0001-50 | Ações Livre |  |
| Brasil Capital (BC Gestão de Recursos Ltda.) | 08.752.088/0001-00 | BRASIL CAPITAL MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES - RESP | 11.176.045/0001-38 | Ações Livre | long only |
|  |  | BRASIL CAPITAL 30 MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES - R | 14.284.684/0001-05 | Ações Valor/Crescimento |  |
|  |  | BRASIL CAPITAL FIC DE FUNDOS DE INVESTIMENTO FINANCEIRO DE AÇÕES - RES | 09.577.036/0001-07 | Ações Livre |  |
| IP Capital Partners (Investidor Profissional Gestão de Recursos Ltda.) | 32.319.907/0001-04 | IP PARTICIPAÇÕES MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES - RE | 11.435.298/0001-89 | Ações Livre | long only |
|  |  | IP VALUE HEDGE MASTER FIF EM AÇÕES - RESPONSABILIDADE LIMITADA | 11.456.177/0001-13 | Ações Livre |  |
|  |  | IP PARTICIPAÇÕES FIC DE FIF EM AÇÕES - RESPONSABILIDADE LIMITADA | 29.544.764/0001-20 | Ações Livre |  |
| Dynamo Administração de Recursos Ltda | 72.116.353/0001-62 | DYNAMO COUGAR FUNDO DE INVESTIMENTO FINANCEIRO | 73.232.530/0001-39 | Ações Livre | long only |
|  |  | DYNAMO COUGAR MASTER FUNDO DE INVESTIMENTO FINANCEIRO | 37.916.879/0001-26 | Ações Livre |  |
| Encore Asset Management | 37.947.185/0001-56 | ENCORE LONG BIAS MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES | 52.188.032/0001-66 | Ações Livre | long bias |
|  |  | ENCORE AÇÕES FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES | 37.487.612/0001-60 | Ações Livre |  |
|  |  | ENCORE LONG BIAS FUNDO DE INVESTIMENTO FINANCEIRO MULTIMERCADO | 37.467.645/0001-49 | Multimercados Livre |  |
| Real Investor Asset Management Ltda | 11.570.951/0001-12 | REAL INVESTOR MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES - RESPO | 36.352.539/0001-57 | Ações Livre | long only |
|  |  | REAL INVESTOR FIC DE FUNDOS DE INVESTIMENTO FINANCEIRO EM AÇÕES - RESP | 10.500.884/0001-05 | Ações Livre |  |
|  |  | REAL INVESTOR MASTER FUNDO DE INVESTIMENTO FINANCEIRO MULTIMERCADO - R | 42.870.882/0001-96 | Multimercados Livre |  |
| Trígono Capital Ltda | 28.925.400/0001-27 | TRÍGONO FLAGSHIP SMALL CAPS MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM | 29.088.425/0001-86 | Ações Small Caps | long only |
|  |  | TRÍGONO FLAGSHIP SMALL CAPS FI FINANCEIRO EM COTAS DE FUNDOS DE INVEST | 29.177.013/0001-12 | Ações Small Caps |  |
|  |  | TRIGONO VERBIER MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES | 42.190.558/0001-27 | Ações Livre |  |
|  |  | TRIGONO DELPHOS INCOME FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES | 29.088.410/0001-18 | Ações Dividendos |  |
| Constellation Investimentos e Participações | 06.182.127/0001-55 | CONSTELLATION MASTER FUNDO DE INVESTIMENTO FINANCEIRO DE AÇÕES | 11.225.860/0001-40 | Ações Livre | long only |
|  |  | CONSTELLATION QUALIFICADO MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM A | 38.386.961/0001-59 | Ações Livre |  |
| SPX Capital (SPX Gestão de Recursos Ltda.) | 12.330.774/0001-60 | SPX FALCON MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES RESPONSABI | 15.831.948/0001-66 | Ações Livre | macro |
|  |  | SPX PATRIOT MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES RESPONSAB | 15.350.712/0001-08 | Ações Livre |  |
|  |  | SPX HORNET EQUITY HEDGE MASTER FIF MULTIMERCADO RESPONSABILIDADE LIMIT | 45.494.480/0001-22 | Multimercados Livre |  |
|  |  | SPX NIMITZ MASTER FUNDO DE INVESTIMENTO FINANCEIRO MULTIMERCADO RESPON | 12.798.221/0001-36 | Multimercados Macro |  |
| ARX Investimentos Ltda (grupo BNY) | 04.408.128/0001-40 | ARX LONG TERM MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES - RESPO | 26.703.040/0001-93 | Ações Livre | long only |
|  |  | ARX INCOME FIC DE FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES - RESPONSA | 03.168.062/0001-03 | Ações Dividendos |  |
|  |  | ARX MACRO MASTER FUNDO DE INVESTIMENTO FINANCEIRO MULTIMERCADO - RESP  | 19.736.757/0001-76 | Multimercados Macro |  |
| Navi Capital | 27.133.825/0001-30 | NAVI INSTITUCIONAL MASTER FIF  - CLASSE DE INVESTIMENTO EM AÇÕES - RES | 32.812.291/0001-09 | Ações Livre | long only |
|  |  | NAVI FENDER MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES | 34.546.288/0001-16 | Ações Livre |  |
|  |  | NAVI LONG SHORT MASTER FIF - CLASSE DE INVESTIMENTO MULT - RESP LIMITA | 32.812.338/0001-34 | Multimercados L/S - Direcional |  |
| Perfin (Perfin Equities – estratégia Perfin Foresight) | 04.232.804/0001-77, 43.020.918/0001-05 | PERFIN FORESIGHT MASTER FIF - CLASSE DE INVESTIMENTO EM AÇÕES - RESP   | 11.952.800/0001-29 | Ações Livre | long only |
|  |  | PERFIN FORESIGHT FIF - CLASSE DE INVESTIMENTO COTAS DE AÇÕES - RESP LI | 09.401.978/0001-30 | Ações Livre |  |
|  |  | PERFIN INFRA EQUITY MASTER FUNDO DE INVESTIMENTO EM AÇÕES | 39.344.972/0001-39 | Ações Livre |  |
| Atmos Capital | 10.957.035/0001-77 | ATMOS MASTER FUNDO DE INVESTIMENTO FINANCEIRO DE AÇÕES | 11.188.572/0001-62 | Ações Livre | long only |
| Oceana Investimentos | 09.326.542/0001-23 | OCEANA LONG BIASED MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES -  | 15.174.615/0001-01 | Ações Livre | long bias |
|  |  | OCEANA VALOR II MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES | 34.617.361/0001-01 | Ações Índice Ativo |  |
|  |  | OCEANA EQUITY HEDGE MASTER FUNDO DE INVESTIMENTO FINANCEIRO MULTIMERCA | 15.612.413/0001-02 | Multimercados L/S - Neutro |  |
|  |  | OCEANA SELECTION MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES - RE | 27.227.810/0001-31 | Ações Livre |  |
| Sharp Capital | 27.957.477/0001-16 | SHARP LONG BIASED MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES | 32.064.571/0001-86 | Ações Livre | long only |
|  |  | SHARP EQUITY VALUE MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES | 13.549.298/0001-35 | Ações Livre |  |
|  |  | SHARP LONG SHORT 3 MASTER II FUNDO DE INVESTIMENTO FINANCEIRO MULTIMER | 52.269.849/0001-69 | Multimercados Livre |  |
| Absoluto Partners | 32.541.657/0001-52 | ABSOLUTO PARTNERS MASTER FUNDO DE INVESTIMENTO FINANCEIRO DE AÇÕES | 34.172.637/0001-87 | Ações Livre | long only |
|  |  | ABSOLUTO PARTNERS FUNDO DE INVESTIMENTO FINANCEIRO EM COTAS DE FUNDOS  | 32.738.755/0001-84 | Ações Livre |  |
| Opportunity (Opportunity Asset / Opportunity Total / Opportunity Lógica) | 01.608.570/0001-21, 33.857.830/0001-99 | OPPORTUNITY LÓGICA P CLASSE DE INVESTIMENTO FINANCEIRO EM AÇÕES - RESP | 28.260.437/0001-83 | Ações Livre | macro |
|  |  | OPP I FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES - RESPONSABILIDADE LIM | 00.083.181/0001-67 | Fechados de Ações |  |
| AZ Quest Investimentos | 04.506.394/0001-05 | AZ QUEST SMALL MID CAPS MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕ | 11.403.884/0001-41 | Ações Livre | long only |
|  |  | AZ QUEST TOP MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES | 13.909.560/0001-05 | Ações Livre |  |
|  |  | AZ QUEST MASTER TOTAL RETURN FUNDO DE INVESTIMENTO FINANCEIRO MULTIMER | 23.686.472/0001-45 | Multimercados L/S - Direcional |  |
| Tarpon Investimentos (Tarpon Gestora de Recursos / Tarpon Public Equities) | 35.098.801/0001-16 | TARPON GT MASTER INSTITUCIONAL FUNDO DE INVESTIMENTO FINANCEIRO | 39.344.744/0001-69 | Ações Livre | long only |
|  |  | TARPON GT FUNDO DE INVESTIMENTO FINANCEIRO EM COTAS DE FUNDOS DE INVES | 22.232.927/0001-90 | Ações Livre |  |
| Tempo Capital Gestão de Recursos | 00.533.944/0001-24 | TEMPO CAPITAL PRINCIPAL FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES RESP | 11.046.362/0001-30 | Ações Livre | long only |
|  |  | TEMPO CAPITAL MANACÁ FIF DA CIC EM AÇÕES RESPONSABILIDADE LIMITADA | 00.906.044/0001-85 | Ações Livre |  |
| Kinea Investimentos (Itaú) — parte de ações | 08.604.187/0001-44, 40.430.971/0001-96 | KINEA GAMA FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES RESPONSABILIDADE  | 35.372.771/0001-94 | Ações Livre | macro |
|  |  | KINEA GAMA FIF DA CLASSE DE INVESTIMENTO EM COTAS EM AÇÕES RESPONSABIL | 35.495.418/0001-00 | Ações Livre |  |
|  |  | KINEA PREV AÇÕES FUNDO DE INVESTIMENTO FINANCEIRO RESPONSABILIDADE LIM | 32.320.002/0001-54 | Previdência Ações Ativo |  |
| VELT Partners Investimentos (ex-M Square) | 23.862.803/0001-50 | VELT MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES | 08.927.452/0001-25 | Ações Livre | long only |
|  |  | VELT FUNDO DE INVESTIMENTO FINANCEIRO EM COTAS DE FUNDOS DE INVESTIMEN | 08.940.189/0001-04 | Ações Livre |  |
| Moat Capital Gestão de Recursos | 18.730.786/0001-68 | MOAT CAPITAL FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES MASTER RESPONSA | 26.491.395/0001-66 | Ações Livre | long only |
|  |  | MOAT CAPITAL EQUITY HEDGE MASTER FIF MULTIMERCADO RESPONSABILIDADE LIM | 24.119.428/0001-16 | Multimercados L/S - Direcional |  |
|  |  | MOAT CAPITAL FUNDO DE INVESTIMENTO FINANCEIRO DA CIC EM AÇÕES RESP LIM | 20.658.576/0001-58 | Ações Livre |  |
| Alaska Asset Management (Alaska Investimentos Ltda.) | 11.752.203/0001-50 | ALASKA BLACK MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES | 12.055.107/0001-16 | Ações Livre | long bias |
|  |  | ALASKA BLACK FUNDO DE INVESTIMENTO FINANCEIRO EM COTAS DE FUNDOS DE IN | 12.987.743/0001-86 | Ações Livre |  |
|  |  | ALASKA INSTITUCIONAL LONG ONLY FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕ | 26.673.556/0001-32 | Ações Livre |  |
| Verde Asset Management | 19.749.539/0001-76 | VERDE EQUITY MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES RESPONSA | 08.680.812/0001-37 | Ações Livre | macro |
|  |  | VERDE MASTER FUNDO DE INVESTIMENTO FINANCEIRO MULTIMERCADO RESPONSABIL | 07.455.507/0001-89 | Multimercados Macro |  |
| Genoa Capital | 34.276.448/0001-54 | GENOA CAPITAL RADAR MASTER FUNDO DE INVESTIMENTO FINANCEIRO MULTIMERCA | 35.828.652/0001-01 | Multimercados Livre | macro |
| Truxt Investimentos | 23.890.968/0001-36 | TRUXT LONG BIAS MASTER FUNDO DE INVESTIMENTO FINANCEIRO EM AÇÕES RESPO | 31.666.635/0001-56 | Ações Livre | long bias |
|  |  | TRUXT LONG SHORT MASTER FUNDO DE INVESTIMENTO FINANCEIRO MULTIMERCADO  | 26.855.094/0001-74 | Multimercados L/S - Direcional |  |
| Charles River Capital | 17.723.993/0001-22 | CHARLES RIVER FUNDO DE INVESTIMENTO FINANCEIRO DE AÇÕES | 14.438.229/0001-17 | Ações Livre | long only |
| Organon Capital | 36.588.627/0001-52 | ORGANON MASTER FUNDO DE INVESTIMENTO FINANCEIRO DE AÇÕES | 38.251.507/0001-90 | Ações Livre | long only |
|  |  | ORGANON FUNDO DE INVESTIMENTO FINANCEIRO EM COTAS DE FUNDOS DE INVESTI | 17.400.251/0001-66 | Ações Livre |  |


## Documentos reais por gestora (≥3 em 29 gestoras)

Todos foram baixados e reconsultados em 2026-12-04, com HTTP 200/206; a Opportunity respondeu 416 ao Range, mas 200 na pesquisa. As URLs da Dynamo **não foram reconsultadas**, em respeito ao robots, e valem as consultas da pesquisa.

**Guepardo Investimentos** (ok, 3 docs)

- 2026-06 — Carta aos Investidores nº 118 – 2º Trimestre de 2026 – O Longo Prazo e a Estatística — <https://www.guepardoinvest.com.br/Carta-118-Carta-aos-Investidores-2T26.pdf> (HTTP 200, data via pdf)
- 2026-03 — Carta aos Investidores nº 117 – 1º Trimestre de 2026 – O 'Rali' do Índice vs. A Geração de Valor Silenciosa — <https://www.guepardoinvest.com.br/Carta-117-Carta-aos-Investidores-1T26.pdf> (HTTP 200, data via pdf)
- 2005-03 — Carta aos Investidores nº 1 – Março de 2005 — <https://www.guepardoinvest.com.br/Carta-1-Carta-aos-Investidores-Mar05.pdf> (HTTP 200, data via pdf)

**Squadra Investimentos** (ok, 3 docs)

- 2026-08-23 — Carta 2026 – 1º semestre — <https://www.squadrainvest.com.br/wp-content/uploads/2026/08/Squadra_Carta_1S26.pdf> (HTTP 200, data via pdf)
- 2025-06 — Carta 2025 – 1º semestre — <https://www.squadrainvest.com.br/wp-content/uploads/2025/08/Squadra_Carta_1S25.pdf> (HTTP 200, data via url)
- 2010-01 — Carta 2009 (enviada jan/2010) — <https://www.squadrainvest.com.br/wp-content/uploads/2022/09/carta-jan2010.pdf> (HTTP 200, data via url)

**Bogari Capital (Bogari Gestão de Investimentos Ltda.)** (ok, 3 docs)

- 2021-04 — Carta Bogari 35 – Saúde (Abr/21) — <http://bogaricapital.com.br/wp-content/uploads/2021/04/Carta-Bogari-35-Sa%C3%BAde.pdf> (HTTP 200, data via pagina)
- 2019-04 — Carta Bogari 34 – Startups, VC e o Mercado de Ações no Brasil (Abr/19) — <http://bogaricapital.com.br/wp-content/uploads/2019/05/Carta-Bogari-34-Startups-e-VC.pdf> (HTTP 200, data via pagina)
- 2008-07 — Carta Bogari 01 – Carta Inicial (Jul/08) — <http://bogaricapital.com.br/wp-content/uploads/2016/09/Carta-Bogari-01-Carta-Inicial.pdf> (HTTP 200, data via pagina)

**HIX Capital (HIX Investimentos Ltda.)** (ok, 3 docs)

- 2026-07 — HIX Capital – Carta aos Investidores 1º Semestre 2026 — <https://hixcapital.com.br/wp-content/uploads/2026/08/HIX-Capital_Carta-aos-Investidores_1o-Semestre-2026.pdf> (HTTP 200, data via pdf)
- 2025-12 — HIX Capital – Carta aos Investidores 2º Semestre 2025 (Dez 2025) — <https://hixcapital.com.br/wp-content/uploads/2026/02/HIX-Capital_Carta-aos-Investidores_2o-Semestre-2025-3.pdf> (HTTP 200, data via url)
- 2012-12 — HIX Capital – Carta aos Investidores Dezembro 2012 — <https://hixcapital.com.br/wp-content/uploads/2021/08/Hix-Capital-Carta-aos-Investidores-Dezembro-2012.pdf> (HTTP 200, data via url)

**Brasil Capital (BC Gestão de Recursos Ltda.)** (ok, 3 docs)

- 2026-09 — Carta 3T26 — <https://brasilcapital.com/wp-content/uploads/2026/10/Carta-BC_3T26.pdf> (HTTP 200, data via pdf)
- 2026-06 — Carta 2T26 — <https://brasilcapital.com/wp-content/uploads/2026/07/Carta-BC_2T26.pdf> (HTTP 200, data via url)
- 2017-03 — Carta 1T17 — <https://brasilcapital.com/wp-content/uploads/2021/11/Carta-BC_1T17.pdf> (HTTP 200, data via url)

**IP Capital Partners (Investidor Profissional Gestão de Recursos Ltda.)** (ok, 3 docs)

- 2026-02 — Relatório de Gestão Fevereiro 2026 – Revolução Barulhenta — <https://ip-capitalpartners.com/wp-content/uploads/2026/02/IP_RG_202602_AI-hi.pdf> (HTTP 200, data via pdf)
- 2025-03 — Relatório de Gestão Março 2025 – Cultura Dopamina — <https://ip-capitalpartners.com/wp-content/uploads/2025/02/IP_RG_202503-Dopamina.pdf> (HTTP 200, data via pagina)
- 1999-03 — Relatório de Gestão 1º Trimestre 1999 (IP Participações) — <https://ip-capitalpartners.com/wp-content/uploads/2021/03/ipp_9903.pdf> (HTTP 200, data via pagina)

**Dynamo Administração de Recursos Ltda** (bloqueado, 3 docs)

- 2026-11-11 — Carta 131 – A Techné do Tempo — <https://www.dynamo.com.br/wp-content/uploads/2026/11/Carta-Dynamo-131.pdf> (HTTP 200, data via pdf)
- 2026-10-30 — Carta 130 – O Tácito do Tempo — <https://www.dynamo.com.br/wp-content/uploads/2026/10/Carta-Dynamo-130.pdf> (HTTP 200, data via pdf)
- 2026-04-06 — Carta 128 – Os Serendipitistas — <https://www.dynamo.com.br/wp-content/uploads/2026/04/Carta-Dynamo-128.pdf> (HTTP 200, data via pdf)

**Encore Asset Management** (parcial, 4 docs)

- 2022-08 — Carta nº9 – Prestação de contas: Primeiro semestre de 2022 — <https://encoresite.blob.core.windows.net/media/2022/08/Encore_carta_09.pdf> (HTTP 200, data via pdf)
- 2023-02 — Carta nº10 – Prestação de contas: Segundo semestre de 2022 (texto integral no content_html; o link de PDF https://encoresite.blob.core.windows.net/media/2023/02/Encore_carta_09.pdf baixa na verdade a Carta 9 — arquivo idêntico, link quebrado) — <https://encore.am/midias/?categoria=cartas&q=&ano=&mes=&sort=published_desc&page=1&lang=br> (HTTP 200, data via url)
- 2026-06-03 — Comentário Mensal – Maio 2026 ('Agro em Risco?'), vídeo do canal oficial Encore Asset Management — <https://www.youtube.com/embed/WvfCObvyqpo> (HTTP 200, data via pagina)
- 2026-04-28 — Comentário Mensal – Março/Abril 2026 (vídeo) — <https://www.youtube.com/embed/AV4sxBNpq2A> (HTTP 200, data via pagina)

**Real Investor Asset Management Ltda** (parcial, 3 docs)

- 2026-11 — Real Investor FIC FIF Ações - RL – Relatório de Gestão · Novembro de 2026 — <https://asset.realinvestor.com.br/funds/2026.11/Relatorio-de-Gestao-Real-Investor-FIC-FIF-Acoes---RL---Nov_26.pdf> (HTTP 200, data via pdf)
- 2026-11 — Real Investor Global BRL FIC – Relatório de Gestão · Novembro de 2026 — <https://asset.realinvestor.com.br/funds/2026.11/Relatorio-de-Gestao-Real-Investor-Global-BRL-FIC---Nov_26.pdf> (HTTP 200, data via pdf)
- 2026-10 — Apresentação Estratégia Ações – Outubro 2026 ('For investors, not speculators') — <https://asset.realinvestor.com.br/funds/2026.10/20261119T080840/Apresentacao-Estrategia-Acoes---10.26.pdf> (HTTP 200, data via pdf)

**Trígono Capital Ltda** (ok, 4 docs)

- 2026-10 — Comentário dos Gestores – Outubro 2026 – Desempenho dos fundos (post publicado 2026-11-06) — <https://trigonocapital.com/wp-content/uploads/2026/11/Comentario-dos-gestores-desempenho-dos-fundos-OUT26.pdf> (HTTP 200, data via pdf)
- 2026-09 — Desempenho dos fundos – Setembro de 2026 (post de 2026-10-05; PDF TRIGONO-_-COMENTARIO-DOS-GESTORES-SETEMBRO-2026.pdf) — <https://trigonocapital.com/resenhas/desempenho-dos-fundos-setembro-de-2026> (HTTP 200, data via url)
- 2020-02 — Resenha mensal fevereiro 2020 – Senhor Mercado estourou a bolha da renda fixa (datePublished 2020-03-11) — <https://trigonocapital.com/resenhas/resenha-mensal-fevereiro-2020-senhor-mercado-estourou-a-bolha-da-renda-fixa> (HTTP 200, data via url)
- 2026-11 — Lâmina Trígono Flagship Small Caps FIC FIA – Novembro de 2026 — <https://trigonocapital.com/wp-content/uploads/2026/12/LAMINA-FLAGSHIP_NOV_2026.pdf> (HTTP 200, data via pdf)

**Constellation Investimentos e Participações** (parcial, 4 docs)

- 2026-10 — Relatório mensal Constellation FIC FIA – Outubro 2026 (PDF-imagem) — <https://constellation.com.br/wp-content/uploads/2026/11/Outubro-2026-–-Constellation-FIC-FIA.pdf> (HTTP 200, data via url)
- 2026-10 — Relatório mensal Constellation Compounders – Outubro 2026 (verificado via HEAD) — <https://constellation.com.br/wp-content/uploads/2026/11/Outubro-2026-–-Constellation-Compounders.pdf> (HTTP 200, data via url)
- 2026-10 — Relatório mensal Constellation 60 FIC FIA – Outubro 2026 (verificado via HEAD) — <https://constellation.com.br/wp-content/uploads/2026/11/Outubro-2026-–-60-FIC-FIA.pdf> (HTTP 200, data via url)
- 2022-11 — Lâmina Constellation FIC FIA 11.2022 (verificado via HEAD) — <https://constellation.com.br/wp-content/uploads/2022/12/Lamina-Constellation-FIC-FIA-11.2022.pdf> (HTTP 200, data via url)

**SPX Capital (SPX Gestão de Recursos Ltda.)** (parcial, 2 docs)

- 2026-11 — Lâmina FALCON SPX RL FIF CIC Ações – novembro/2026 — <https://www.spxcapital.com.br/wp-content/uploads/2020/12/FALCON-SPX-RL-FIF-CIC-ACOES-6.pdf> (HTTP 200, data via pdf)
- 2026-11 — Lâmina SPX PATRIOT RL FIF CIC Ações – novembro/2026 — <https://www.spxcapital.com.br/wp-content/uploads/2020/12/SPX-PATRIOT-RL-FIF-CIC-ACOES-17.pdf> (HTTP 200, data via pdf)

**ARX Investimentos Ltda (grupo BNY)** (sem_arquivo, 3 docs)

- 2026-11-30 — ARX Income FIC FIF Ações – Material de Divulgação (data base 30/11/2026) — <https://www.arxinvestimentos.com.br/content/dam/arxinvestment/documents/funds/equities/arx-income-fic-fia/Material-de-Divulgação.pdf> (HTTP 200, data via pdf)
- 2026-11-30 — ARX Income Previdência Master FIA – Material de Divulgação (data base 30/11/2026) — <https://www.arxinvestimentos.com.br/content/dam/arxinvestment/documents/funds/pension-funds/arx-income-previdência-master-fia/Material-de-Divulgacao.pdf> (HTTP 200, data via pdf)
- 2026-11-30 — ARX Extra FIC FIM (macro, CNPJ 06.041.290/0001-06) – Material de Divulgação (data base 30/11/2026) — <https://www.arxinvestimentos.com.br/content/dam/arxinvestment/documents/funds/macro/arx-extra-fic-fim/Material-de-Divulgação.pdf> (HTTP 200, data via pdf)

**Navi Capital** (parcial, 4 docs)

- 2026-11 — Relatório mensal Navi Institucional (Long Only) – Novembro 2026 — <https://www.navi.com.br/wp-content/uploads/relatorionavilo_nov26.pdf> (HTTP 200, data via pdf)
- 2026-10 — Relatório mensal Navi Long Only – out/26 — <https://www.navi.com.br/wp-content/uploads/relatorionavilo_out26.pdf> (HTTP 200, data via url)
- 2026-09 — Relatório mensal Navi Long Only – set/26 — <https://www.navi.com.br/wp-content/uploads/relatorionavilo_set26-1.pdf> (HTTP 200, data via url)
- 2026-11 — Relatório mensal Navi Long Biased – nov/26 (link na página; HEAD 200) — <https://www.navi.com.br/wp-content/uploads/relatorionavilb_nov26.pdf> (HTTP 200, data via url)

**Perfin (Perfin Equities – estratégia Perfin Foresight)** (parcial, 4 docs)

- 2026-10 — Relatório Mensal Perfin Foresight FIC FIA – Outubro 2026 — <https://www.perfin.com.br/wp-content/uploads/2026/11/10.Relatorio-Mensal-Perfin-Foresight-FIC-FIA.pdf> (HTTP 200, data via pdf)
- 2026-10 — Relatório Mensal Perfin Foresight Institucional FIC FIA – Outubro 2026 — <https://www.perfin.com.br/wp-content/uploads/2026/11/10.Relatorio-Mensal-Perfin-Institucional-FIC-FIA.pdf> (HTTP 200, data via pdf)
- 2026-08 — Relatório Mensal Perfin Foresight FIC FIA – ago/2026 (via API de mídia) — <https://www.perfin.com.br/wp-content/uploads/2026/09/8.Relatorio-Mensal-Perfin-Foresight-FIC-FIA.pdf> (HTTP 200, data via url)
- 2026-03 — Relatório Mensal Perfin Foresight FIC FIA – mar/2026 (via API de mídia) — <https://www.perfin.com.br/wp-content/uploads/2026/04/3.Relatorio-Mensal-Perfin-Foresight-FIC-FIA.pdf> (HTTP 200, data via url)

**Atmos Capital** (ok, 3 docs)

- 2025-06 — Carta 33 - 1H25 ('De um povo heróico o brado retumbante') — <https://www.atmoscapital.com.br/documentos/cartas/Carta-Atmos-33.pdf> (HTTP 200, data via pagina)
- 2024-12 — Carta 32 - 2H24 — <https://www.atmoscapital.com.br/documentos/cartas/Carta-Atmos-32.pdf> (HTTP 200, data via pagina)
- 2010-06 — Carta 1 - 2Q10 (primeira Carta Trimestral Atmos) — <https://www.atmoscapital.com.br/documentos/cartas/Carta-Atmos-01.pdf> (HTTP 200, data via pagina)

**Oceana Investimentos** (ok, 3 docs)

- 2026-06 — Carta de Gestão 1S2026 (publicada em 2026-07) — <https://www.oceanainvestimentos.com.br/mmweb/wp-content/uploads/2026/07/Carta-de-Gestao-Oceana-Investimentos-2026S1.pdf> (HTTP 200, data via pdf)
- 2025-12 — Carta de Gestão 2025 (publicada em 2026-02) — <https://www.oceanainvestimentos.com.br/mmweb/wp-content/uploads/2026/02/Carta-de-Gestao-Oceana-Investimentos-2025.pdf> (HTTP 200, data via pdf)
- 2014-06 — Carta de Gestão 2014S1 — <https://www.oceanainvestimentos.com.br/mmweb/wp-content/uploads/2017/02/Carta-de-Gestao-Oceana-Investimentos-2014S1-1.pdf> (HTTP 200, data via url)

**Sharp Capital** (parcial, 4 docs)

- 2026-01 — Carta Sharp Capital janeiro 2026 (15 anos do Sharp Equity Value) — <https://sharpcapital.com.br/uploads/cartas/Carta-Sharp-Capital-janeiro-2026.pdf> (HTTP 200, data via pdf)
- 2022-01 — Carta Sharp Capital janeiro 2022 — <https://sharpcapital.com.br/uploads/cartas/Carta-Sharp-Capital-janeiro-2022.pdf> (HTTP 200, data via url)
- 2019-01 — Carta Sharp Capital janeiro 2019 ('nossa primeira carta de gestão como Sharp Capital') — <https://sharpcapital.com.br/uploads/cartas/Carta-Sharp-Capital-janeiro-2019.pdf> (HTTP 200, data via pdf)
- 2026-11 — Material informativo Sharp Equity Value Feeder FIC FIA – novembro 2026 — <https://sharpcapital.com.br/uploads/informativos/Sharp-Equity-Value-Feeder-FIC-FIA.pdf> (HTTP 200, data via pdf)

**Absoluto Partners** (ok, 4 docs)

- 2026-03 — Carta Anual 2025 – 'Acionista de referência: o valor estratégico' — <https://www.absolutopartners.com/wp-content/uploads/2026/03/Carta-Anual-Absoluto-Partners-2025.pdf> (HTTP 200, data via pdf)
- 2025-04 — Carta Anual 2024 ('Acionista de Referência e Key Man Risk, Abril/2025', citada na carta 2025) — <https://www.absolutopartners.com/wp-content/uploads/2025/04/Carta-Anual-Absoluto-Partners-2024.pdf> (HTTP 200, data via url)
- 2020-02 — Carta Anual 2019 — <https://www.absolutopartners.com/wp-content/uploads/2020/02/Carta-Anual-Absoluto-Partners.pdf> (HTTP 200, data via url)
- 2026-11 — Lâmina Absoluto Partners FIC FIA I – Novembro 2026 — <https://www.absolutopartners.com/wp-content/uploads/2026/12/Lamina-fundo-Absoluto-Partners-FIC-FIA-I-11-2026.pdf> (HTTP 200, data via pdf)

**Opportunity (Opportunity Asset / Opportunity Total / Opportunity Lógica)** (bloqueado, 4 docs)

- 2026-11 — Carta de Gestão Opportunity Macro – Novembro 2026 — <https://www.opportunity.com.br/content/pdf/carta_gestor/CartaGestao_202611.pdf> (HTTP 200, data via pdf)
- 2026-06 — Carta de Gestão – jun/2026 (HEAD 200) — <https://www.opportunity.com.br/content/pdf/carta_gestor/CartaGestao_202606.pdf> (HTTP 200, data via url)
- 2026-02 — Carta de Gestão – fev/2026 (HEAD 200) — <https://www.opportunity.com.br/content/pdf/carta_gestor/CartaGestao_202602.pdf> (HTTP 200, data via url)
- 2024-01 — Carta de Gestão – jan/2024 (não listada; HEAD 200 por padrão de URL) — <https://www.opportunity.com.br/content/pdf/carta_gestor/CartaGestao_202401.pdf> (HTTP 200, data via url)

**AZ Quest Investimentos** (parcial, 3 docs)

- 2026-10 — Carta Mensal - Outubro 2026 — <https://azquest.com.br/arquivos/carta/AZ%20Quest%20Carta%20Mensal%202026_10.pdf> (HTTP 200, data via pagina)
- 2025-02 — Carta do Gestor | Inteligência Artificial e Renda Variável — <https://azquest.com.br/arquivos/carta/AZ%20QUEST%20CARTA%20DO%20GESTOR%20DE%20RV%20FEVEREIRO2025.pdf> (HTTP 200, data via pagina)
- 2023-03 — Carta Trimestral do Gestor de Renda Variável – Março 2023 — <https://azquest.com.br/arquivos/carta/Carta-Trimestral-do-Gestor-de-Renda-Variavel-Marco2023%20(1).pdf> (HTTP 200, data via pdf)

**Tarpon Investimentos (Tarpon Gestora de Recursos / Tarpon Public Equities)** (sem_arquivo, 3 docs)

- 2026-10 — Material Informativo GT FIC FIA (Relatório de Performance) — <https://tarpon-uploader.s3.us-east-1.amazonaws.com/management_reports/Relat%C3%B3rio+de+Performance+-+Tarpon+GT+FIC+FIA.pdf> (HTTP 200, data via pdf)
- 2026-10 — Material Informativo GT 90 FIC FIA — <https://tarpon-uploader.s3.us-east-1.amazonaws.com/management_reports/Relat%C3%B3rio+de+Performance+-+Tarpon+GT+90+FIC+FIA.pdf> (HTTP 200, data via pdf)
- 2026-10 — Material Informativo Intersection FIC FIA — <https://tarpon-uploader.s3.us-east-1.amazonaws.com/management_reports/Relat%C3%B3rio+de+Performance+-+Tarpon+Intersection+FIC+FIA.pdf> (HTTP 200, data via pdf)

**Tempo Capital Gestão de Recursos** (sem_arquivo, 1 docs)

- 2026-11 — Lâmina TC Manacá FIC FIA — <https://tempocapital.com.br/uploads/Lamina_Novembro2026.pdf> (HTTP 200, data via url)

**Kinea Investimentos (Itaú) — parte de ações** (ok, 4 docs)

- 2026-11 — Carta do Gestor Kinea Gama — Novembro 2026 — <https://www.kinea.com.br/wp-content/uploads/2026/12/Carta-do-Gestor-Gama-Geral-Sub-I-2026-11.pdf> (HTTP 200, data via pdf)
- 2025-06 — Carta do Gestor Kinea Gama — Junho 2025 — <https://www.kinea.com.br/wp-content/uploads/2025/07/Carta-do-Gestor-Gama-Geral-2025-06.pdf> (HTTP 200, data via pdf)
- 2023-06 — Carta do Gestor Kinea Gama — Junho 2023 — <https://www.kinea.com.br/wp-content/uploads/2023/07/Carta-do-Gestor-Gama-2023-06.pdf> (HTTP 200, data via pdf)
- 2026-11 — Carta do Gestor Atlas II ('Um Conto de Natal', capa datada Dezembro 2026) — <https://www.kinea.com.br/wp-content/uploads/2026/12/Carta-do-Gestor-Atlas-II-Geral-Sub-I-2026-11.pdf> (HTTP 200, data via url)

**VELT Partners Investimentos (ex-M Square)** (parcial, 3 docs)

- 2026-10 — Material de Divulgação - VELT FIFC FIA - Outubro 2026 — <https://www.datocms-assets.com/101463/1793814187-material-de-divulgacao-velt-fifc-fia-10-2026.pdf> (HTTP 200, data via pdf)
- 2026-09 — Material de Divulgação - VELT FIFC FIA - Setembro 2026 — <https://www.datocms-assets.com/101463/1791232071-material-de-divulgacao-velt-fifc-fia-09-2026.pdf> (HTTP 200, data via pdf)
- 2013-01 — M Square Ações FIC FIA - Janeiro 2013 — <https://www.datocms-assets.com/101463/1686139043-msquareacoesficfia-jan2013.pdf> (HTTP 200, data via url)

**Moat Capital Gestão de Recursos** (ok, 6 docs)

- 2025-12-31 — 2º Semestre 2025 (carta aos cotistas) — <https://www.moat.com.br/2o-semestre-2025/> (HTTP 200, data via pagina)
- 2025-07-18 — 1º Semestre 2025 (carta aos cotistas) — <https://www.moat.com.br/1o-semestre-2025/> (HTTP 200, data via pagina)
- 2024-12-31 — 4º Trimestre 2024 (carta aos cotistas) — <https://www.moat.com.br/4o-trimestre-2024/> (HTTP 200, data via pagina)
- 2019-03 — 1º Trimestre de 2019 — <https://www.moat.com.br/1o-trimestre-de-2019/> (HTTP 200, data via url)
- 2021-12 — Carta aos investidores 4º trimestre 2021 — <https://www.moat.com.br/cms/wp-content/uploads/2022/01/MOAT-Carta-aos-investidores-4o-trimestre-2021_Final.pdf> (HTTP 200, data via url)
- 2026-11 — Gerencial Moat Capital FIC FIA nov/2026 — <https://www.moat.com.br/cms/wp-content/uploads/2026/12/202611_FIA.pdf> (HTTP 200, data via url)

**Alaska Asset Management (Alaska Investimentos Ltda.)** (parcial, 3 docs)

- 2026-11 — Carta mensal — Novembro 2026 — <https://www.alaska-asset.com.br/pdf/cartas/Mensais/2026/novembro26.pdf> (HTTP 200, data via pdf)
- 2023 — Carta Anual - 2023 — <https://www.alaska-asset.com.br/pdf/cartas/2023/2023.pdf> (HTTP 200, data via pdf)
- 2014-12 — Carta Trimestral — 4º Trimestre de 2014 — <https://www.alaska-asset.com.br/pdf/cartas/2014/trimestre4.pdf> (HTTP 200, data via pdf)

**Verde Asset Management** (ok, 3 docs)

- 2026-10 — VERDE AM AÇÕES FIC FIF AÇÕES RL — Relatório de gestão, Outubro de 2026 — <https://www.verdeasset.com.br/public/files/rel_gestao/118/Acoes-REL-2026_10.pdf> (HTTP 200, data via pdf)
- 2018-06 — Verde AM Ações — relatório 2018-06 (mais antigo do índice) — <https://www.verdeasset.com.br/public/files/rel_gestao/118/Acoes-REL-2018_06.pdf> (HTTP 200, data via url)
- 2026-10 — VERDE FIF CIC MULTIMERCADO RL — Relatório de gestão, Outubro de 2026 — <https://www.verdeasset.com.br/public/files/rel_gestao/158094/Verde-REL-2026_10.pdf> (HTTP 200, data via pdf)

**Genoa Capital** (ok, 4 docs)

- 2026-10 — Carta Mensal — Outubro 2026 — <https://www.genoacapital.com.br/docs/CartaMensalGenoaCapital_Out26.pdf> (HTTP 200, data via pdf)
- 2022-12 — Genoa Capital Arpa FIC FIM — Relatório Semestral de Gestão de Renda Variável (S2 2022) — <https://www.genoacapital.com.br/docs/Relatorio_Semestral_GenoaArpa_S2_2022.pdf> (HTTP 200, data via url)
- 2026-10 — Genoa Capital Arpa FIC FIM — material de divulgação Outubro/2026 (só tabela de rentabilidade) — <https://www.genoacapital.com.br/docs/Material_Divulgacao_Arpa_Out26.pdf> (HTTP 200, data via pdf)
- 2020-08 — Carta Mensal — Agosto 2020 (verificada só com HEAD) — <https://www.genoacapital.com.br/docs/CartaMensalGenoaCapital_Ago20.pdf> (HTTP 200, data via url)

**Truxt Investimentos** (sem_arquivo, 1 docs)

- 2026-11 — TRUXT I LONG BIAS FIC FI MULT — lâmina Novembro 2026 (rentabilidade, sem comentário do gestor) — <https://www.truxt.com.br/wp-content/uploads/2017/11/Truxt-I-Long-Bias-32.pdf> (HTTP 200, data via pdf)

**Charles River Capital** (parcial, 4 docs)

- 2025-12 — Carta Charles River 03 — Gestão ativa da exposição líquida — <https://charlesriver.com.br/wp-content/uploads/Carta-03-Gestao-ativa-da-exposicao-liquida-6.pdf> (HTTP 200, data via pdf)
- 2022-12 — Carta 02 — Gestão de risco na seleção de investimentos (verificada com HEAD) — <http://charlesriver.com.br/wp-content/uploads/Carta-02-Gestao-de-risco-na-selecao-de-investimentos.pdf> (HTTP 200, data via pagina)
- 2018-12 — Carta 01 — Uma síntese de histórico, filosofia, processos... (verificada com HEAD; Last-Modified 10/11/2023) — <http://charlesriver.com.br/wp-content/uploads/Carta-01-Uma-sintese-de-historico-filosofia-processos-performance-acumulada-e-caso-de-investimento.pdf> (HTTP 200, data via pagina)
- 2026-11 — Charles River FIF Ações · Relatório de Desempenho · Novembro 2026 — <https://charlesriver.com.br/wp-content/uploads/relatorios/Relatorio-de-Desempenho-Novembro-2026.pdf> (HTTP 200, data via pdf)

**Organon Capital** (ok, 3 docs)

- 2026-06 — Carta 11 — Mater Dei (1º semestre 2026) — <https://organoncapital.com.br/wp-content/uploads/2026/07/Carta_11_1S26.pdf> (HTTP 200, data via url)
- 2025-12 — Carta 10 — small e mid caps, liquidez e Ourofino Saúde Animal (2º semestre 2025) — <https://organoncapital.com.br/wp-content/uploads/2026/07/Carta_10_2S25.pdf> (HTTP 200, data via pdf)
- 2021-06 — Carta 1 — Princípios e Estratégia de Investimentos (1º semestre 2021) — <https://organoncapital.com.br/wp-content/uploads/2026/07/Carta_01_1S21.pdf> (HTTP 200, data via url)


## Mudanças de equipe e gestão (datas públicas)

Notícia é marcada como notícia e serve só de lead para a t5 (cortes de histórico). Nas demais gestoras, uma busca rápida não achou mudança relevante em 2021–2026. **Isso não prova que não houve**, e a Kinea não foi pesquisada.
| Gestora | Data | Evento | Fonte | Tipo |
|---|---|---|---|---|
| HIX Capital (HIX Investimentos Ltda.) | 2025-06-10 | HIX Capital compra 70% da GeoCapital (investimentos internacionais); Pino Di Segni vira sócio da HIX; Arthur Siqueira segue na gestão da GEO sob supervisão de Rodrigo Heilberg (CIO). Cartas GEO passaram a ser publicadas no site da HIX. | <https://neofeed.com.br/negocios/hix-capital-compra-geocapital-e-entra-em-investimentos-internacionais/> | noticia |
| Brasil Capital (BC Gestão de Recursos Ltda.) | 2025-08-07 | Agregador lista fim do cargo de CIO de André Ribeiro (sócio-fundador) na Brasil Capital Adviser LLC (entidade nos EUA) — NÃO confirmado; outra fonte ainda o lista como sócio da BC Gestão | <https://marketscreener.com/insider/ANDRE-RIBEIRO-A0EDGM> | noticia |
| ARX Investimentos Ltda (grupo BNY) | desconhecida | Paulo Bokel (crédito/RI, ~4 anos na casa) estaria deixando a ARX rumo à Absolute — não afeta o fundo de ações; nota sem data na amostra da busca | <https://bpmoney.com.br/?p=142012> | noticia |
| Atmos Capital | 2022-08-08 | Sócios minoritários David Kaddoum e Gabriel Saavedra (equipe de análise) saem para fundar a TB Capital; Atmos fica com participação minoritária na nova gestora. | <https://www.bloomberglinea.com.br/2022/08/08/socios-da-atmos-saem-para-montar-nova-gestora-tb-capital/> | noticia |
| Sharp Capital | 2019-01 | Primeira carta 'como Sharp Capital' — equipe de ações oriunda da GAP Asset (gestora formada em 2018; agregadores descrevem Sharp como 'previously known as GAP Asset'/ex-sócios GAP). | <https://sharpcapital.com.br/uploads/cartas/Carta-Sharp-Capital-janeiro-2019.pdf> | oficial |
| VELT Partners Investimentos (ex-M Square) | 2026-03-16 | Velt anuncia que deixará de ser exclusivamente gestora de Bolsa e buscará outras estratégias (sócio Mauricio Bittencourt); equipe teria encolhido de ~25 para ~10 pessoas | <https://braziljournal.com/a-bolsa-ficou-pequena-por-isso-a-velt-vai-mudar-de-estrategia> | noticia |
| Alaska Asset Management (Alaska Investimentos Ltda.) | 2021-03-02 | Ney Miyamoto deixa a equipe de gestão/funções executivas da Alaska, segue como sócio e investidor dos fundos | <https://www.seudinheiro.com/2021/bolsa-dolar/ney-miyamoto-alaska-02-03/> | noticia |
| Alaska Asset Management (Alaska Investimentos Ltda.) | 2021-03-03 | idem (InfoMoney) | <https://www.infomoney.com.br/onde-investir/alaska-asset-ney-miyamoto-deixa-funcoes-executivas-mas-segue-como-socio-e-investidor-dos-fundos/> | noticia |
| Verde Asset Management | 2024-04 | Saída de Elmer Ferraz (gestor de ações Brasil) e de dois analistas; Stuhlberger assume interinamente a alocação em ações Brasil | <https://www.infomoney.com.br/onde-investir/verde-ajusta-equipe-e-stuhlberger-assume-interinamente-alocacao-em-acoes-brasil/> | noticia |
| Verde Asset Management | 2025-10-06 | Vinci Compass compra 50,1% da Verde Asset (opção sobre os 49,9% restantes em até 5 anos); Stuhlberger segue como CEO/CIO | <https://www.bloomberglinea.com.br/2025/10/06/vinci-compass-acerta-a-compra-de-501-da-verde-asset-de-luis-stuhlberger/?outputType=amp> | noticia |

## robots.txt e termos (trecho literal, 2026-12-04)

- **Guepardo Investimentos** — robots <https://www.guepardoinvest.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /wp-admin/ ⏎ Allow: /wp-admin/admin-ajax.php` · permite cartas: True · termos: https://www.guepardoinvest.com.br/politica-de-privacidade/ — “não encontrado (política de privacidade LGPD; nenhum trecho sobre reprodução de conteúdo ou coleta automatizada)”
- **Squadra Investimentos** — robots <https://www.squadrainvest.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow:` · permite cartas: True · termos: None — “não encontrado”
- **Bogari Capital (Bogari Gestão de Investimentos Ltda.)** — robots <https://bogaricapital.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Crawl-delay: 1 ⏎ Disallow: /wp-content/plugins/ ⏎ Disallow: /wp-admin/` · permite cartas: True · termos: None — “não encontrado (rodapé só traz disclaimer regulatório: 'Todas as informações contidas no site da BOGARI GESTÃO DE INVESTIMENTOS LTDA têm apenas propósito informativo...')”
- **HIX Capital (HIX Investimentos Ltda.)** — robots <https://hixcapital.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /wp-admin/ ⏎ Allow: /wp-admin/admin-ajax.php ⏎  ⏎ Sitemap: https://hixcapital.com.br/wp-sitemap.xml` · permite cartas: True · termos: https://hixcapital.com.br/index.php/politicas-duplicate-110/ — “não encontrado (página de políticas regulatórias; nada sobre reprodução/coleta)”
- **Brasil Capital (BC Gestão de Recursos Ltda.)** — robots <https://brasilcapital.com/robots.txt> HTTP 200: `# START YOAST BLOCK ⏎ # --------------------------- ⏎ User-agent: * ⏎ Disallow: ⏎  ⏎ Sitemap: https://brasilcapital.com/sitemap_index.xml` · permite cartas: True · termos: http://brasilcapital.com/politica-de-uso-e-privacidade/ — “'As tabelas e demais informações aqui constantes destinam-se exclusivamente aos cotistas e são meramente informativas, não representando oferta, recomendação, sugestão ou análise de investimento.' (nada sobre reprodução/”
- **IP Capital Partners (Investidor Profissional Gestão de Recursos Ltda.)** — robots <https://ip-capitalpartners.com/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /wp-admin/ ⏎ Allow: /wp-admin/admin-ajax.php` · permite cartas: True · termos: https://ip-capitalpartners.com/politica-de-privacidade/ — “não encontrado (política de privacidade/cookies; nada sobre reprodução/coleta de conteúdo). Rodapé: 'Copyright © 2026 - IP Capital Partners - Todos os direitos reservados'”
- **Dynamo Administração de Recursos Ltda** — robots <https://www.dynamo.com.br/robots.txt> HTTP 200: `User-agent: ClaudeBot ⏎ Disallow: / ⏎  ⏎ User-agent: Claude-User ⏎ Disallow: / ⏎ [... GPTBot, CCBot, anthropic-ai, PerplexityBot etc. todos com Disallow: / ...] ⏎ User-agent: * ⏎ Disallow:` · permite cartas: True · termos: https://www.dynamo.com.br/privacidade/ — “não encontrado (página de privacidade trata só de cookies/estatísticas; rodapé: '© Copyright 2026 | Dynamo | Todos os direitos reservados')”
- **Encore Asset Management** — robots <https://encore.am/robots.txt> HTTP 200: `User-agent: * ⏎ Allow: / ⏎  ⏎ # Internal and non-indexable endpoints ⏎ Disallow: /admin/ ⏎ ... ⏎ Disallow: /media-assets/ ⏎ Disallow: /documentos/download/ ⏎ Disallow: /fundo/*/download-retornos/ ⏎ Disallow: /graficos/fundos.csv ⏎  ⏎ # LLM-or` · permite cartas: True · termos: https://encoresite.blob.core.windows.net/media/2022/07/Encore.AM-Politica-de-privacidade-e-seguranca.pdf — “não encontrado (link de política de privacidade no rodapé, não lido; nenhuma página de termos de uso localizada)”
- **Real Investor Asset Management Ltda** — robots <https://www.realinvestor.com.br/robots.txt> HTTP 200: `# * ⏎ User-agent: * ⏎ Allow: / ⏎  ⏎ # Host ⏎ Host: https://www.realinvestor.com.br ⏎  ⏎ # Sitemaps ⏎ Sitemap: https://www.realinvestor.com.br/sitemap.xml` · permite cartas: True · termos: https://www.realinvestor.com.br/politica-privacidade — “não encontrado (política de privacidade baixada, sem cláusula sobre reprodução/coleta; rodapé '© 2025 Real Investor. Todos os direitos reservados')”
- **Trígono Capital Ltda** — robots <https://trigonocapital.com/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /wp-admin/ ⏎ Disallow: /*?*ftags= ⏎ Allow: /wp-admin/admin-ajax.php ⏎  ⏎ Sitemap: https://trigonocapital.com/sitemap_index.xml ⏎  ⏎ User-agent: bingbot ⏎ Crawl-delay: 1` · permite cartas: True · termos: None — “não encontrado (rodapé tem 'Termos de uso e privacidade', mas o link é acionado via JS do tema Divi e o destino não foi resolvido)”
- **Constellation Investimentos e Participações** — robots <https://constellation.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /wp-admin/ ⏎ Allow: /wp-admin/admin-ajax.php ⏎  ⏎ Sitemap: https://constellation.com.br/wp-sitemap.xml` · permite cartas: True · termos: None — “não encontrado”
- **SPX Capital (SPX Gestão de Recursos Ltda.)** — robots <https://www.spxcapital.com.br/robots.txt> HTTP 200: `# START YOAST BLOCK ⏎ User-agent: * ⏎ Disallow: ⏎  ⏎ Sitemap: http://www.spxcapital.com.br/sitemap_index.xml ⏎ # END YOAST BLOCK` · permite cartas: True · termos: https://www.spxcapital.com.br/privacy-policy/ — “não encontrado (política de privacidade baixada; sem cláusula sobre reprodução/coleta)”
- **ARX Investimentos Ltda (grupo BNY)** — robots <https://www.arxinvestimentos.com.br/robots.txt> HTTP 404: `inexistente (HTTP 404, página 'Page not found - ARX Investimentos')` · permite cartas: None · termos: https://www.arxinvestimentos.com.br/pt/politica-de-privacidade.html — “não encontrado (política de privacidade baixada, sem cláusula de reprodução/coleta; rodapé linka termos de uso do BNY: https://www.bnymellon.com/br/pt/termos-de-uso.html — não baixado)”
- **Navi Capital** — robots <https://www.navi.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /wp-admin/ ⏎ Allow: /wp-admin/admin-ajax.php ⏎  ⏎ Sitemap: https://www.navi.com.br/sitemap_index.xml` · permite cartas: True · termos: None — “não encontrado (nenhuma página de termos/aviso legal com cláusula de reprodução nas páginas baixadas)”
- **Perfin (Perfin Equities – estratégia Perfin Foresight)** — robots <https://www.perfin.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /wp-admin/ ⏎ Allow: /wp-admin/admin-ajax.php ⏎  ⏎ Sitemap: https://www.perfin.com.br/sitemap_index.xml` · permite cartas: True · termos: https://www.perfin.com.br/privacidade-e-protecao-de-dados/ — “Rodapé do site: 'Este material não pode ser reproduzido ou redistribuído para qualquer pessoa, no todo ou em parte, qualquer que seja o propósito, sem o prévio consentimento por escrito das Gestoras.' (restringe redistri”
- **Atmos Capital** — robots <https://www.atmoscapital.com.br/robots.txt> HTTP 404: `(404 Not Found — sem robots.txt; nenhuma restrição declarada)` · permite cartas: None · termos: None — “não encontrado”
- **Oceana Investimentos** — robots <https://www.oceanainvestimentos.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /administrator/ ⏎ Disallow: /bin/ ⏎ Disallow: /cache/ ⏎ ... Disallow: /templates/ ⏎ Disallow: /tmp/  (robots padrão de Joomla; não cita /mmweb/ nem /carta-de-gestao/)` · permite cartas: True · termos: None — “não encontrado”
- **Sharp Capital** — robots <https://sharpcapital.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /wp-admin/ ⏎ Allow: /wp-admin/admin-ajax.php ⏎  ⏎ Sitemap: https://sharpcapital.com.br/wp-sitemap.xml ⏎  ⏎ User-agent: * ⏎ Disallow: /wp-content/uploads/wpo/wpo-plugins-tables-list.json` · permite cartas: True · termos: https://sharpcapital.com.br/ — “Rodapé: 'O conteúdo deste website não pode ser copiado, reproduzido, publicado, retransmitido ou distribuído, no todo ou em parte, por qualquer meio e modo, sem a prévia e expressa autorização, por escrito, da Sharp Capi”
- **Absoluto Partners** — robots <https://www.absolutopartners.com/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /wp-admin/ ⏎ Allow: /wp-admin/admin-ajax.php ⏎  ⏎ Sitemap: https://www.absolutopartners.com/wp-sitemap.xml` · permite cartas: True · termos: None — “não encontrado (só 'Aviso de Privacidade' em PDF, sobre dados pessoais; não lido)”
- **Opportunity (Opportunity Asset / Opportunity Total / Opportunity Lógica)** — robots <https://www.opportunity.com.br/robots.txt> HTTP 200: `User-agent: * ⏎  ⏎ Sitemap: https://www.opportunity.com.br/sitemap.xml ⏎ Sitemap: https://www.opportunity.com.br/sitemap-mobile.xml` · permite cartas: True · termos: https://www.opportunity.com.br/Legais/Notas — “'São expressamente vedados, sob pena da lei, qualquer tipo de utilização, cópia, reprodução, modificação, distribuição, publicação integral ou parcial, comercial ou não do material disponível neste website, salvo com a p”
- **AZ Quest Investimentos** — robots <https://azquest.com.br/robots.txt> HTTP 200: `Página não encontrada.` · permite cartas: None · termos: https://azquest.com.br/arquivos/documento/Pol%C3%ADtica-de-Privacidade.pdf — “não encontrado (política de privacidade trata só de LGPD/dados pessoais; rodapé: 'Copyrights © 2015 All Rights Reserved by AZ Quest.')”
- **Tarpon Investimentos (Tarpon Gestora de Recursos / Tarpon Public Equities)** — robots <https://tarpon.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: ⏎  ⏎ Sitemap: https://tarpon.com.br/sitemap_index.xml` · permite cartas: True · termos: https://tarpon.com.br/disclaimer — “As informações presentes nesse website não devem ser reproduzidas, copiadas ou distribuídas, no todo ou em parte, sem a prévia autorização da Tarpon.”
- **Tempo Capital Gestão de Recursos** — robots <https://tempocapital.com.br/robots.txt> HTTP 404: `(404 — inexistente)` · permite cartas: None · termos: None — “não encontrado (rodapé: '© 2014 - Tempo Capital - Todos os direitos reservados')”
- **Kinea Investimentos (Itaú) — parte de ações** — robots <https://www.kinea.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /wp-admin/ ⏎ ... ⏎ Disallow: /pdf/ ⏎ ... ⏎ Disallow: /documentos-restritos/ ⏎ ... ⏎ Disallow: /wp-content/uploads/*sumario*.pdf ⏎ Allow: /wp-admin/admin-ajax.php` · permite cartas: True · termos: https://www.itau.com.br/termos-de-uso — “não verificado (link do rodapé para termos do Itaú retornou 403 ao curl)”
- **VELT Partners Investimentos (ex-M Square)** — robots <https://www.velt.com/robots.txt> HTTP 200: `# START nuxt-robots (indexable) ⏎ User-agent: * ⏎ Disallow:  ⏎  ⏎ # END nuxt-robots` · permite cartas: True · termos: https://www.velt.com/privacy-policy — “não encontrado (política de privacidade só trata de dados pessoais/Google Analytics/Vimeo; rodapé: 'A VELT Partners Investimentos Ltda. não se responsabiliza por erros ou omissões no conteúdo das informações divulgadas.'”
- **Moat Capital Gestão de Recursos** — robots <https://www.moat.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /cms/wp-admin/ ⏎ Allow: /cms/wp-admin/admin-ajax.php ⏎  ⏎ Sitemap: https://www.moat.com.br/wp-sitemap.xml` · permite cartas: True · termos: None — “não encontrado”
- **Alaska Asset Management (Alaska Investimentos Ltda.)** — robots <https://www.alaska-asset.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /wp-admin/ ⏎ Allow: /wp-admin/admin-ajax.php ⏎  ⏎ Sitemap: https://www.alaska-asset.com.br/sitemap.xml ⏎ Sitemap: https://www.alaska-asset.com.br/sitemap.rss` · permite cartas: True · termos: https://www.alaska-asset.com.br/cartas/ — “Os materiais, imagens e dados aqui expostos não podem não ser reproduzidos integralmente ou parcialmente sem o consentimento e autorização prévios da ALASKA.”
- **Verde Asset Management** — robots <https://www.verdeasset.com.br/robots.txt> HTTP 404: `(404 — sem robots.txt)` · permite cartas: None · termos: https://www.verdeasset.com.br/tpl/verde_footer.html — “Modal 'Política de uso': "As informações contidas neste site são de caráter exclusivamente informativo e não constituem qualquer tipo de aconselhamento de investimentos..." Nenhuma cláusula sobre reprodução/coleta encont”
- **Genoa Capital** — robots <https://www.genoacapital.com.br/robots.txt> HTTP 404: `(404 — sem robots.txt)` · permite cartas: None · termos: https://www.genoacapital.com.br/docs/Politica_Protecao_Dados.pdf — “não encontrado (só há link 'Política de Privacidade de Dados' em PDF; não há termos de uso com cláusula de reprodução/coleta)”
- **Truxt Investimentos** — robots <https://www.truxt.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /wp-admin/ ⏎ Allow: /wp-admin/admin-ajax.php ⏎  ⏎ Sitemap: https://www.truxt.com.br/wp-sitemap.xml` · permite cartas: True · termos: https://www.truxt.com.br/politica-de-privacidade/ — “não encontrado (a política de privacidade não tem cláusula sobre reprodução/coleta)”
- **Charles River Capital** — robots <https://charlesriver.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /wp-admin/ ⏎ Allow: /wp-admin/admin-ajax.php ⏎  ⏎ Sitemap: https://charlesriver.com.br/sitemap_index.xml` · permite cartas: True · termos: https://charlesriver.com.br/termos-e-condicoes/ — “"O conteúdo deste website tem o único propósito de divulgar informações, não devendo ser considerado como consultoria ou oferta...". Nenhuma cláusula sobre reprodução/coleta encontrada.”
- **Organon Capital** — robots <https://organoncapital.com.br/robots.txt> HTTP 200: `User-agent: * ⏎ Disallow: /wp-admin/ ⏎ Allow: /wp-admin/admin-ajax.php ⏎  ⏎ Sitemap: https://organoncapital.com.br/wp-sitemap.xml` · permite cartas: True · termos: https://organoncapital.com.br/politica-de-privacidade/ — “não encontrado (a política de privacidade é o texto-modelo do WordPress, 'Texto sugerido: O endereço do nosso site é: https://homologacao...'; sem cláusula sobre reprodução/coleta)”

## Comparativo: agregadores × fontes originais

| Agregador | Robots/termos (2026-12-04) | O que traz | O que falta / erros vistos | Uso permitido aqui |
|---|---|---|---|---|
| [Quem Tem Boca Investe](https://quemtembocainveste.com.br/gestoras) | robots `Allow: /` com `Disallow: /api/*`. Os [termos](https://quemtembocainveste.com.br/termos-uso) proíbem automação de coleta ou scraping massivo e dizem que "Cartas originais pertencem às respectivas gestoras" | 286 gestoras, 42 com cartas; resumo por IA, ativos citados, mês de referência e data de publicação, com link para o PDF original (não hospeda o PDF) | Histórico curto: a Verde só aparece desde 2026-04, contra 2018-06 no original. Não cobre Bogari, Trígono, SPX nem Perfin Equities. **Erro concreto:** as cartas 9 e 10 da Organon apontam para `.../2026/02/Oceanpact.pdf` e `Ourofino.pdf` (HTTP 404), e uma delas tem data impossível ("Carta de Dezembro 2025 · publicada em 01 de set de 2025"). Na Genoa, a data de publicação é anterior ao Last-Modified oficial | descoberta manual |
| [Endurion](https://endurion.com.br/) | robots com `Content-Signal: ai-train=no, use=reference`; regra gerenciada da Cloudflare com `Disallow: /` para ClaudeBot, GPTBot e outros. O histórico é pago (Premium) | Diz organizar cartas por gestora e período, com link oficial e "Análise Endurion" por IA; o sitemap lista 19 gestoras | A API respondeu 404 em 2026-12-04, sem nenhuma carta carregada, então não foi possível comparar | descoberta manual (nada automatizado) |
| [Ledge](https://ledge.com.br/) | Os termos proíbem "extrair dados de forma automatizada sem autorização" | Carteira B3, proventos, fatos relevantes CVM | **Não tem cartas de gestoras** (0 ocorrências de "carta" em `llms-full.txt`) | nada. Ressalva: o domínio foi achado testando endereços, e o "Ledge" da issue pode ser outro serviço |
| [Plutocrata](https://www.plutocrata.com.br/) | Os termos proíbem "acessos automatizados em massa (robôs, raspagem de dados)" | Arena de IAs; a seção "Baleias" mostra carteiras a partir do CDA da CVM | **Não tem cartas.** As carteiras vêm do mesmo CDA que o radar já lê direto da CVM | nada |

**Conclusão:** nenhum agregador substitui o original.
- O que eles acrescentam é resumo por IA, que não é evidência, e descoberta de gestoras.
- Faltam a eles histórico de 3 a 5 anos, o PDF em si (hash e página do trecho) e confiabilidade de data e link.
- Para teses atribuídas, a evidência deve sempre vir do PDF original da gestora.

## Gestoras novas para a próxima rodada (só descoberta, não verificadas)

Descobertas no Quem Tem Boca Investe, com contagem e data segundo o próprio agregador:
- Mantaro Capital: 23 cartas, última dez/2026;
- STK Capital;
- Versa Asset;
- Dahlia Capital;
- Vinci Compass;
- Indie Capital;
- Norte Asset;
- Neo Investimentos (multimercado).

Descoberta no sitemap do Endurion: Gávea.

Nenhuma foi checada no site oficial. Ficam como fila para a t4 ou para uma t2 seguinte.

## Ranking Moody's Local (pista, não veredito)

A Real Investor divulgou no próprio site, em post de 28/08/2026, que "figura entre as dez gestoras do MQ Ranking da Moody's Local Brasil na categoria Ações Exterior", com janela de 36 meses até jun/2026 (ver `real-investor` no JSON). É informação de marketing da própria gestora. Serve de pista para o ranking da t5, que deve recalcular a partir do INF_DIARIO.

## Lacunas declaradas

- Guepardo Investimentos: HEAD (curl -I) nos PDFs retorna 404; GET retorna 200 application/pdf — coletor deve usar GET.
- Guepardo Investimentos: /feed/ redireciona para a home: sem RSS.
- Guepardo Investimentos: CNPJ da gestora não visto no site.
- Guepardo Investimentos: Busca por mudanças de equipe (WebSearch) não encontrou saída de sócio/troca de gestor; Octávio Magalhães segue como fundador/CIO segundo agregadores.
- Squadra Investimentos: Site tem 'Área Restrita'; cartas do 2º semestre/anuais recentes (pós-2019) não aparecem na lista pública — podem estar restritas (não verificado).
- Squadra Investimentos: PDFs recentes são criptografados (AES, sem senha de abertura): pypdf precisa do pacote cryptography.
- Squadra Investimentos: /cartas/feed/ é feed de comentários vazio: sem RSS útil.
- Squadra Investimentos: CNPJs não vistos nas páginas dos fundos.
- Squadra Investimentos: WebSearch não encontrou saída de sócio.
- Bogari Capital (Bogari Gestão de Investimentos Ltda.): Sem cartas novas desde Abr/2021 — não sei se a gestora passou a distribuir só por e-mail.
- Bogari Capital (Bogari Gestão de Investimentos Ltda.): Links da página usam http:// (sem https).
- Bogari Capital (Bogari Gestão de Investimentos Ltda.): Página 'Comunicados' não aberta.
- Bogari Capital (Bogari Gestão de Investimentos Ltda.): CNPJs não vistos no site.
- Bogari Capital (Bogari Gestão de Investimentos Ltda.): WebSearch não encontrou mudança de equipe.
- HIX Capital (HIX Investimentos Ltda.): Cartas até 1S24 estão linkadas como http://54.226.246.61/wp-content/... — esse host deu timeout (30 s); trocar o host por https://hixcapital.com.br funcionou (testado com Dezembro-2012, 200). Coletor deve reescrever o host.
- HIX Capital (HIX Investimentos Ltda.): Datas no rótulo são 'Jun/Dez' (fim do semestre); PDF real sai ~1 mês depois (ex.: 1S26 datado 'Julho de 2026').
- HIX Capital (HIX Investimentos Ltda.): /index.php/feed/ existe mas não lista as cartas (só a página Home).
- HIX Capital (HIX Investimentos Ltda.): CNPJ do HIX FIA não visto no site.
- HIX Capital (HIX Investimentos Ltda.): Data da notícia GeoCapital vem do resumo da busca (NeoFeed), página não baixada.
- Brasil Capital (BC Gestão de Recursos Ltda.): Páginas individuais /cartas/<slug>/ redirecionam para a home; só os PDFs são acessíveis.
- Brasil Capital (BC Gestão de Recursos Ltda.): /feed/ redireciona para a home; WP REST /wp-json/wp/v2/cartas = 404 (rest_no_route).
- Brasil Capital (BC Gestão de Recursos Ltda.): CNPJs não vistos no site.
- Brasil Capital (BC Gestão de Recursos Ltda.): Saída de André Ribeiro não confirmada (apenas agregador; página não baixada).
- IP Capital Partners (Investidor Profissional Gestão de Recursos Ltda.): /feed/ = 404: sem RSS.
- IP Capital Partners (Investidor Profissional Gestão de Recursos Ltda.): Informe Mensal oferecido por newsletter (formulário); não verifiquei se há arquivo público de informes mensais.
- IP Capital Partners (Investidor Profissional Gestão de Recursos Ltda.): Nº exato de relatórios não contado (estimado ~90 por 24 páginas x ~4).
- IP Capital Partners (Investidor Profissional Gestão de Recursos Ltda.): CNPJ da gestora não visto no site; CNPJ 29.544.764/0001-20 aparece na seção de dados bancários da página do IP Participações FIC FIA RL.
- IP Capital Partners (Investidor Profissional Gestão de Recursos Ltda.): Mandato do IP Value Hedge não verificado.
- IP Capital Partners (Investidor Profissional Gestão de Recursos Ltda.): WebSearch não encontrou saída de sócio.
- Dynamo Administração de Recursos Ltda: CNPJ da gestora e do Dynamo Cougar (feeder) não vistos no site; só o CNPJ do Master (37.916.879/0001-26) aparece na página do fundo
- Dynamo Administração de Recursos Ltda: Datas das cartas antigas (hash em /2021/08/) não verificadas
- Dynamo Administração de Recursos Ltda: Mudanças de equipe não pesquisadas a fundo; nenhuma encontrada no site
- Dynamo Administração de Recursos Ltda: Nenhum canal de vídeo/podcast oficial encontrado no HTML
- Encore Asset Management: CNPJ da gestora e dos fundos não aparece nos dados da home (páginas /fundo/<slug>/ redirecionam para /#fundos)
- Encore Asset Management: Política de privacidade (PDF) não lida
- Encore Asset Management: Mudanças de equipe não pesquisadas a fundo
- Encore Asset Management: /documentos/download/ (inclui apresentação institucional) é Disallow no robots — não baixado
- Encore Asset Management: Comentários mensais jun–nov/2026 não encontrados no site em 2026-12-04
- Real Investor Asset Management Ltda: CNPJ da gestora não visto no site
- Real Investor Asset Management Ltda: Histórico de relatórios anteriores não exposto; não tentei adivinhar URLs de meses anteriores
- Real Investor Asset Management Ltda: Mudanças de equipe não pesquisadas a fundo
- Real Investor Asset Management Ltda: Canal YouTube linkado no rodapé mas não baixado/verificado
- Trígono Capital Ltda: Feeds RSS (/feed e /resenhas/feed) deram timeout (30–45 s) no curl — não verificados
- Trígono Capital Ltda: Links de YouTube/Spotify extraídos das páginas /podcast e /lives, não baixados
- Trígono Capital Ltda: CNPJ da gestora não visto
- Trígono Capital Ltda: Mudanças de equipe não pesquisadas a fundo
- Constellation Investimentos e Participações: Não enumerei a API WordPress (/wp-json/wp/v2/media) para achar relatórios antigos — possível, mas não feito
- Constellation Investimentos e Participações: PDF do relatório sem camada de texto: conteúdo/data interna não verificados
- Constellation Investimentos e Participações: Formulário de referência menciona 'após baixa da Aster' (arquivo 2026/08) — não lido; possível mudança societária a checar
- Constellation Investimentos e Participações: CNPJ da gestora não visto
- Constellation Investimentos e Participações: Termos de uso não localizados
- SPX Capital (SPX Gestão de Recursos Ltda.): Só 2 documentos datados (lâminas nov/2026); não há 3º documento público de carta/relatório
- SPX Capital (SPX Gestão de Recursos Ltda.): Carta mensal só por cadastro de e-mail — não assinada (regra: não contornar cadastro)
- SPX Capital (SPX Gestão de Recursos Ltda.): CNPJs não vistos nas páginas lidas
- SPX Capital (SPX Gestão de Recursos Ltda.): Episódios de podcast/YouTube linkados, não verificados individualmente
- SPX Capital (SPX Gestão de Recursos Ltda.): Mudanças de equipe não pesquisadas
- ARX Investimentos Ltda (grupo BNY): Termos de uso do BNY não lidos
- ARX Investimentos Ltda (grupo BNY): CNPJ da gestora não visto no site (busca mostra 04.408.128/0001-40 em agregadores, não verificado no site oficial)
- ARX Investimentos Ltda (grupo BNY): Nota do BP Money não aberta (data não confirmada)
- ARX Investimentos Ltda (grupo BNY): Sem canal de vídeo/podcast oficial no site
- Navi Capital: Não há cartas de gestão publicadas (página Cartas vazia em 2026-12-04); pode haver cartas só para cotistas.
- Navi Capital: CNPJ da gestora não aparece no site.
- Navi Capital: Relatório mensal tem só números, sem comentário qualitativo extenso.
- Navi Capital: Busca de mudanças de equipe 2025-2026 sem resultado (busca única).
- Perfin (Perfin Equities – estratégia Perfin Foresight): Nenhuma carta de gestão pública encontrada; só relatórios mensais numéricos.
- Perfin (Perfin Equities – estratégia Perfin Foresight): CNPJ dos fundos Foresight não aparece no relatório (pypdf não achou 'CNPJ').
- Perfin (Perfin Equities – estratégia Perfin Foresight): Mudanças de equipe 2025-2026: busca única sem resultado.
- Atmos Capital: robots.txt inexistente (404) — permissão não declarada.
- Atmos Capital: Data exata de publicação das cartas não disponível; só o semestre de referência.
- Atmos Capital: Relatório mensal (relatorio_mensal.php) aparenta ser preenchido por JS; não renderizado.
- Atmos Capital: Última carta publicada é 1H25; 2H25 ausente em 2026-12 (atraso ou descontinuação — não verificado).
- Oceana Investimentos: CNPJ de gestora/fundos não visto no site.
- Oceana Investimentos: Mudanças de equipe 2025-2026: busca única sem resultado; possível saída antiga do fundador Rodrigo Santos não datada/confirmada.
- Oceana Investimentos: Não verifiquei se há relatórios mensais por fundo (páginas individuais dos fundos não baixadas).
- Sharp Capital: Cartas são anuais (só janeiro); se há cartas intermediárias só para cotistas, não visível.
- Sharp Capital: CNPJ da gestora não visto no site oficial.
- Sharp Capital: Páginas Long Biased/Long Short não baixadas.
- Sharp Capital: Sem notícias de mudança de equipe 2025-2026 (busca única).
- Absoluto Partners: CNPJ da gestora não visto no site.
- Absoluto Partners: Termos de uso não encontrados.
- Absoluto Partners: Mudanças de equipe 2025-2026: busca única sem resultado.
- Opportunity (Opportunity Asset / Opportunity Total / Opportunity Lógica): Não há carta específica do fundo de ações Lógica; a carta mensal é macro (pode mencionar bolsa).
- Opportunity (Opportunity Asset / Opportunity Total / Opportunity Lógica): Início exato do arquivo de cartas não determinado (2024-01 existe, 2020-01 não).
- Opportunity (Opportunity Asset / Opportunity Total / Opportunity Lógica): CNPJ do rodapé não identifica qual entidade do grupo é.
- Opportunity (Opportunity Asset / Opportunity Total / Opportunity Lógica): Mudanças de gestor do Lógica 2025-2026: busca única sem resultado.
- Opportunity (Opportunity Asset / Opportunity Total / Opportunity Lógica): Transcrição de YouTube 'auto' presumida (legendas automáticas), não verificada.
- AZ Quest Investimentos: robots.txt ausente (200 com corpo 'Página não encontrada.') — permissão de coleta indeterminada
- AZ Quest Investimentos: CNPJ da gestora não visto no site
- AZ Quest Investimentos: Não encontrei notícia de troca de gestor de ações em 2025-2026 (busca web rápida); não verificado no Formulário de Referência
- AZ Quest Investimentos: Filtros ?filtro=AAAA não retornaram lista via curl (podem depender de JS); cartas anteriores a 2021 não verificadas
- AZ Quest Investimentos: Texto dos PDFs recentes não extraível (imagem) — data do PDF não confirmada além do rótulo da página/nome
- Tarpon Investimentos (Tarpon Gestora de Recursos / Tarpon Public Equities): tarponinvest.com.br (domínio antigo) deu timeout; site atual é tarpon.com.br
- Tarpon Investimentos (Tarpon Gestora de Recursos / Tarpon Public Equities): Sem cartas: histórico só seria possível capturando o relatório mensalmente (URL fixa)
- Tarpon Investimentos (Tarpon Gestora de Recursos / Tarpon Public Equities): Os 3 exemplos são da mesma data (2026-10), não 3 meses distintos
- Tarpon Investimentos (Tarpon Gestora de Recursos / Tarpon Public Equities): Não encontrei notícias de mudança de sócios em 2025-2026 (busca rápida); saídas de sócios em 2019 citadas em seudinheiro.com não verificadas por curl
- Tarpon Investimentos (Tarpon Gestora de Recursos / Tarpon Public Equities): CNPJ da gestora não exibido no site
- Tempo Capital Gestão de Recursos: Menos de 3 documentos datados: não há arquivo
- Tempo Capital Gestão de Recursos: CNPJs não exibidos no site; texto da lâmina não extraível (imagem)
- Tempo Capital Gestão de Recursos: Nomes do(s) gestor(es) não aparecem no site; diretor de gestão citado só em agregador (não verificado)
- Tempo Capital Gestão de Recursos: Sem robots.txt
- Kinea Investimentos (Itaú) — parte de ações: Não existe hoje no site um fundo chamado 'Kinea Ações'; o fundo de ações ativo é o Kinea Gama (gestor Rafael, na Kinea desde 2019 segundo a página do fundo)
- Kinea Investimentos (Itaú) — parte de ações: Robots proíbe /pdf/ e /comunicado/ — não usar esses caminhos
- Kinea Investimentos (Itaú) — parte de ações: Paginação do blog é JS (admin-ajax); profundidade da carta macro não medida
- Kinea Investimentos (Itaú) — parte de ações: Termos de uso (itau.com.br) bloqueados ao curl (403)
- Kinea Investimentos (Itaú) — parte de ações: Não pesquisei mudanças de equipe da Kinea
- VELT Partners Investimentos (ex-M Square): Cartas aos cotistas não públicas (só por e-mail com cadastro de nome/empresa/e-mail)
- VELT Partners Investimentos (ex-M Square): velt.com sem www deu timeout/reset; usar https://www.velt.com
- VELT Partners Investimentos (ex-M Square): CNPJs não exibidos no site nem extraídos do PDF
- VELT Partners Investimentos (ex-M Square): Detalhe de equipe (25→10) é da notícia, não verificado em fonte oficial
- VELT Partners Investimentos (ex-M Square): Coleta exige reproduzir a consulta GraphQL do DatoCMS (token público embutido no front) ou Playwright
- Moat Capital Gestão de Recursos: Carta 1S2026 não encontrada (último post de carta: 2S2025, 31/12/2025)
- Moat Capital Gestão de Recursos: Algumas cartas 2022 só em .docx no media
- Moat Capital Gestão de Recursos: Não encontrei notícia de saída de sócios (Luiz Aranha, Cassio Bruno) — busca rápida
- Moat Capital Gestão de Recursos: /news/ é clipping de imprensa (lead, não carta)
- Moat Capital Gestão de Recursos: CNPJ da gestora não visto no site
- Alaska Asset Management (Alaska Investimentos Ltda.): Não li o Termo de Uso de Marca da seção Compliance
- Alaska Asset Management (Alaska Investimentos Ltda.): CNPJ da gestora não visto no site
- Alaska Asset Management (Alaska Investimentos Ltda.): Mandato 'long bias' do Alaska Black é inferência (site diz 'fundo de ações' com min. 67% em ações + juros/moedas/índices)
- Alaska Asset Management (Alaska Investimentos Ltda.): Não encontrei notícia de saída de Henrique Bredda ou Luiz Alves Paes de Barros (busca rápida)
- Verde Asset Management: CNPJ da gestora não aparece no site (a página de transparência carrega o cnpj_gestor por fundo via JSON, mas não baixei esse JSON)
- Verde Asset Management: Notícias citadas vieram do WebSearch; não abri as matérias
- Verde Asset Management: O site não diz 'long only' com essas palavras; classificação baseada em 'Ações Brasil' + benchmark Ibovespa
- Genoa Capital: CNPJ da gestora não verificado (o site só linka o Formulário de Referência na CVM, PK_PARTIC=182667)
- Genoa Capital: Não procurei mudanças de equipe a fundo (busca rápida sem resultado relevante)
- Genoa Capital: Comentário específico do Arpa nas cartas mensais não verificado (só a capa)
- Truxt Investimentos: O certificado TLS de www.truxt.com.br vem sem a cadeia intermediária (curl falha com erro 60). Acessei validando com o intermediário oficial da DigiCert (RapidSSL TLS RSA CA G1, de cacerts.digicert.com), sem -k
- Truxt Investimentos: CNPJs não verificados no site (a lâmina tem o rótulo 'CNPJ', mas o valor não saiu na extração de texto)
- Truxt Investimentos: Busca rápida por mudanças de equipe sem resultado confiável
- Truxt Investimentos: Pode haver cartas enviadas só a cotistas (por e-mail), o que não se verifica publicamente
- Charles River Capital: CNPJ da gestora não verificado no site
- Charles River Capital: O feed /feed/ (WordPress) está vazio de posts
- Charles River Capital: O relatório de outubro/2026 foi achado por padrão de URL, não por link; não testei meses mais antigos
- Charles River Capital: Não confirmei se o canal do YouTube tem transcrições (só abri a página do canal: HTTP 200, título 'Charles River Capital - YouTube')
- Charles River Capital: Não houve busca por mudanças de equipe além de uma consulta rápida
- Organon Capital: CNPJ da gestora não verificado
- Organon Capital: Não houve busca por mudanças de equipe além de uma consulta rápida
- Organon Capital: O tipo 'carta semestral' não existe no schema; marquei 'carta trimestral' com data = fim do semestre
- Organon Capital: A Carta 10 (2S25) cita 'nossa Carta 41': a numeração da casa é maior que as 11 cartas do site; cartas anteriores/mensais não estão públicas na página /cartas/. Todos os uploads estão em /2026/07/ (re-upload), então a pasta não é a data real.
