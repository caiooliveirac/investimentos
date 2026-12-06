# Evidências — Mapeamento de Grandes Gestoras, Bancos e Multimercados BR (Missão #115 · t3 · Issue #126)

Data da sondagem e validação ao vivo: **2026-12-06**

Escopo: grandes gestoras, assets de bancos e multimercados brasileiros com cartas ou relatórios públicos que comentam renda variável/ações, sem duplicar as 32 gestoras originais de `registro.json` nem as 47 boutiques independentes atribuídas à t2.

Catálogo entregue: `src/investir/gestoras/fontes/catalogo/br_institucionais.json` (`schema_version="gestoras-1"`).

## Resumo quantitativo

- **Gestoras sondadas ao vivo:** 50+ domínios/portais (19 do pool principal + 23 do pool reserva + 15 grandes casas/multimercados complementares).
- **Novas gestoras ATIVAS e VERIFICADAS entregues:** **16** (meta mínima: 15), somando **18 fontes ativas** (Kapitalo e Ibiuna com 2 fontes cada).
- **Gestoras VETADAS/PAUSADAS registradas (por `robots_veta_ia=true`):** **3** (`safra-asset`, `western-asset`, `bnp-paribas-asset`), com `estado="pausada"`, `permissao.estado="vetada"`, `retencao="metadados"`, `llm=false` (não contabilizadas na meta de 15 ativas).
- **Descartadas com motivo registrado:** 36 casas (bloqueio de `robots.txt`/CDN, ausência de cartas públicas ou login, SPA/MZiQ exigindo token, Akamai/TLS, escopo exclusivamente crédito/FII ou lâmina sem comentário).

## Metodologia de validação ao vivo (em `/tmp`)

Para cada fonte marcada como `estado="ativa"`, a validação executou o código real do repositório com `INVESTIR_HOME=/tmp/t3_validacao_home` (sem gravar em `$INVESTIR_HOME` real e sem commitar PDFs ou SQLite), respeitando `permissao.UA` e espera polida `>= 5s` por host:

1. `permissao.ler_robots` no host de índice **e** no host final do documento/CDN (incluindo redirecionamentos): exige `permite_caminho=True`, `veta_ia=False` e ausência de erro HTTP/rede.
2. `permissao.pode_coletar(fonte, robots)` retorna `(True, "ok")`.
3. `adaptadores.ADAPTADORES[fonte.adaptador].listar(fonte, obter, max_paginas=2)` retorna `>= 1` documento real recente (2026).
4. Conferência editorial dos itens listados (exclusão de crédito privado exclusivo, FIIs/FIAGROs exclusivos, regulamentos, sumários e políticas).
5. Download HTTP 200 sem bloqueio (ou HTML inline de `wp_posts`) + extração via `ingestao._extrair_e_guardar` em `/tmp`: exige `extracao in ("pypdf", "html", "texto")` e `caracteres >= 200`.
6. Datação via `datas.datar` com `hoje=2026-12-06`: exige `referencia` válida (não futura) e `origem != "desconhecida"`.

---

## 1. Gestoras ATIVAS e VERIFICADAS (16 gestoras · 18 fontes)

| Gestora (`slug`) | Fonte (`id`) | Pool | URL verificada | Adaptador | `robots.txt` (índice / doc) | Termos / Retenção | Itens listados | Amostra recente (data · origem) | Extração (`/tmp`) | Menções RV/ações |
|---|---|---|---|---|---|---|---:|---|---|---:|
| Legacy Capital (`legacy`) | `legacy/cartas` | Principal | `https://legacycapital.com.br/wp-json/wp/v2/media?per_page=100&search=Carta` | `wp_media` | 200 OK / 200 OK (`ia=false`) | `nenhuma` / `integral` | 91 | `2026-11-30` (`pdf_texto`) | `pypdf` · 28.348 chars | 24 |
| Kapitalo Investimentos (`kapitalo`) | `kapitalo/cartas-tarkus` | Principal | `https://www.kapitalo.com.br/carta-do-gestor/tarkus` | `lista_html` | 200 OK / 200 OK (`ia=false`) | `sem_redistribuicao` / `efemera` | 16 | `2026-06-30` (`pdf_texto`) | `pypdf` · 17.509 chars | 19 |
| Kapitalo Investimentos (`kapitalo`) | `kapitalo/cartas-kappa-zeta` | Principal | `https://www.kapitalo.com.br/carta-do-gestor/kapa-e-zeta` | `lista_html` | 200 OK / 200 OK (`ia=false`) | `sem_redistribuicao` / `efemera` | 95 | `2026-11-30` (`pdf_texto`) | `pypdf` · 31.647 chars | 47 |
| Ibiuna Investimentos (`ibiuna`) | `ibiuna/relatorio-equities` | Principal | `https://www.ibiunainvest.com.br/wp-content/uploads/fundos/RelatorioMensal_IbiunaEquitiesCICFIA.pdf` | `url_fixa` | 200 OK / 200 OK (`ia=false`) | `nenhuma` / `integral` | 1 | `2026-11-30` (`pdf_texto`) | `pypdf` · 12.889 chars | 19 |
| Ibiuna Investimentos (`ibiuna`) | `ibiuna/relatorio-long-biased` | Principal | `https://www.ibiunainvest.com.br/wp-content/uploads/fundos/RelatorioMensal_IbiunaLongBiasedFIFCIC.pdf` | `url_fixa` | 200 OK / 200 OK (`ia=false`) | `nenhuma` / `integral` | 1 | `2026-11-30` (`pdf_texto`) | `pypdf` · 12.652 chars | 15 |
| Bradesco Asset (`bradesco-asset`) | `bradesco-asset/carta-gestor` | Principal | `https://bradescoasset.com.br/conteudo/fique-por-dentro/` | `lista_html` | 200 OK / 404 (`api.mziq.com`, `ia=false`) | `sem_redistribuicao` / `efemera` | 9 | `2026-09-30` (`pdf_texto`) | `pypdf` · 77.573 chars | 123 |
| Occam Brasil (`occam`) | `occam/cartas` | Principal | `https://occambrasil.com.br/cartas-mensais/` | `lista_html` | 200 OK / 200 OK (`ia=false`) | `sem_redistribuicao` / `efemera` | 25 | `2026-11-30` (`pdf_texto`) | `pypdf` · 9.142 chars | 20 |
| Ace Capital (`ace-capital`) | `ace-capital/cartas` | Principal | `https://acecapital.com.br/cartas-multimercado/` | `lista_html` | 200 OK / 200 OK (`ia=false`) | `nenhuma` / `integral` | 86 | `2026-11-30` (`pdf_texto`) | `pypdf` · 21.958 chars | 35 |
| Santander Asset (`santander-asset`) | `santander-asset/carta-mensal` | Principal | `https://www.santanderassetmanagement.com.br/conteudos/carta-mensal` | `lista_html` | 200 OK / 200 OK (`ia=false`) | `sem_redistribuicao` / `efemera` | 13 | `2026-11-30` (`pdf_texto`) | `pypdf` · 22.208 chars | 34 |
| Rio Bravo (`rio-bravo`) | `rio-bravo/carta-estrategias` | Principal | `https://www.riobravo.com.br/categoria/carta-estrategias/` | `lista_html` | 200 OK / 200 OK (`ia=false`) | `nenhuma` / `integral` | 4 | `2026-08-31` (`pdf_texto`) | `pypdf` · 25.599 chars | 28 |
| Adam Capital (`adam`) | `adam/cartas` | Principal | `https://adamcapital.com.br/wp-json/wp/v2/media?per_page=100&mime_type=application/pdf` | `wp_media` | 200 OK / 200 OK (`ia=false`) | `sem_redistribuicao` / `efemera` | 22 | `2026-11-30` (`nome_arquivo`) | `pypdf` · 13.483 chars | 6 |
| Neo Investimentos (`neo`) | `neo/cartas` | Principal | `https://www.neo.com.br/wp-json/wp/v2/posts?categories=16,14&per_page=100` | `wp_posts` | 200 OK / 200 OK (`ia=false`) | `nenhuma` / `integral` | 55 | `2026-10-31` (`rotulo_pagina`) | `html` · 2.599 chars | 4 |
| JGP Gestão (`jgp`) | `jgp/cartas` | Reserva | `https://www.jgp.com.br/comunicacoes/carta/` | `lista_html` | 200 OK / 200 OK (`ia=false`) | `nenhuma` / `integral` | 29 | `2026-11-30` (`pdf_texto`) | `pypdf` · 12.746 chars | 20 |
| Bahia Asset (`bahia-asset`) | `bahia-asset/carta-gestor` | Reserva | `https://www.bahiaasset.com.br/wp-json/wp/v2/media?per_page=100&search=carta_do_gestor` | `json_indice` | 200 OK / 200 OK (`ia=false`) | `sem_redistribuicao` / `efemera` | 36 | `2026-11-30` (`pdf_texto`) | `pypdf` · 19.185 chars | 35 |
| Empiricus Gestão (`empiricus-gestao`) | `empiricus-gestao/carta-gestor` | Reserva | `https://asset.empiricus.com.br/wp-json/wp/v2/posts?categories=7&per_page=100` | `wp_posts` | 404 / 404 (`ia=false`) | `nenhuma` / `integral` | 78 | `2026-09-03` (`api`) | `html` · 12.393 chars | 14 |
| Principal Claritas (`principal-claritas`) | `principal-claritas/insights` | Reserva | `https://principalam.com.br/wp-json/wp/v2/principal_insight?per_page=100` | `wp_posts` | 200 OK / 200 OK (`ia=false`) | `sem_redistribuicao` / `efemera` | 20 (19 pós-filtro) | `2026-11-30` (`rotulo_pagina`) | `html` · 17.418 chars | 12 |
| Asset 1 (`asset-1`) | `asset-1/cartas` | Extra BR | `https://www.asset1.com.br/wp-json/wp/v2/posts?categories=11&per_page=100` | `wp_posts` | 200 OK / 200 OK (`ia=false`) | `nenhuma` / `integral` | 14 | `2026-11-30` (`pdf_texto`) | `pypdf` · 9.537 chars | 15 |
| Novus Capital (`novus-capital`) | `novus-capital/cartas` | Extra BR | `https://novuscapital.com.br/wp-json/wp/v2/posts?categories=89,95&per_page=100` | `wp_posts` | 200 OK / 200 OK (`ia=false`) | `nenhuma` / `integral` | 92 | `2026-06-30` (`rotulo_pagina`) | `html` · 14.543 chars | 12 |

### Notas editoriais e técnicas sobre as fontes ativas

- **Legacy Capital (`legacy/cartas`)**: `padrao_link="Carta[-_ ]?Mensal.*\\.pdf"` e `excluir_url` removem as cartas de crédito privado (`Legacy-Capital_6a-Carta-de-Credito.pdf`) e termos LGPD.
- **Bradesco Asset (`bradesco-asset/carta-gestor`)**: na página `/conteudo/fique-por-dentro/`, os 9 links `api.mziq.com/mzfilemanager/v2/d/8548d993-1def-499a-9042-80575aa8d304/...` são exclusivamente Cartas do Gestor (49–58 págs com seção dedicada de Renda Variável). `api.mziq.com/robots.txt` retorna HTTP 404 (permitido pela RFC 9309). Retenção efêmera por prudência bancária.
- **Occam (`occam/cartas`)**: exclui `Carta_Mensal_Credito_*`, políticas ESG e Stewardship.
- **Rio Bravo (`rio-bravo/carta-estrategias`)**: restringe explicitamente a `www.riobravo.com.br/wp-content/uploads/...`, excluindo links assinados de `backend.riobravo.com.br` cujo `/robots.txt` retorna HTTP 401.
- **Adam Capital (`adam/cartas`)**: filtra apenas `Carta[-_ ]?Mensal.*\\.pdf` no WP media, excluindo relatórios gerenciais de RF Ativa e previdência.
- **JGP (`jgp/cartas`)**: o padrão tolera tanto NFC quanto NFD (`Ac\u0327o\u0303es` presente nos nomes reais de arquivo da JGP) e exclui `Imobiliario`, `Credito`, `FII`, `ESG`, `Sumario` e `Regulamento`.
- **Bahia Asset (`bahia-asset/carta-gestor`)**: utiliza `json_indice` com `base_url="https://www.bahiaasset.com.br"` porque o WP REST API da gestora devolve `source_url` relativo (`/wp-content/uploads/...`).
- **Asset 1 (`asset-1/cartas`)**: extrai apenas `CARTA-DA-GESTAO` e `CARTA-MACRO` da categoria 11 (`cartas`), excluindo todas as cartas de crédito (`CREDITO`, `CP-HG`, `CP-HIGH`, `DEB-IN`).
- **Principal Claritas (`principal-claritas/insights`)**: `excluir_url` remove estudos exclusivos de dívida privada/crédito privado sem falsos positivos em palavras como `geopolitica`. Retenção efêmera por prudência (o PDF `Termos-e-Condicoes-Principal-Claritas.pdf` não possui camada de texto extraível).

---

## 2. Gestoras VETADAS / PAUSADAS registradas no catálogo (3 gestoras)

Todas possuem páginas públicas de cartas/relatórios, mas o `robots.txt` do domínio oficial veta explicitamente agentes de IA (`robots_veta_ia=true`), verificado ao vivo via `permissao.ler_robots` e `permissao.pode_coletar` (que devolve `False`):

| Gestora (`slug`) | Fonte (`id`) | Pool | URL observada | `robots.txt` | Estado no catálogo |
|---|---|---|---|---|---|
| Safra Asset Management (`safra-asset`) | `safra-asset/cartas` | Reserva | `https://www.safra.com.br/safra-asset/informacoes-relevantes/relatorios.htm` | 200 OK · `permite=True` · **`veta_ia=True`** | `estado="pausada"`, `permissao.estado="vetada"`, `retencao="metadados"`, `llm=false` |
| Western Asset Brasil (`western-asset`) | `western-asset/artigos` | Principal | `https://www.westernasset.com.br/pt/research/artigos.cfm` | 200 OK · `permite=True` · **`veta_ia=True`** (+ gate `tca.cfm`) | `estado="pausada"`, `permissao.estado="vetada"`, `retencao="metadados"`, `llm=false` |
| BNP Paribas Asset BR (`bnp-paribas-asset`) | `bnp-paribas-asset/carta-gestor` | Reserva | `https://www.bnpparibas-am.com/pt-br/insights/carta-do-gestor/` | 200 OK · `permite=True` · **`veta_ia=True`** | `estado="pausada"`, `permissao.estado="vetada"`, `retencao="metadados"`, `llm=false` |

---

## 3. Gestoras sondadas e descartadas (com motivo objetivo)

| Gestora | Pool | URL sondada | Motivo do descarte |
|---|---|---|---|
| Itaú Asset | Principal | `https://www.itauassetmanagement.com.br` / `https://blog.itau.com.br/itauasset` | `robots.txt` retorna HTTP 403 (`acesso negado ao robots.txt`) em ambos os hosts; `www.itau.com.br/itau-asset` retorna HTTP 404. |
| BTG Pactual Asset | Principal | `https://www.btgpactual.com/asset-management/cartas` | Portal protegido por Akamai Bot Manager / SPA JS (`10 KB` sem conteúdo estático). |
| XP Asset | Principal | `https://www.xpasset.com.br/fundos-abertos/renda-variavel/` | Listagem de documentos via API `apicatalog.mziq.com/filemanager` exige token (`401 Unauthorized. No token provided.`); `wp-json` retorna HTTP 403; feed RSS sem cartas. |
| Absolute Investimentos | Principal | `https://www.absoluteinvestimentos.com.br/fundos/` | Sem página pública de cartas (`/cartas/` 404, `wp-json/wp/v2/*` 404); apenas regulamentos e lâminas comerciais. |
| Vinci Compass | Principal | `https://www.vincicompass.com/negocios/acoes` | Sem cartas públicas em HTML; documentos em `vinciinstitucionalprd.blob.core.windows.net` falham no `robots.txt` (HTTP 400). |
| Pátria Investimentos | Principal | `https://www.patria.com/en/knowledge-and-insights/` | Portal global Next.js sem índice público de cartas de RV Brasil (apenas 1 PDF institucional). |
| Kadima Asset | Principal | `https://www.kadimaasset.com.br/biblioteca/` | Carta trimestral hospedada em `cdn-sites-assets.mziq.com`, cujo `/robots.txt` retorna HTTP 403 (`permite=False`); biblioteca usa `apicatalog.mziq.com` (401 sem token). |
| Sparta | Principal | `https://www.sparta.com.br/cartas-mensais/` | **Exclusivamente crédito privado / renda fixa** (`CartaMensal_202512.pdf` inspecionado: 10 págs, fundos Sparta Top/Max/Deb Inc/Prev, zero seção ou fundo de ações/RV). |
| Gávea Investimentos | Reserva | `https://www.gaveainvest.com.br` | Sem cartas públicas no site (`/cartas/` 404, `wp-json/wp/v2/types` 403). |
| Garde Asset | Reserva | `https://www.garde.com.br` | Falha TLS (`SSLV3_ALERT_HANDSHAKE_FAILURE`). |
| Vinland Capital | Reserva | `https://www.vinlandcap.com/documentos` | SPA sem links públicos de cartas (`1.9 KB` de shell HTML; foco em documentos regulatórios/crédito). |
| SulAmérica Investimentos | Reserva | `https://www.sulamericainvestimentos.com.br/fique-por-dentro/palavra-do-gestor/` | `robots.txt` retorna HTTP 503 persistentemente (`permite=False`). |
| Icatu Vanguarda | Reserva | `https://www.icatuvanguarda.com.br/relatorios` | Next.js App Router sem URL direta de PDF/API pública exposta no HTML/chunks estáticos (metadados RSC sem endpoint público de download). |
| BB Asset | Reserva | `https://www.bbasset.com.br/conteudo/` | Listagem via MZiQ filemanager sem links estáticos (`wp-json` 403, `apicatalog.mziq.com` 401 sem token, RSS sem cartas). |
| Caixa Asset | Reserva | `https://www.caixaasset.com.br` | DNS inexistente (`Name or service not known`). |
| Inter Asset | Reserva | `https://www.interasset.com.br` | Sem página pública de cartas de gestão (apenas link institucional para blog). |
| Genial Gestão | Reserva | `https://www.genialgestao.com.br/` | Apenas documentos regulatórios/compliance em `/documents/` (sem cartas públicas). |
| ASA Investments | Reserva | `https://www.asainvestments.com.br` | Certificado TLS expirado (`CERTIFICATE_VERIFY_FAILED`). |
| Giant Steps | Reserva | `https://www.gscap.com.br` | HTTP 429 no `/robots.txt` e na raiz (rate limit/bloqueio imediato). |
| Canvas Capital | Reserva | `https://www.canvascapital.com.br/conteudo/comunicacoes/` | Listagem via MZiQ `apicatalog.mziq.com/filemanager` exige token (`401`); `wp-json` retorna 403; RSS sem cartas. |
| Porto Asset | Reserva | `https://www.portoasset.com.br/relatorios-economicos/` | Listagem via MZiQ `apicatalog.mziq.com/filemanager` exige token (`401`); `wp-json` retorna 403; RSS sem cartas. |
| Daycoval Asset | Reserva | `https://www.daycoval.com.br/investimentos/daycoval-asset` | `www.daycovalasset.com.br` com erro TLS/DNS; página no banco sem índice público de cartas de gestão. |
| Bocom BBM | Reserva | `https://www.bocombbm.com.br` | HTTP 403 no `/robots.txt` e na raiz. |
| Somma Investimentos | Reserva | `https://www.sommainvestimentos.com.br/carta-do-gestor/` | Links de PDF apenas em variável JS inline (`pdfUrl:`), sem `<a href>` (0 achados em `ListaHTML`), e `wp-json/wp/v2/media` retorna HTTP 403. |
| Capitânia | Reserva | `https://capitaniainvestimentos.com.br/relatorios/` | **Exclusivamente crédito privado, FIIs e FIAGRO** (`relatorio-mensal-202611.pdf` inspecionado: 33 págs, sem fundos de ações/RV). |
| Gap Asset | Extra BR | `https://www.gapasset.com.br` / `https://gapasset.com.br` | Hostname mismatch no certificado TLS (`www`) e timeout sem `www`. |
| RPS Capital | Extra BR | `https://www.rpscapital.com.br/cartas-gestao` | Todos os arquivos (cartas e regulamentos) usam `/Download.aspx?Arquivo=<base64>` sem distinção na URL que permita filtrar lixo regulatório de forma determinística. |
| Kinitro Capital | Extra BR | `https://www.kinitro.com.br` | Site institucional mínimo (`2.1 KB`) sem cartas públicas. |
| Solana Capital | Extra BR | `https://solanacapital.com.br/` | Integrada ao modelo multimesas da Itaú Asset; sem índice próprio de cartas públicas. |
| Paineiras Investimentos | Extra BR | `https://www.paineirasinvestimentos.com.br` | `Network is unreachable`. |
| Ventor Investimentos | Extra BR | `https://www.ventorinvestimentos.com.br/ventor-acoes-fia/` | PDF `Relatorio-Comercial-Ventor-Acoes-FIF-26-11.pdf` é apenas lâmina comercial sem comentário mensal de gestão. |
| Fator Asset | Extra BR | `https://www.fator.com.br` | Apenas demonstrações financeiras e políticas no portal institucional (sem cartas públicas de gestão). |
| BV Asset / Mirae / Legan / Murano | Extra BR | Domínios institucionais | DNS inexistente (`Name or service not known`). |
| Warren Asset / Mapfre Investimentos | Extra BR | `https://warren.com.br/asset/` / `https://www.mapfre.com.br/para-voce/investimentos/` | Páginas comerciais sem índice público de cartas de gestão de ações. |

## Limitações e pendências

- Na branch atual (`mission/115` antes do merge de t1/#124), `registro.carregar_versionado()` ainda carrega apenas `registro.json`. O catálogo `catalogo/br_institucionais.json` já foi validado contra o schema `gestoras-1`, compatibilizado com os adaptadores existentes e testado em união com `registro.json` (sem colisões de `slug` ou `fonte.id`); após o merge de t1, `carregar_versionado()` passará a carregá-lo automaticamente.
- Os campos `cnpj_gestora` permanecem vazios (`[]`) para preenchimento consolidado pela t5 junto com `veiculos.json` (CVM).
- Aceite operacional (coleta recorrente, backfill desde `2025-01` e `investir-gestoras fontes saude` em produção) **aguarda integração e operador**, conforme regras do repositório.
