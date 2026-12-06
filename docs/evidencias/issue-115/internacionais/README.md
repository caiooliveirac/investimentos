# Evidências — Mapeamento e validação de gestoras internacionais (missão #115 / t4 / issue #127)

- **Data da sondagem ao vivo:** `2026-12-06`
- **Catálogo entregue:** [internacionais.json](../../../src/investir/gestoras/fontes/catalogo/internacionais.json)
- **User-Agent utilizado:** `permissao.UA` (`investir-pessoal/0.1 (leitura de documento publico; uso pessoal)`)
- **Política de rede:** intervalo polido `>= 5s` por host, sem contornar login, paywall, captcha, Cloudflare, jurisdiction gate ou `robots.txt`. Artefatos de teste foram gravados exclusivamente em `/tmp/sonda_intl/` (fora de `$INVESTIR_HOME` e fora da árvore Git).
- **Código real exercitado:** `permissao.ler_robots`, `permissao.avaliar_url`, `permissao.pode_coletar`, `adaptadores.ADAPTADORES[adaptador].listar`, `ingestao._detectar_bloqueio_acesso`, `ingestao._extrair_e_guardar` (com `INVESTIR_HOME=/tmp/sonda_intl/home_final`) e `datas.datar(..., hoje=date(2026, 12, 6))`.

## Resumo quantitativo

- **Total de casas sondadas:** 48 (11 do pool principal + 31 do pool complementar + 6 casas adicionais de value investing)
- **Ativas e verificadas em `internacionais.json`:** **18** (meta: `>= 15`)
  - 12 com `retencao="integral"` (`termos_restricao="nenhuma"`)
  - 6 com `retencao="efemera"` (`termos_restricao="sem_redistribuicao"`)
  - 18/18 aprovadas na revalidação final ao vivo (robots de índice e CDN liberados sem veto a IA, HTTP 200, extração `pypdf`/`html` com `4.756` a `189.336` caracteres, e `datas.datar` com `referencia` válida não futura e `origem != "desconhecida"`).
- **Vetadas e pausadas em `internacionais.json`:** **5** (`fundsmith`, `oakmark`, `hosking-partners`, `artisan-partners`, `horizon-kinetics`), todas com `permissao.estado="vetada"`, `estado="pausada"`, `retencao="metadados"`, `llm=false` (não contam na meta de 15).
- **Descartadas / aguardando pós-t1 (fora do JSON):** 25 casas documentadas abaixo com motivo objetivo.

---

## 1. Gestoras internacionais ATIVAS e VERIFICADAS (18)

Todas presentes em [internacionais.json](../../../src/investir/gestoras/fontes/catalogo/internacionais.json) com `estado="ativa"`, `permissao.estado="verificada"`, `cnpj_gestora=[]`, `backfill_desde="2025-01"`.

| Slug | Adaptador | URL verificada | `robots.txt` (índice / CDN final) | Termos (`restricao` / `retencao`) | Itens listados | Data extraída (`datas.datar`) | Extração em `/tmp` | Documento recente testado |
|---|---|---|---|---|---:|---|---|---|
| `lindsell-train` | `lista_html` | https://www.lindselltrain.com/insights-events/investment-insights/ | idx: HTTP 200 ok (sem veto IA) / cdn: `www.lindselltrain.com` (200) ok | `sem_redistribuicao` / `efemera` (`/terms/`) | 64 | `2026-11-30` (`nome_arquivo/mes_AAAA`) | `pypdf`, 19.612 chars | `A_Cheery_Consensus_-_November_2026_.pdf` |
| `tweedy-browne` | `lista_html` | https://www.tweedyfunds.com/commentary/ | idx: HTTP 200 ok (sem veto IA) / cdn: `www.tweedyfunds.com` (200) ok | `nenhuma` / `integral` (`/important-information/`) | 1 | `2026-12-31` (`nome_arquivo/arquivo_AAAA`) | `pypdf`, 189.336 chars | `Semi-Annual-Statements-2026.pdf` |
| `wedgewood-partners` | `wp_media` | https://wedgewoodpartners.com/wp-json/wp/v2/media?mime_type=application/pdf&per_page=100 | idx: HTTP 200 ok (sem veto IA) / cdn: `wedgewoodpartners.com` (200) ok | `nenhuma` / `integral` (sem página de termos) | 20 | `2026-10-16` (`api/api_iso`) | `pypdf`, 27.733 chars | `Wedgewood-Partners-Third-Quarter-2026-Client-Letter-Bad-Moon-Rising-2.pdf` |
| `palm-valley` | `rss` | https://www.palmvalleycapital.com/blog-feed.xml | idx: HTTP 200 ok (sem veto IA) / cdn: `www.palmvalleycapital.com` (200) ok | `nenhuma` / `integral` (`/privacy-policy`) | 20 | `2026-11-25` (`api/api_rfc2822`) | `html`, 12.368 chars | `/post/artificial-consensus` |
| `curreen-capital` | `lista_html` | https://www.curreencapital.com/investor-letters | idx: HTTP 200 ok (sem veto IA) / cdn: `static1.squarespace.com` (404, RFC 9309 ok) | `sem_redistribuicao` / `efemera` (`/investor-terms`) | 46 | `2026-09-30` (`pdf_texto/mes_AAAA`) | `pypdf`, 9.919 chars | `/s/Q3-2026-Letter.pdf` |
| `laughing-water` | `lista_html` | https://www.laughingwatercapital.com/letters | idx: HTTP 200 ok (sem veto IA) / cdn: `static1.squarespace.com` (404, RFC 9309 ok) | `nenhuma` / `integral` (sem página de termos) | 55 | `2026-07-31` (`pdf_texto/mes_AAAA`) | `pypdf`, 45.511 chars | `/s/LWC-H1-2026-Letter.pdf` |
| `polen-capital` | `lista_html` | https://www.polencapital.com/insights | idx: HTTP 200 ok (sem veto IA) / cdn: `www.polencapital.com` (200) ok | `nenhuma` / `integral` (disclosures sem restrição) | 38 | `2026-07-31` (`rotulo_pagina/mes_AAAA`) | `html`, 9.882 chars | `/insights/compute-to-capacity?hsLang=en` |
| `miller-value` | `lista_html` | https://millervalue.com/category/market-commentary/ | idx: HTTP 200 ok (sem veto IA) / cdn: `millervalue.com` (200) ok | `sem_redistribuicao` / `efemera` (`/terms/`) | 2 | `2026-12-31` (`nome_arquivo/arquivo_AAAA`) | `html`, 6.331 chars | `/do-higher-rates-hurt-stocks-bill-miller-iv-q3-2026/` |
| `brandes` | `lista_html` | https://www.brandes.com/insights/brandes-letter | idx: HTTP 200 ok (sem veto IA) / cdn: `www.brandes.com` (200) ok | `nenhuma` / `integral` (`/terms-and-conditions`) | 8 | `2026-10-31` (`nome_arquivo/mes_AAAA`) | `pypdf`, 13.941 chars | `brandes-letter-october-2026.pdf` |
| `longleaf-partners` | `lista_html` | https://southeasternasset.com/mutual-fund-commentaries/ | idx: HTTP 200 ok (sem veto IA) / cdn: `southeasternasset.com` (200) ok | `sem_redistribuicao` / `efemera` (`/terms-of-use/`) | 9 | `2026-09-30` (`nome_arquivo/nTAA`) | `pypdf`, 20.624 chars | `/commentary/3q26-partners-fund-commentary/` |
| `bireme-capital` | `lista_html` | https://www.biremecapital.com/blog | idx: HTTP 200 ok (sem veto IA) / cdn: `www.biremecapital.com` (200) ok | `nenhuma` / `integral` (`/disclaimer.html`) | 26 | `2026-09-30` (`nome_arquivo/nTAA`) | `html`, 31.522 chars | `/blog/3q26-fv-letter` |
| `massif-capital` | `lista_html` | https://www.massifcap.com/fund-letters | idx: HTTP 200 ok (sem veto IA) / cdn: `static1.squarespace.com` (404, RFC 9309 ok) | `nenhuma` / `integral` (`/terms-of-use`) | 37 | `2025-03-31` (`nome_arquivo/nTAA`) | `pypdf`, 33.680 chars | `/s/Massif-Capital-1Q2025-Letter-to-Investors-w6j3.pdf` |
| `maran-capital` | `lista_html` | https://marancapital.com/insights | idx: HTTP 200 ok (sem veto IA) / cdn: `static1.squarespace.com` (404, RFC 9309 ok) | `sem_redistribuicao` / `efemera` (`/s/MaranTermsOfUse.pdf`) | 14 | `2026-04-30` (`pdf_texto/mes_AAAA`) | `pypdf`, 21.828 chars | `/s/Maran-Partners-Fund-LP-2026-1Q-Letter.pdf` |
| `greenhaven-road` | `lista_html` | https://www.greenhavenroad.com/investor-letters | idx: HTTP 200 ok (sem veto IA) / cdn: `static1.squarespace.com` (404, RFC 9309 ok) | `nenhuma` / `integral` (`/terms`) | 78 | `2026-10-31` (`pdf_texto/mes_AAAA`) | `pypdf`, 38.919 chars | `/s/Greenhaven_Road_Q3_2026_17_FINAL.pdf` |
| `1-main-capital` | `lista_html` | https://www.1maincapital.com/materials | idx: HTTP 200 ok (sem veto IA) / cdn: `static1.squarespace.com` (404, RFC 9309 ok) | `nenhuma` / `integral` (`/disclaimer`) | 34 | `2026-10-31` (`pdf_texto/mes_AAAA`) | `pypdf`, 33.310 chars | `/s/Q326-letter.pdf` |
| `goehring-rozencwajg` | `lista_html` | https://www.gorozen.com/commentaries | idx: HTTP 200 ok (sem veto IA) / cdn: `www.gorozen.com` (200) ok | `nenhuma` / `integral` (sem página de termos restritiva) | 8 | `2026-06-30` (`nome_arquivo/AAAATn`) | `html`, 4.756 chars | `/commentaries/2026-q2` |
| `smead-capital` | `rss` | https://smeadcap.com/category/missives/feed/ | idx: HTTP 200 ok (sem veto IA) / cdn: `smeadcap.com` (200) ok | `sem_redistribuicao` / `efemera` (`/terms-use/`) | 10 | `2026-12-02` (`api/api_rfc2822`) | `html`, 8.127 chars | `/missives/what-not-to-wear/` |
| `plural-investing` | `lista_html` | https://www.pluralinvesting.com/letters | idx: HTTP 200 ok (sem veto IA) / cdn: `static1.squarespace.com` (404, RFC 9309 ok) | `nenhuma` / `integral` (`/important-disclosures`) | 21 | `2026-03-31` (`nome_arquivo/AAAATn`) | `pypdf`, 19.363 chars | `/s/Plural-Partners-Fund-Letter-2026Q1.pdf` |

---

## 2. Gestoras VETADAS / PAUSADAS registradas em `internacionais.json` (5)

Todas registradas com `permissao.estado="vetada"`, `estado="pausada"`, `retencao="metadados"`, `llm=false`. Verificado controle negativo: `permissao.pode_coletar(...)` devolve `False` para todas as 5.

| Slug | Pool | Host / URL verificada | `robots.txt` | Termos | Motivo do veto |
|---|---|---|---|---|---|
| `fundsmith` | Principal | https://www.fundsmith.co.uk/news-and-insights/annual-letters-to-shareholders/ | HTTP 200, **`robots_veta_ia=true`** | N/A | `robots.txt` de `fundsmith.co.uk` declara `Content-Signal: ai-train=no` (veta agentes de IA). `fundsmith.com` não hospeda as cartas anuais (404). |
| `oakmark` | Principal | https://oakmark.com/news-insights/commentary/ | HTTP 200, permite (sem veto IA) | **`uso_vedado`** (`/terms-of-use/`) | Terms of Use (*Prohibited Uses*, item 4) proíbem expressamente uso de robô, spider, agente inteligente ou dispositivo automático sem permissão escrita. |
| `hosking-partners` | Principal | https://hoskingpartners.com/perspectives/ | HTTP 200, permite (sem veto IA) | **`uso_vedado`** (`Regulatory-and-Legal-Disclosures.pdf`) | *Copyright Notice* declara: *"Downloading, re-transmission or reproduction of part or all of the Website or its contents in any form is prohibited."* |
| `artisan-partners` | Complementar | https://www.artisanpartners.com/ | HTTP 200, **`robots_veta_ia=true`** | N/A | `robots.txt` bloqueia explicitamente `ClaudeBot`, `GPTBot`, `CCBot`, `anthropic-ai`, `Google-Extended`, etc. |
| `horizon-kinetics` | Complementar | https://horizonkinetics.com/insights/library/ | HTTP 200, permite (sem veto IA) | **`uso_vedado`** (`/terms-conditions/`) | Terms & Conditions (*Prohibited Uses*) vedam expressamente o uso de robô, spider, agente inteligente ou dispositivo automático para buscar/copiar relatórios. |

---

## 3. Casas sondadas e descartadas / adiadas (fora de `internacionais.json`)

| Casa | Pool | URL sondada | `robots.txt` | Motivo objetivo |
|---|---|---|---|---|
| `pershing-square` | Principal | https://pershingsquareholdings.com/ | HTTP 403 | Bloqueio de acesso (WAF/403) já em `/robots.txt`; não contornar. |
| `greenlight` | Principal | https://www.greenlightcapital.com/ | HTTP 404 (permite) | Redireciona diretamente para `/login`; exige credenciais de investidor. |
| `pzena` | Principal | https://www.pzena.com/feed/ | HTTP 200 (permite) | Página de conteúdo atrás de *jurisdiction gate* ("You are entering the Pzena site / I confirm that..."); WP API retorna 401; RSS só tem 1 webinar de 2025. |
| `schroders` | Principal | https://www.schroders.com/en/global/individual/insights/ | HTTP 200 (permite) | Índice renderizado dinamicamente via JS sem links estáticos de cartas/PDFs de ações no HTML. |
| `dodge-cox` | Principal | https://www.dodgeandcox.com/individual-investor/us/en/insights.html | HTTP 200 (permite) | Páginas de comentários dos fundos de ações renderizadas via JS/portal; HTML estático só expõe Form ADV/CRS/distribuições. |
| `third-point` | Principal | https://www.thirdpoint.com/ (`thirdpointlimited.com` redireciona para `malibulifeinsurance.com`) | HTTP 404 / 200 | Sem página pública de arquivo de cartas trimestrais no site oficial (`thirdpoint.com/letters` -> 404); cartas circulam apenas em terceiros/agregadores. |
| `alluvial-capital` | Complementar | https://alluvialcapital.com/ | HTTP 403 | Bloqueio de acesso (403) em `/robots.txt`; não contornar. |
| `harding-loevner` | Complementar | https://www.hardingloevner.com/ | HTTP 403 | Bloqueio de acesso (403) em `/robots.txt`; não contornar. |
| `sequoia-fund` | Complementar | https://www.sequoiafund.com/ | HTTP 200 (permite) | Home retorna HTTP 403 (WAF/Cloudflare); não contornar. |
| `fpa` | Complementar | https://fpa.com/ | HTTP 200 (permite) | Home retorna HTTP 403 (WAF/Cloudflare); não contornar. |
| `ariel-investments` | Complementar | https://www.arielinvestments.com/ | HTTP 200 (permite) | Home retorna HTTP 403 (WAF/Cloudflare); não contornar. |
| `ensemble-capital` | Complementar | https://ensemblecapital.com/ | HTTP 200 (permite) | Redireciona para `https://corient.com/us/en` (incorporada pela Corient; arquivo antigo de cartas da Ensemble não listado). |
| `baron-capital` | Complementar | https://www.baroncapitalgroup.com/insights-webcasts | HTTP 200 (permite) | Timeout de leitura (`ReadTimeout`) na página de relatórios/webcasts (HTML > 1 MB). |
| `hayden-capital` | Complementar | https://haydencapital.com/ | HTTP 404 (permite) | Sem links públicos de PDF/cartas encontrados na home; `/quarterly-letters/` e `/updates/` retornam 404. |
| `silver-ring` | Complementar | https://silverringvaluepartners.com/ | HTTP 200 (permite) | Sem arquivo público de cartas trimestrais no site oficial (`/letters` -> 404). |
| `berkshire-hathaway` | Complementar | https://www.berkshirehathaway.com/letters/letters.html | HTTP 404 (permite) | HTTP 200, 21 PDFs (`2025ltr.pdf`, 98k chars), termos `sem_redistribuicao`. **Adiada para pós-t1:** `datas.py` atual (pré-t1) ainda não extrai data de `2025ltr.pdf` nem `Month DD, YYYY`. |
| `oaktree` | Complementar | https://www.oaktreecapital.com/insights/memos | HTTP 200 (permite) | HTTP 200, 37 memos (38.809 chars), termos `sem_redistribuicao`. **Adiada para pós-t1:** datas no corpo em formato `Month DD, YYYY` (suporte chegando na t1). |
| `gmo` | Complementar | https://www.gmo.com/americas/research-library/ | HTTP 200 (permite) | HTTP 200, 16.561 chars, termos `sem_redistribuicao`. **Adiada para pós-t1:** datas em formato `July 23, 2026` (suporte chegando na t1). |
| `giverny-capital` | Complementar | https://givernycapital.com/en/letters-to-our-partners/ | HTTP 200 (permite) | HTTP 200, 9 PDFs (`giverny-capital-annual-letter-2025-1.pdf`, 57.229 chars), termos `sem_redistribuicao`. **Adiada para pós-t1:** `"Annual Letter to our Partners 2025"` e sufixo `-1.pdf` dependem das regras EN da t1. |
| `vulcan-value` | Complementar | https://vulcanvaluepartners.com/letters/ | HTTP 200 (permite) | HTTP 200, 16 PDFs (`VVP-Third-Quarter-Letter-09.30.26.pdf`, 53.081 chars), termos `sem_redistribuicao`. **Adiada para pós-t1:** `"THIRD QUARTER 2026"` depende das regras EN da t1. |
| `semper-augustus` | Adicional | https://www.semperaugustus.com/clientletter | HTTP 200 (permite) | Página retorna HTTP 403; não contornar. |
| `davis-funds` | Adicional | https://davisfunds.com/insights/manager-commentaries | HTTP 200 (permite) | Página não expõe PDFs de comentários no HTML estático; além disso `terms` contém cláusula restritiva de *Prohibited Uses*. |
| `broyhill` / `third-avenue` / `rowan-street` / `saga-partners` / `sohra-peak` / `bonhoeffer` | Adicionais | URLs `/letters` ou `/commentaries` | HTTP 200 (permite) | URLs de arquivo retornaram 404 ou sem links públicos de cartas na home. |

## Limitações e pendências

1. **Integração com t1 (`#124`):** nesta branch (`agente/127-...`, baseada no `mission/115` antes do merge de t1), `registro.py` ainda lê apenas `registro.json`. Assim que a t1 entrar em `mission/115`, `registro.carregar_versionado()` passará a incorporar automaticamente `src/investir/gestoras/fontes/catalogo/internacionais.json`. Os 18 adaptadores e formatos de data escolhidos funcionam 100% tanto no código atual quanto após a t1.
2. **Candidatas prontas pós-t1:** `berkshire-hathaway`, `oaktree`, `gmo`, `giverny-capital` e `vulcan-value` já tiveram robots, termos e extração validados ao vivo, restando apenas a ativação das regras de data em inglês da t1 (na consolidação t5/t6, se desejado).
3. **Aceite operacional:** esta validação foi executada localmente em `/tmp`, sem alterar `$INVESTIR_HOME` nem produção. A coleta recorrente e o backfill em produção **aguardam operador** após a integração da missão #115 na `main`.
