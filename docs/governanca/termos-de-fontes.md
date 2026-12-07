# Termos de uso das fontes de mercado (M3 / #87)

Consulta **2026-12-05 (UTC)** a páginas públicas oficiais, sem chave, conta,
chamada a API de cotações nem serviço pago. Continuação do levantamento
[issue #10](../missoes/issue-7/t3.md) e
[sondas de 04/12](../evidencias/issue-10/sondas.md).
Disponibilidade pública, HTTP 200 ou ausência de robots não equivalem a
autorização contratual de coleta, retenção ou redistribuição. O resumo abaixo
é a decisão conservadora de uso no Investir, não parecer jurídico.

| Fonte | Condição oficial consultada (05/12/2026) | Limite e decisão |
|---|---|---|
| Fundamentus | [Página institucional](https://www.fundamentus.com.br/) lida: descreve consulta a indicadores, pesquisa, comparação por setor e exportação de balanços em planilha. Não oferece ali licença para coletor automatizado recorrente. Não localizei link de termos no menu institucional. Tentativas em [termos.php](https://www.fundamentus.com.br/termos.php) e [robots](https://www.fundamentus.com.br/robots.txt) devolveram HTTP 404 também nesta consulta direta; não foi possível ler termos autorizando automação. | Cota e direitos de uso automatizado **não comprovados**. Limite efetivo padrão **zero** chamadas. Aguardar autorização específica do provedor, incluindo frequência/escopo e retenção. Não inferir permissão por uso pessoal ou pelo download de planilha. |
| Yahoo Finance (Chart) | [Termos gerais em português](https://legal.yahoo.com/br/pt/yahoo/terms/otos/index.html), seção 5 (item sobre acesso/coleta automatizada), lido no texto oficial por GET HTTP 200 após busca: coleta automática em qualquer finalidade requer permissão prévia expressa. [Versão EUA](https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html), mesmo requisito. [Termos de API](https://legal.yahoo.com/us/en/yahoo/terms/product-atos/apitnc/index.html), item 4(A), restringem meios automáticos fora das APIs autorizadas; cláusula conferida na página oficial por GET HTTP 200. Não encontrei contrato que cubra `query1.finance.yahoo.com/v8/finance/chart`. | Limite de uso automatizado autorizado para esse endpoint não demonstrado: **zero** na pesquisa por padrão, até permissão expressa e cota documentada. Sem promessa de que cache de 12 h ou chamada mensal seja permitido. A lacuna legada do Radar (abaixo) precisa ser tratada antes de promover. |
| brapi | [Termos de uso](https://brapi.dev/legal/terms-of-use) (última atualização indicada: 07/06/2025), seções 2–4, lidos integralmente: licença de API e dados restrita ao plano, revogável e não transferível; vedadas revenda/redistribuição, serviço público concorrente e extrapolação de cota; chave confidencial. [FAQ oficial](https://brapi.dev/faq/) e [cota/concorrência](https://brapi.dev/faq/tem-algum-limite), lidos: plano gratuito, 1.000 req por ciclo mensal, 1 ticker por chamada, até 3 meses de histórico, atraso cerca de 30 min, 1 requisição simultânea. Sandbox sem chave só para quatro ativos, até 20 req/min/IP. | API documentada para uso condicionado, não é licença de redistribuição de dados de bolsa ([FAQ](https://brapi.dev/faq/) afirma não ser distribuidora licenciada B3). **Não há coletor brapi no checkout**, logo zero chamadas. Futuro uso privado no gratuito deve respeitar teto de 1.000/ciclo (reset na renovação), cache, concorrência 1, evitar retries em 429; sem upgrade automático. Nenhum plano pago aprovado. |
| GDELT (API DOC 2.0) | [Página "About"](https://www.gdeltproject.org/about.html) do projeto: os conjuntos de dados do GDELT ficam disponíveis para uso ilimitado e irrestrito, acadêmico, comercial ou governamental, sem custo, pedindo citação da fonte. `api.gdeltproject.org/robots.txt` devolve 404 (sem veto, RFC 9309); `www.gdeltproject.org/robots.txt` só veta `/data/`. A API pede no máximo uma consulta a cada 5 s (responde 429 acima disso). Consulta de 06/12/2026. | **Fora de uso desde 06/12/2026**: a API responde 429 em série ao IP de nuvem do servidor. Antes: substituía o RSS do Google Notícias, cujo robots.txt veta `/rss` para todos os robôs desde 05/12/2026. Uso: só títulos, links e datas de notícias (pista `lead` ou contagem por papel), sem guardar o texto das matérias. Ritmo de 12 s entre consultas, uma nova tentativa 60 s após 429 e suspensão na rodada após 2 recusas seguidas (`radar/coletor._get_gdelt`). Sem chave nem plano pago. |
| RSS das publicações (Brazil Journal, InfoMoney, Money Times, Seu Dinheiro, E-Investidor, Exame) | Feeds RSS públicos que as próprias publicações oferecem para leitores e agregadores; o coletor confere o robots.txt de cada domínio antes de baixar (`radar/coletor._conteudos_noticias`) e pula o que estiver vetado. Consulta de 06/12/2026. | Substitui GDELT e Google Notícias. Cada feed é baixado uma vez por rodada e os termos de busca (gestoras e papéis vigiados) são procurados localmente nos títulos e resumos. Guarda só título, link e data, sem o texto das matérias. Sem chave nem custo. |
| Bluesky AppView pública (`public.api.bsky.app`, `app.bsky.feed.getAuthorFeed`) | Endpoint público sem login do protocolo AT / Bluesky consultado em 06/12/2026 com `investir-pessoal/0.1`. `https://public.api.bsky.app/robots.txt` respondeu HTTP 200 permitindo o caminho e sem veto a IA. Leitura restrita a perfis públicos curados em `bluesky_autores` (`padrao.json`). | Sem chave, sem login e sem contornar `searchPosts` (que exige autenticação opcional via `INVESTIR_BSKY_*`). Coleta apenas metadados, texto curto e link público de posts originais, com janela de 7 dias e cota semanal (teto 5 itens/autor/semana), como `discussao`. Não coleta perfis privados nem usa pontes não oficiais. |
| Novos feeds RSS/Atom públicos de opinião (podcasts, newsletters/blogs em domínio próprio, blogs/insights de gestoras, colunas/portais BR e Mastodon RSS) | Sondagem ao vivo em 06/12/2026 sobre 59 novos feeds cadastrados em `padrao.json` usando `investir-pessoal/0.1` (`permissao.UA`), `permissao.ler_robots()`, `permissao.caminho_permitido()` e `feeds.ler_feed()`. Na sondagem inicial, todos devolveram HTTP 200 com XML RSS/Atom válido e sem veto de caminho no `robots.txt` (ou `robots.txt` 404, permitido pela RFC 9309, como `pox.globo.com`). Fontes com 403 (`*.substack.com`, Alpha Architect, Stratechery etc.), erro em `robots.txt` (Transistor/Acquired, Libsyn `rss.libsyn.com`) ou `Disallow` (Naked Capitalism, `blog.genialinvestimentos.com.br/feed/`) foram descartadas. Na revisão #137, mais dois podcasts (Value Investing with Legends e Rational Reminder) foram removidos por robots.txt indisponível; 57 feeds permanecem. | Uso estritamente conservador: guarda apenas título, resumo curto (até 600 caracteres), data e link público como `lead` (pista), com cota semanal de 5 itens por fonte e janela de 7 a 30 dias, sem baixar o corpo completo das páginas, sem contornar login ou paywall e **sem envio automático a modelos (`llm=false`)**. Essa restrição vale inclusive para domínios cujo `robots.txt` declara veto a agentes de IA (ex.: Megaphone, NeoFeed, InvestNews, Exame, Abnormal Returns, Net Interest, Rational Walk, Versa Asset e `econtwitter.net`): o Radar armazena somente metadados públicos do feed para leitura humana. |
| X (API oficial v2, pay-per-use) | [Preços](https://docs.x.com/x-api/getting-started/pricing) e [contrato pay-per-use](https://docs.x.com/developer-terms/ppu-agreement) lidos em 07/12/2026: US$ 0,005 por post e US$ 0,010 por usuário devolvidos, deduplicados por dia UTC; assinaturas não dão cota. Contrato proíbe uso comercial (III.B), treinar ou ajustar modelo com o conteúdo (III.A(k)) e contornar limites (III.D); pede apagar conteúdo em 24 h a pedido do X ou do autor (IV.B). | Uso pessoal, não comercial, atrás do Access. Só API oficial com token do mantenedor; nada de raspagem. Guarda texto até 600 caracteres, data, link e engajamento por post de perfis escolhidos; não envia a LLM automaticamente nem usa para treino. Teto local `INVESTIR_X_TETO_USD` mais teto no console. Pedido de remoção: apagar pela chave `x:post:<id>` no radar.sqlite. |

## Guardas e degradação no código

- **Fundamentus:** os três acessos (`resultado.php`, `fii_resultado.php`,
  `detalhes.php`) só podem ir à rede se
  `INVESTIR_FUNDAMENTUS_AUTORIZADO` for exatamente `1`. Ausente, vazio ou
  outro valor não habilita. A flag é confirmação do operador de autorização
  real, não a autorização em si. O coletor não abre cliente nem busca setores
  mesmo com `--setores`. O guardião em `mercado/fundamentus.py` protege também
  chamadas diretas. Ações/FIIs/setores ficam com motivo explícito no resultado.
  O esquema histórico de `coletas` não aceita um estado "desabilitado": esses
  insumos essenciais indisponíveis são registrados como `erro` com motivo
  fixo, sem migração. Cotação COTAHIST, técnico, CVM e demais fontes continuam
  independentes. A coleta global fica parcial se houver dados úteis, erro se
  não houver; não renova último sucesso integral. Notas antigas permanecem
  legíveis, mas não ficam aptas por cache, inclusive cache do mesmo pregão.
  ETFs podem usar só dados técnicos válidos. A [saúde da M1](../saude-operacional.md)
  e o aviso de coleta incompleta em Mercado refletem a lacuna após a rodada,
  sem mudar guardas de RV. Até a primeira rodada com o novo código, a saúde
  continua retratando as execuções registradas anteriormente.
- **Yahoo da pesquisa:** `pesquisa/mercado.py:preco_yahoo` exige
  `INVESTIR_YAHOO_AUTORIZADO` exatamente `1` antes até de consultar cache;
  caso contrário levanta falta explícita de preço para o dossiê, não retorna
  zero nem um dado antigo como atual. Somente após prova de permissão o
  mantenedor pode autorizar a flag e conferir retenção/cota do contrato.
- **Yahoo no Radar (protegido na revisão t5):** `radar/historico.py:IBOV_URL`
  e `radar/coletor.py:rodar_historico` agora exigem flag específica
  `INVESTIR_RADAR_YAHOO_AUTORIZADO` exatamente igual a `1` (separada de
  `INVESTIR_YAHOO_AUTORIZADO` da pesquisa) antes de consultar o Yahoo. Por
  padrão, nenhuma requisição ao Yahoo é enviada, o Ibovespa aparece como lacuna
  explícita (*Yahoo desativado*) com status `parcial` (sem renovar sucesso
  pleno nem fabricar benchmark), e a coleta de carteiras CDA, cotas CVM e CDI
  continua operando normalmente. **Aguarda mantenedor** caso deseje autorização
  expressa ou migração ao benchmark da ADR 004 na conciliação com `origin/main`.
- **brapi:** o item de cota no [SPEC](../../SPEC.md) é uma meta ainda aberta,
  não implementação. Não criar credencial, conta, cliente ou coleta simulada
  contra o serviço; uma futura integração exige guarda de cota testada com
  fixture, autorização de escopo e revisão dos termos na data de ativação.

As flags são configuração privada externa ao Git, sempre desligadas no
checkout. Não alterar units nem configuração real da VPS nesta missão.
Revalidar as condições quando forem alteradas, antes de habilitar fontes ou
publicar dados. As provas offline de bloqueio e degradação estão em
`tests/test_mercado.py` e [evidências t4](../evidencias/issue-83/t4/README.md).
