# Evidências da issue #121 (Missão #116 / t3 — curadoria de fontes de opinião, Bluesky e Genial Analisa)

Verificação local em ambiente descartável (sem acesso à VPS, credenciais ou `$INVESTIR_HOME` real), em **2026-12-06**.

## Artefatos

- [Validação em sandbox descartável e sonda Bluesky AppView](validacao-sandbox.txt)
- [Suíte completa offline (`uv run pytest -q`), `git diff --check` e `scripts/checar_pr.py`](checagens.txt)

## Resumo da curadoria e validação ao vivo

### 1. Resolução de "Genial Analisa"
- `https://analisa.genialinvestimentos.com.br/feed/` (e alternativas `/rss.xml`, `/feed.xml`, `/atom.xml`, `/relatorios/feed/`) redireciona para HTML (`text/html`) sem `<link>` RSS/Atom; `robots.txt` lista apenas sitemaps.
- `https://blog.genialinvestimentos.com.br/robots.txt` veta explicitamente `Disallow: */feed/` e `Disallow: */atom/`.
- **Decisão:** entrada removida de `feeds` em `src/investir/radar/padrao.json`, nota `_analise` atualizada e descarte registrado em `docs/radar-fontes.md`. A cobertura de recomendações da Genial segue ativa via `google_news` (`Genial (análise)`) nas publicações RSS.

### 2. Fontes novas verificadas e cadastradas (75 no total)
Todas as fontes RSS/Atom foram verificadas com o User-Agent real do coletor (`investir-pessoal/0.1 (leitura de documento publico; uso pessoal)`), `permissao.ler_robots()`, `permissao.caminho_permitido()` e `feeds.ler_feed()`, além de execução real ponta a ponta via `INVESTIR_HOME=$(mktemp -d) uv run investir-radar feeds discussoes`:

- **Podcasts BR (`item: "lead"`, `max: 5`, `dias: 14`, `forca: 0.4`):** 8 novos (Os Economistas, Touros e Ursos, Macro Review, Kinea Investimentos, Mind Asset · Itaú Asset, Itaú Views, Radar do Investidor · BTG, Terraço Econômico).
- **Podcasts internacionais de value/alocação/macro (`item: "lead"`, `max: 5`, `dias: 14`, `forca: 0.4`):** 11 novos (Business Breakdowns, Invest Like the Best, We Study Billionaires, Value Investing with Legends, Masters in Business, Odd Lots · Bloomberg, Excess Returns, Animal Spirits, Rational Reminder, The Meb Faber Show, The Acquirers Podcast).
- **Newsletters, Substacks em domínio próprio e blogs independentes (`item: "lead"`, `max: 5`, `dias: 14` ou `30`, `forca: 0.4`):** 16 novos (3 BR: Paulo Gala, Terraço Econômico artigos, Dica de Hoje; 13 internacionais: Aswath Damodaran, Collaborative Fund, A Wealth of Common Sense, Of Dollars And Data, Abnormal Returns, TSOH Investment Research, Behind the Balance Sheet, Net Interest, Apricitas Economics, Clark Street Value, Rational Walk, Farnam Street, John H. Cochrane).
- **Blogs e insights públicos de gestoras (`item: "lead"`, `max: 5`, `dias: 14` ou `30`, `forca: 0.4`):** 12 novos (5 BR: Santa Fé Investimentos, Versa Asset, Tag Investimentos, Perfin, XP Expert · Economia; 7 internacionais: Oakmark Funds, Smead Capital Management, Miller Value Partners, Vulcan Value Partners, Lyrical Asset Management, Kailash Concepts, Verdad Research).
- **Portais e colunas de opinião BR sem `exigir_ticker` (`item: "lead"`, `max: 5`, `dias: 7`, `forca: 0.35`):** 9 novos (NeoFeed, Valor Investe, Valor · Opinião, Pipeline Valor, InfoMoney · Colunistas, Seu Dinheiro · Colunistas, Money Times · Colunas, InvestNews, Exame · Invest).
- **Mastodon RSS (`item: "lead"`, `max: 5`, `dias: 7`, `forca: 0.35`):** 3 novos em `econtwitter.net` (Tim Harford, Stephen Kirchner, Economic Thought).
- **Autores curados no Bluesky (`bluesky_autores`, `item: "discussao"`, `max: 5`, `dias: 7`, `forca: 0.35`):** 16 perfis verificados via `public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed` sem login (4 BR: Paulo Gala, Thais Carrança, InfoMoney Oficial, USP Economia; 12 internacionais: Nick Timiraos, Joey Politano, Bill McBride, Claudia Sahm, Jason Furman, Justin Wolfers, Mohamed El-Erian, Matt Levine, Joe Weisenthal, Robin Wigglesworth, FT Alphaville, Ben Carlson).

### 3. Desempenho na validação em sandbox descartável
- **Feeds RSS/Atom novos (59):** 59/59 com sucesso (`52` `sucesso_com_novidades`, `7` `sucesso_sem_novidades` válidas fora da janela recente, `0` falhas, `0` vetos de `robots.txt`). Total de `264` itens gravados no grupo `feeds` (`status=sucesso_com_novidades`).
- **Ajuste pontual em `src/investir/radar/feeds.py`:** fallback seguro de `<link>` para `<enclosure>` HTTP(S) em podcasts RSS sem `<link>` (destravando We Study Billionaires, Animal Spirits e The Meb Faber Show) e derivação de título legível a partir do texto do `<description>` em posts Mastodon sem `<title>`.
- **Autores Bluesky (16):** 16/16 responderam HTTP 200 na AppView pública (`public.api.bsky.app/robots.txt` HTTP 200, permitido, sem veto IA), sendo 14/16 com posts próprios nos últimos 7 dias e 16/16 nos últimos 30 dias.
- **Candidatas descartadas:** ~160+ candidatas RSS/Atom e dezenas de perfis Bluesky/Mastodon foram sondadas e descartadas por 403 (`*.substack.com`, Alpha Architect, Stratechery etc.), erro/veto de `robots.txt` (Transistor/Acquired, `rss.libsyn.com`/Capital Allocators, Naked Capitalism, `blog.genialinvestimentos.com.br`), 404 (Outliers Spreaker, GMO/RA/Man/Kinea/Real Investor etc.), timeout (Trígono, Wolf Street), encerramento (Yet Another Value), duplicata (Brazil Journal subcategorias) ou inatividade. Lista consolidada em `docs/radar-fontes.md`.

## Limitações, fronteira paralela e pendências

- **Fronteira paralela com `t1` (#119) e `t2` (#120):** esta branch saiu de `b98f4f1` (`origin/mission/116`) antes da integração de `t1` (`coletor.py`/`discussoes.py`) e `t2` (`dossie.py`/`web/radar.py`). Para evitar conflitos de merge, nenhum desses quatro arquivos foi alterado aqui.
  - Por esse motivo, na execução do sandbox nesta branch o grupo `discussoes` ainda usa o coletor anterior (sem `bluesky_autores`); os 16 handles foram validados diretamente contra `public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed`.
  - Em `tests/test_radar_fontes_padrao.py`, o teste das 6 categorias **com ticker** em `dossie.pautas()` e `GET /radar` roda incondicionalmente e passa; o teste das 6 categorias **sem ticker** em `dossie.vozes()` e `.rd-vozes` usa `xfail(condition=not _vozes_suporta_lead_e_autor(), strict=True)` e passa automaticamente a rodar em modo estrito sem `xfail` assim que `t2` (#120) for integrada em `mission/116`.
- **Revisão independente (`t4`) e aceite operacional (VPS):** após integração de `t1`, `t2` e `t3` na `mission/116`, a revisão `t4` deve validar o conjunto integrado (`bluesky_autores` no coletor e `.rd-vozes` no painel). Após deploy na VPS, **aguarda operador** rodar `investir-radar feeds discussoes` no servidor e confirmar a saúde real das fontes e do painel.
