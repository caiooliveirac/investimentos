# Evidências — Issue #115 / t2 (#125): Boutiques brasileiras de ações (lote 1) e rechecagem de 4 casas

- **Data da sondagem ao vivo:** `2026-12-06`
- **Catálogo entregue:** `src/investir/gestoras/fontes/catalogo/br_boutiques.json`
- **User-Agent:** `investir.gestoras.fontes.permissao.UA` (`investir-pessoal/0.1 (leitura de documento publico; uso pessoal)`)
- **Política de rede:** intervalo polido `>= 5s` por host, sem contornar login/paywall/Cloudflare/`robots.txt`; nenhum arquivo gravado em `$INVESTIR_HOME` (extrações de teste rodadas exclusivamente em `/tmp/final_live_home` e descartadas).
- **Resumo quantitativo:**
  - **22 novas gestoras brasileiras independentes** com fonte `estado="ativa"` e `permissao.estado="verificada"` (meta: `>= 18`), das quais **19** têm documentos recentes de **2025–2026** e **3** do pool principal (`miles`, `studio`, `vista`) possuem arquivos discursivos relevantes de **2023–2024**.
  - **3 gestoras com cartas públicas vetadas por `robots.txt`** (`esh`, `logos`, `versa`) registradas como `permissao.estado="vetada"`, `estado="pausada"`, `retencao="metadados"`, `llm=false` (não contam na meta de ativas).
  - **4 gestoras existentes sem fonte** (`arx`, `tarpon`, `tempo`, `truxt`) rechecadas ao vivo: todas permanecem sem arquivo público de cartas/relatórios discursivos (`registro.json` não alterado).
  - **25/25 fontes** do catálogo validadas ao vivo ponta a ponta com o código real do repositório (`permissao.ler_robots` índice + CDN/redirecionamento, `permissao.pode_coletar`, `ADAPTADORES[adaptador].listar`, `_extrair_e_guardar` em `/tmp`, `datas.datar`).

---

## 1. Rechecagem das 4 casas sem fonte (`registro.json`)

| Slug | URLs conferidas (2026-12-06) | `robots.txt` | Resultado objetivo | Decisão |
|---|---|---|---|---|
| `arx` | `https://www.arxinvestimentos.com.br/`, `https://arxinvestimentos.com.br/`, `https://www.arx.com.br/`, `https://www.bnymellon.com/br/pt.html` | Indisponível (`www.arxinvestimentos.com.br` sem DNS — `Name or service not known`; apex `arxinvestimentos.com.br` falha verificação TLS `CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate`; `www.arx.com.br` falha hostname TLS) | Sem acesso HTTPS válido ao domínio institucional; portal BNY (`bny.com/corporate/br/pt.html`) não expõe arquivo público de cartas ARX. | Mantida `sem_arquivo` em `registro.json`. |
| `tarpon` | `https://tarpon.com.br/`, `https://tarpon.com.br/laminas-e-outros`, `https://tarpon.com.br/en/publications`, `https://tarpon.com.br/wp-json/wp/v2/posts`, `https://tarpon.com.br/wp-json/wp/v2/media?mime_type=application/pdf`, `https://tarpon.com.br/page-sitemap.xml`, `https://tarpon.com.br/arquivos-sitemap.xml` | HTTP 200, permite (`veta_ia=false`) | `/publicacoes` e `/cartas` retornam HTTP 404; `/en/publications` retorna HTTP 200 mas **0 PDFs**; `wp/v2/posts` contém apenas o post padrão `"Olá, mundo!"`; `wp/v2/media` contém apenas políticas/documentos regulatórios; `/laminas-e-outros` lista apenas relatórios de performance de 1 página em URL fixa no S3. | Mantida `sem_arquivo` em `registro.json`. |
| `tempo` | `https://tempocapital.com.br/`, `fundo-tc.php`, `fundo-sq.php`, `fundo-sapucaia.php`, `cartas.php`, `relatorios.php`, `sitemap.xml` | HTTP 404 (permite, RFC 9309) | Site PHP estático publica apenas regulamentos, informações complementares e lâmina mensal corrente (`Lamina_Novembro2026.pdf`, `60 Novembro 2026.pdf`, `SAPUCAIA Novembro 2026.pdf`). `/cartas.php` e `/relatorios.php` retornam 404. Nenhuma carta discursiva pública. | Mantida `sem_arquivo` em `registro.json`. |
| `truxt` | `https://www.truxt.com.br/`, `/cartas/`, `/publicacoes/`, `/wp-json/wp/v2/posts`, `/wp-sitemap.xml` | Erro TLS (`CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate` — cadeia intermediária ausente no servidor) | Coletor padrão não contorna validação TLS; ademais a auditoria anterior (2026-12-04) já confirmou inexistência de cartas de gestão (apenas lâminas de rentabilidade). | Mantida `sem_arquivo` em `registro.json`. |

---

## 2. Gestoras novas validadas ao vivo — Ativas (22 casas)

Todas as 22 fontes abaixo passaram nos critérios obrigatórios via execução real de `permissao.ler_robots`, `permissao.pode_coletar`, `ADAPTADORES[adaptador].listar`, `_extrair_e_guardar` em `/tmp/final_live_home` e `datas.datar(..., hoje=date(2026, 12, 6))`:

| # | Slug | Gestora | URL verificada | Adaptador | `robots.txt` (índice / CDN) | Termos / Retenção | Itens listados (pág. 1) | Amostra extraída (HTTP 200) | Data (`datas.datar`) |
|---|---|---|---|---|---|---|---:|---|---|
| 1 | `4um` | 4UM Investimentos | `https://www.4um.com.br/negocios/asset-management/relatorios-de-gestao/` | `lista_html` | 200 ok / CDN `api.mziq.com` 404 ok (`veta_ia=false`) | `nenhuma` / `integral` | 20 | `pypdf` · 19.102 chars · 7p ([1T26 MZIQ](https://api.mziq.com/mzfilemanager/v2/d/bbf5776b-8836-4902-baf5-4cd0ab802346/3ea05295-a389-afa4-4b84-16fe3b3d0417?origin=2)) | `2026-04-30` (`pdf_texto/mes_AAAA`) |
| 2 | `arbor` | Arbor Capital | `https://www.arborcapital.com.br/` | `lista_html` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `sem_redistribuicao` / `efemera` | 2 | `pypdf` · 8.658 chars · 4p ([comentario-mensal-2026-10.pdf](https://www.arborcapital.com.br/docs/comentarios/comentario-mensal-2026-10.pdf)) | `2026-11-05` (`pdf_texto/DD_de_mes_de_AAAA`) |
| 3 | `artica` | Ártica Investimentos | `https://artica.capital/wp-json/wp/v2/cartas?per_page=100` | `wp_posts` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 83 | `html` · 9.860 chars · 1p ([in-memoriam-warren-buffett](https://artica.capital/asset-cartas/in-memoriam-warren-buffett/)) | `2026-12-03` (`api/api_iso`) |
| 4 | `bayes` | Bayes Capital | `https://bayescm.com/wp-json/wp/v2/media?per_page=100&mime_type=application/pdf&search=Informativo` | `wp_media` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 100 | `pypdf` · 12.637 chars · 5p (3p discursivas, [Informativo Out/2026](https://bayescm.com/wp-content/uploads/2026/11/Informativo-AZ-Quest-Bayes-Sistematico-Acoes-FIA-Outubro-2026.pdf)) | `2026-10-31` (`pdf_texto/mes_AAAA`) |
| 5 | `dahlia` | Dahlia Capital | `https://www.dahliacapital.com.br/blog-feed.xml` | `rss` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 19 | `html` · 8.253 chars · 1p ([o-pico-da-direita](https://www.dahliacapital.com.br/post/o-pico-da-direita)) | `2026-11-10` (`api/api_rfc2822`) |
| 6 | `fama` | Fama re.capital | `https://famarecapital.com/wp-json/wp/v2/media?per_page=100&mime_type=application/pdf&search=Relatorio-de-Gestao` | `wp_media` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 8 | `pypdf` · 52.979 chars · 26p ([CTF 3T26](https://famarecapital.com/wp-content/uploads/Fama-Re.Capital-CTF-Relatorio-de-Gestao-3T26.pdf)) | `2026-09-30` (`pdf_texto/nTAA`) |
| 7 | `forpus` | Forpus Capital | `https://www.forpuscapital.com.br/relatorios-mensais` | `lista_html` | 404 ok / mesmo host 404 ok (`veta_ia=false`) | `nenhuma` / `integral` | 133 | `pypdf` · 31.567 chars · 6p (`Download.aspx` Out/2026) | `2026-10-31` (`pdf_texto/mes_AAAA`) |
| 8 | `galt` | Galt Capital | `https://galt.com.br/wp-json/wp/v2/media?per_page=100&mime_type=application/pdf&search=Comentario` | `wp_media` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 14 | `pypdf` · 11.066 chars · 4p ([Comentario Out/2026](https://galt.com.br/wp-content/uploads/Comentario-Mensal-Outubro-de-2026.pdf)) | `2026-10-31` (`pdf_texto/mes_AAAA`) |
| 9 | `indie` | Indie Capital | `https://indiecapital.com.br/wp-json/wp/v2/media?per_page=100&mime_type=application/pdf&search=Comentario` | `wp_media` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 40 | `pypdf` · 5.996 chars · 3p ([Comentario Set/26](https://indiecapital.com.br/wp-content/uploads/2026/10/Indie-Capital-Comentario-mensal-Setembro_26.pdf)) | `2026-09-30` (`nome_arquivo/mes_AAAA`) |
| 10 | `leblon` | Leblon Equities | `https://leblonequities.com.br/wp-json/wp/v2/media?per_page=100&mime_type=application/pdf&search=Carta` | `wp_media` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 29 | `pypdf` · 16.446 chars · 8p ([Carta IA Nov/2026](https://leblonequities.com.br/wp-content/uploads/2020/05/Carta_Leblon_IA_novembro_2026.pdf)) | `2026-11-30` (`pdf_texto/mes_AAAA`) |
| 11 | `mantaro` | Mantaro Capital | `https://mantarocapital.com.br/relatorios/` | `lista_html` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 47 | `pypdf` · 35.381 chars · 20p ([Mensal Nov/26](https://mantarocapital.com.br/wp-content/uploads/2026/12/Mantaro_Mensal_novembro26.pdf)) | `2026-11-30` (`pdf_texto/mes_AAAA`) |
| 12 | `mar-asset` | Mar Asset Management | `https://www.marasset.com.br/conteudo-mar/` | `lista_html` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `sem_redistribuicao` / `efemera` | 72 | `pypdf` · 47.346 chars · 26p ([Ago/2026 Retorno a Ítaca](https://www.marasset.com.br/document/ago-2026-retorno-a-itaca/)) | `2026-08-31` (`pdf_texto/mes_AAAA`) |
| 13 | `miles` | Miles Capital | `https://www.milescapital.com.br/cartas/feed/` | `rss` | 404 ok / mesmo host 404 ok (`veta_ia=false`) | `sem_redistribuicao` / `efemera` | 2 | `pypdf` · 46.198 chars · 24p ([Carta Sanepar Dez/2024](https://www.milescapital.com.br/cartas/carta-miles-sanepar/)) | `2024-12-02` (`api/api_rfc2822`) |
| 14 | `norte` | Norte Asset Management | `https://norteasset.com.br/news/` | `lista_html` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 5 | `pypdf` · 40.375 chars · 15p ([5ª Carta Anual Mar/2026](https://norteasset.com.br/wp-content/uploads/2026/03/5a-Carta-Anual-Norte-Asset_Marco_2026.pdf)) | `2026-03-31` (`nome_arquivo/mes_AAAA`) |
| 15 | `polo` | Polo Capital | `https://www.polocapital.com/wp-json/wp/v2/media?per_page=100&mime_type=application/pdf&search=Carta` | `wp_media` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 3 | `pypdf` · 19.667 chars · 8p ([Carta Raízen Nov/26](https://www.polocapital.com/wp-content/uploads/2026/11/Polo-Capital-Carta-Rai%CC%81zen.Nov_.26.pdf)) | `2026-11-30` (`pdf_texto/mes_AAAA`) |
| 16 | `prumo` | Prumo Capital | `https://prumocapital.com.br/wp-json/wp/v2/media?per_page=100&mime_type=application/pdf&search=Relatorio-Mensal-de-Gestao` | `wp_media` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `sem_redistribuicao` / `efemera` | 65 | `pypdf` · 5.952 chars · 2p ([Prumo Holdings Out/2026](https://prumocapital.com.br/wp-content/uploads/2026/11/Prumo-Holdings-Relatorio-Mensal-de-Gestao-Outubro-de-2026.pdf)) | `2026-10-31` (`pdf_texto/mes_AAAA`) |
| 17 | `reach` | Reach Capital | `https://reachcapital.com.br/conteudo/` | `lista_html` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 40 | `pypdf` · 30.862 chars · 9p ([Comentário Out/2026](https://reachcapital.com.br/wp-content/uploads/2026/11/10.2026-Comentario-da-Gestao-Reach.pdf)) | `2026-10-31` (`nome_arquivo/MM-AAAA`) |
| 18 | `safari` | Safari Capital | `https://safaricapital.com.br/wp-json/wp/v2/posts?categories=16&per_page=100` | `wp_posts` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 35 | `html` · 16.252 chars · 1p ([Carta Macro Nov/2025](https://safaricapital.com.br/carta-macro-novembro-2025/)) | `2025-11-30` (`rotulo_pagina/mes_AAAA`) |
| 19 | `stk` | STK Capital | `https://stkcapital.com.br/conteudo-comentarios-mensais/` | `lista_html` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 40 | `pypdf` · 21.733 chars · 7p ([Comentário STK LB Out/2026](https://stkcapital.com.br/wp-content/uploads/2026/11/Comentario-Mensal-STK-Long-Biased-FIC-FIA-Outubro-2026.pdf)) | `2026-10-31` (`nome_arquivo/mes_AAAA`) |
| 20 | `studio` | Studio Investimentos | `https://studioinvestimentos.com.br/cartas-anuais/` | `lista_html` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 23 | `pypdf` · 34.077 chars · 12p ([Carta 2023](https://studioinvestimentos.com.br/wp-content/uploads/2024/03/Studio-Investimentos-Carta-2023-.pdf)) | `2023-12-31` (`nome_arquivo/arquivo_AAAA`) |
| 21 | `vista` | Vista Capital | `https://vistacapital.com.br/relatorios/` | `lista_html` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 86 | `pypdf` · 13.715 chars · 7p ([Carta Jan/2024](https://vistacapital.com.br/wp-content/uploads/2025/06/Carta-do-Gestor-Vista-Macro-Janeiro-2024.pdf)) | `2024-01-31` (`pdf_texto/mes_AAAA`) |
| 22 | `vokin` | Vokin Administração de Recursos | `https://www.vokin.com.br/wp-json/wp/v2/media?per_page=100&mime_type=application/pdf&search=Carta` | `wp_media` | 200 ok / mesmo host 200 ok (`veta_ia=false`) | `nenhuma` / `integral` | 100 | `pypdf` · 70.079 chars · 19p ([Carta #262 Nov/2026](https://www.vokin.com.br/wp-content/uploads/2026/12/Carta_Mensal_Vokin_262_NOV2026.pdf)) | `2026-11-30` (`pdf_texto/mes_AAAA`) |

### Observações técnicas registradas durante a validação
- **`arbor`, `mar-asset`, `miles`, `prumo`**: avisos legais/rodapés vedam explicitamente reprodução/cópia/distribuição sem autorização prévia escrita -> configuradas com `termos_restricao="sem_redistribuicao"` e `retencao="efemera"` (expurgo em 7 dias).
- **`indie`**: o PDF de setembro/2026 traz um erro de template no cabeçalho da 1ª página (`"outubro 2020"`); configurar `data_ordem: ["nome_arquivo", "api", "pdf_texto"]` resolve para `2026-09-30` com precisão.
- **`studio`**: o gráfico de histórico da 1ª página traz `"Jan 2010"`; configurar `data_ordem: ["nome_arquivo", "rotulo_pagina", "pdf_texto"]` resolve para `2023-12-31`.
- **`leblon`**: o subdomínio `www.leblonequities.com.br` falha validação TLS (hostname mismatch), enquanto o domínio apex `https://leblonequities.com.br/` tem TLS válido e funciona integralmente.
- **`4um`**: os links diretos de PDF passam por `api.mziq.com` e `filemanager-cdn.mziq.com`; ambos retornam `robots.txt` HTTP 404 (permitido) e servem `application/pdf` HTTP 200 com selo `"Público - Sem restrição de uso"`.
- **`fama`**: filtrado via `padrao_link` e `excluir_url: "FIDC|RF-CP"` para coletar exclusivamente relatórios de gestão dos fundos de ações (CTF FIA / FAMA FIC FIA), evitando renda fixa e FIDC.
- **`polo`**: filtrado via `excluir_url: "PORD11|FII|Cr[eé]dito|Total-Credit"` para coletar cartas de renda variável (ex.: `Carta Raízen Nov/26`), excluindo cartas de FII e crédito.

---

## 3. Gestoras vetadas por `robots.txt` e registradas como `pausada`/`vetada` (3 casas)

Não entram na contagem de 22 ativas (`permissao.estado="vetada"`, `estado="pausada"`, `retencao="metadados"`, `llm=false`):

| Slug | Gestora | URL | `robots.txt` | Motivo do veto |
|---|---|---|---|---|
| `esh` | Esh Capital | `https://www.eshcapital.com.br/conteudos/` | HTTP 200 (`veta_ia=true`) | Bloqueia explicitamente `GPTBot`, `CCBot` e `Google-Extended` (`Disallow: /`); também retorna marcações Cloudflare. |
| `logos` | Logos Capital | `https://logoscapital.com.br/` | HTTP 200 (`veta_ia=true`) | Política gerenciada Cloudflare `Content-Signal: ai-train=no`. |
| `versa` | Versa Asset Management | `https://versaasset.com.br/categoria/cartas/` | HTTP 200 (`veta_ia=true`) | Bloqueia explicitamente `GPTBot`, `CCBot` e `Google-Extended` (`Disallow: /`) e bloqueia `/wp-json/`. |

---

## 4. Demais casas sondadas e descartadas (com motivo objetivo)

| Casa | Pool | URL sondada | Status `robots.txt` | Motivo do descarte |
|---|---|---|---|---|
| 3G Radar | Principal | `https://www.radarasset.com/` | 200 (`veta_ia=false`) | HTTP 403 com desafio Cloudflare (`cf-mitigated`) na home; sem arquivo público acessível sem contornar proteção. |
| Apex Capital | Principal | `https://apexcapital.com.br/cartas` | 404 | Página Next.js estática (`nextExport`) sem links PDF/JSON públicos no HTML renderizado (conteúdo carregado dinamicamente/sem índice público estático). |
| Clave Capital | Principal | `https://www.clavecapital.com.br/` / `clavecapital.com.br` | Erro TLS | Certificado TLS expirado (`CERTIFICATE_VERIFY_FAILED: certificate has expired`). |
| Equitas (Drýs Capital) | Principal | `https://www.dryscapital.com.br/` | 200 (`veta_ia=true`) | `robots.txt` com `Content-Signal: ai-train=no` (veto IA); site institucional sem página pública de cartas verificada. |
| Grou Capital | Principal | `https://groucapital.com/` | Erro TLS | Falha de certificado TLS (hostname mismatch); equipe de ações integrada à ACE Capital (fora da fronteira t2). |
| Itacaré Capital | Principal | `https://www.itacarecapital.com.br/` | Erro DNS | Sem registro DNS (`Name or service not known`); veículos históricos de desenvolvimento imobiliário/PE, sem cartas públicas de ações. |
| Mauá (JiveMauá) | Principal | `https://jivemaua.com.br/relatorios/` e `/documentos/` | 200 (`veta_ia=false`) | Foco após fusão em alternativos, crédito estruturado e FIIs; `/relatorios/` sem PDFs públicos e `/documentos/` contém apenas anúncios/regulamentos de FIIs e crédito. |
| Núcleo Capital | Principal | `https://www.nucleocapital.com.br/` | 404 | Site institucional publica apenas políticas/manuais regulatórios; `/cartas` e `/transparencia` retornam 404 (cartas restritas a cotistas). |
| Pacifico Gestão | Principal | `https://www.pagr.com.br/` / `pacificogestao.com.br` | Erro TLS/DNS | `pacificogestao.com.br` sem DNS; `www.pagr.com.br` falha validação TLS (hostname mismatch). |
| Quantitas Gestão | Principal | `https://www.quantitas.com.br/cartas/` | 200 (`veta_ia=false`) | `/cartas/` exige cadastro de investidor (`login_hint=true`) e `/wp-json/` retorna HTTP 403. |
| Teorema Gestão | Principal | `https://www.teoremagestao.com.br/` / `fundoteorema.com.br` | Erro DNS/TLS | Domínios institucionais sem DNS válido ou com hostname mismatch TLS; sem arquivo público de cartas acessível. |
| Tork Capital | Principal | `https://www.torkcapital.com.br/` | Erro DNS | Encerrou atividades/fechou fundos em abril de 2026; domínio fora do ar (`Name or service not known`). |
| Bonsucex | Reserva | `https://bonsucex.com.br/` | 200 (`veta_ia=false`) | Apenas 3 posts antigos de 2020 e Código de Ética em PDF; sem cartas de gestão. |
| Bresser Asset | Reserva | `https://www.bresserasset.com.br/relatorios` e `/cartas` | 200 (`veta_ia=false`) | SPA sem PDFs ou endpoints públicos expostos no HTML. |
| Constância Investimentos | Reserva | `https://www.constanciainvest.com.br/publicacoes/` | 200 (`veta_ia=false`) | `robots.txt` bloqueia `/wp-json/`; página `/publicacoes/` sem links PDF estáticos no HTML. |
| Geo Capital | Reserva | `https://www.geocapital.com.br/` | 404 | Adquirida pela HIX Capital (já no registro); site publica apenas lâminas e políticas regulatórias (`/cartas` 404). |
| Kairós Capital | Reserva | `https://kairosbrasil.com/` | 200 (`veta_ia=false`) | Site institucional estático sem seção pública de cartas de ações. |
| Kiron Capital | Reserva | `https://kironcap.com/` | 200 (`veta_ia=false`) | `wp/v2/media` contém apenas lâminas antigas (2021) e documentos regulatórios; sem cartas recentes. |
| Meraki Capital | Reserva | `https://www.merakicapital.com.br/blog-feed.xml` | 200 (`veta_ia=false`) | Feed RSS publica clipping de notícias de imprensa externa (ex.: Valor Econômico), não cartas primárias da gestora. |
| Nord Asset | Reserva | `https://www.nordasset.com.br/` -> `nordinvestimentos.com.br/asset/` | 200 (`veta_ia=false`) | Página institucional sem links públicos de cartas discursivas de ações. |
| Suno Asset | Reserva | `https://www.sunoasset.com.br/` | 200 (`veta_ia=true`) | `robots.txt` veta explicitamente crawlers de IA (`GPTBot`, `ClaudeBot`, `anthropic-ai`, `CCBot`, `Google-Extended`). |
| Taler | Reserva | `https://www.taler.com.br/` | Erro DNS | Integrada ao Grupo Galapagos; domínio antigo sem DNS. |
| Távola Capital | Reserva | `https://www.tavolacapital.com.br/` (`wp_media`) | 200 (`veta_ia=false`) | PDFs listados (`Relatorio-Mensal-Tavola-...`) são lâminas numéricas de 1 página sem texto discursivo de gestão. |
| Turim | Reserva | `https://www.turimbr.com/publicacoes/carta-turim/` | 404 | Perfil multi-family office (não boutique de ações); além disso `wp_media` retorna URLs relativas (`/wp-content/...`) rejeitadas por `_host_publico`, e PDFs de `/carta-turim/` omitiram data na 1ª página. |
| Mosaico / O3 / SET / TB / Trio | Extras | Domínios oficiais | Misto | Sem DNS (`mosaico`), `robots.txt` restritivo (`tb-capital`), ou sites institucionais sem links públicos de cartas (`o3`, `set-invest`, `trio`). |

---

## 5. Fronteira e limitações declaradas

- **CNPJs e `veiculos.json`:** deixados vazios (`"cnpj_gestora": []`) nesta etapa para preenchimento consolidado via cadastro CVM na **t5**.
- **Carga modular (`catalogo/*.json`):** implementada em paralelo na **t1** (`registro.py`). Todos os adaptadores e parâmetros usados em `br_boutiques.json` (`lista_html`, `wp_media`, `wp_posts`, `rss`) são 100% compatíveis tanto com o estado atual de `mission/115` quanto com as extensões da t1.
- **Aceite local vs. produção:** a sonda ao vivo ocorreu em ambiente descartável (`/tmp`), sem escrita em `$INVESTIR_HOME` e sem acesso à VPS. A coleta real em produção e o backfill desde `2025-01` ficam a cargo do ciclo pós-deploy/t5.
