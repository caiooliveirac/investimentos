# Fontes do Radar e Registro de Gestoras

Tudo aqui é gratuito, público e sem contornar login, paywall ou termos de uso. O projeto separa **fontes oficiais versionadas de gestoras** (ADR 004, `src/investir/gestoras/fontes/registro.json`) das **pistas/feeds do radar** (`src/investir/radar/padrao.json`).

## 1. Registro versionado de gestoras (ADR 004)

O registro de fontes oficiais vive em `src/investir/gestoras/fontes/registro.json`, validado por Pydantic (`investir.gestoras.fontes.modelo`). Após a expansão da missão #115 (somada à base original da missão #38), cobre **99 gestoras** (**76 brasileiras** e **23 internacionais**) e **97 fontes** mapeadas:

- **Cobertura consolidada:** **82 gestoras com fonte ativa e verificada** (**84 fontes ativas**: 64 gestoras brasileiras / 66 fontes e 18 gestoras internacionais / 18 fontes), **13 gestoras pausadas/vetadas** (13 fontes com `estado="pausada"`, `permissao.estado="vetada"`, `retencao="metadados"` e `llm=false`: 8 brasileiras e 5 internacionais) e **4 gestoras brasileiras sem arquivo público** (`arx`, `tarpon`, `tempo`, `truxt`).
- **Permissão explícita por fonte:** nenhuma fonte entra em coleta sem `estado="ativa"` e `permissao.estado="verificada"` (com `robots_url`, `verificado_em` e `verificado_por`).
- **Respeito a `robots.txt` e termos:** o coletor relê `robots.txt` por host em cada rodada, usa user-agent identificável sem dados pessoais (`investir-pessoal/0.1 (leitura de documento publico; uso pessoal)`), respeita `Crawl-delay` e intervalo mínimo por host (`>= 5s`, `>= 10s` para `dados.cvm.gov.br`), e pula fontes cujo `robots.txt` bloqueie o caminho ou vete agentes de IA.
- **Três níveis de retenção:**
  - `integral` (**63 fontes ativas**): bytes e texto em `$INVESTIR_HOME/teses/artefatos/` via `teses.evidencia.guardar`.
  - `efemera` (**21 fontes ativas**): bytes e texto retidos por no máximo 7 dias (ou até a leitura), depois expurgados mantendo `<sha>.json`, hash, link e trechos citados (ex.: Sharp, Alaska, Perfin, Kapitalo, Bradesco Asset, Santander Asset, Arbor, Lindsell Train).
  - `metadados` (**13 fontes pausadas/vetadas**): apenas título, URL e data, sem download de corpo e sem envio a modelo (`llm=false`). Usado para notícias e fontes com restrição de IA/termos.
- **Adaptadores e parser de datas EN/PT:** além de `lista_html`, `wp_posts`, `wp_media`, `json_indice`, `graphql`, `rss`, `url_fixa` e `manual`, o motor suporta o adaptador **`sitemap_xml`** (`<urlset>`, `<sitemapindex>`, `.xml.gz` via stdlib, `<lastmod>` e extração em 2 etapas `extrair_pdf_da_pagina`). `lista_html` suporta filtros de título, `base_url` e extração de PDF em 2 etapas (com teto seguro de itens por rodada); `json_indice` suporta `script_id` (ex.: `__NEXT_DATA__`), paginação, filtros regex e `POST` seguro com verificação de `robots.txt`/anti-SSRF; `rss` suporta `extrair_pdf` com fallback HTML; e `datas.py` extrai referências em português e inglês (`Q1–Q4`, `H1/H2`, `Month DD, YYYY`, `Mid-Year`, `Year-End`, `Annual Letter`). `registro.carregar_versionado()` também tolera fragmentos modulares opcionais em `catalogo/*.json` quando presentes, mantendo `registro.json` como fonte canônica única.
- **Sobreposição (`$INVESTIR_HOME/radar.json`):** a chave `gestoras_fontes` sobrepõe por `id` de fonte (`desativar`, `ajustes`, `fontes`, `gestoras`). `ajustes` nunca altera `permissao`, `retencao` nem `llm`; relaxar política em relação ao versionado exige `permissao.autorizacao`. Overlay inválido não derruba a coleta (cai no registro versionado e registra o erro em `tentativas`).
- **Descoberta autônoma auditável:** `investir-gestoras fontes descobrir` grava candidatas em `$INVESTIR_HOME/gestoras/fontes.sqlite` (`descobertas`) com agente, URL de origem, regra (`link_no_site_oficial`, `sitemap`, `wp_api`, `cadastro_cvm`, `agregador_manual`, `manual`) e data. Nunca ativa fonte sozinha; a promoção exige decisão humana (`promover --por <quem>`).

## 2. Classificação: fonte primária × entrevista × notícia (lead)

- **Fonte primária (`classe="primaria"`):** carta ou relatório oficial publicado pela própria gestora.
- **Entrevista/transcrição (`classe="entrevista"`):** apenas com transcrição da própria gestora ou canal autorizado com permissão verificada.
- **Notícia (`classe="noticia"`):** notícias buscadas localmente no RSS das próprias publicações (Google Notícias veta `/rss` no robots.txt e o GDELT recusa o IP de nuvem), podcasts sem transcrição autorizada e vídeos no YouTube entram no radar como **`tipo="lead"` ("Pista")**, nunca como `"carta"`, com cota semanal de 5 itens por fonte e `llm=false`.

## 3. CLI `investir-gestoras`

### Fontes e ingestão

```bash
# Validar registro versionado e overlay ($INVESTIR_HOME/radar.json)
investir-gestoras fontes validar

# Listar as 99 gestoras e suas fontes
investir-gestoras fontes listar

# Coleta recorrente (todas as fontes ativas ou filtradas por slug)
investir-gestoras fontes rodar --max-min 30
investir-gestoras fontes rodar --gestora guepardo --gestora squadra --lote 5

# Backfill retomável em lotes (janela configurável, padrão 3-5 anos / 2021-12)
investir-gestoras fontes backfill --desde 2021-12 --lote 20 --max-min 40
investir-gestoras fontes backfill --gestora ip-capital --desde 2021-12 --lote 10

# Saúde por fonte, documentos coletados e empresas/tickers detectados no corpo
investir-gestoras fontes saude
investir-gestoras fontes documentos --gestora guepardo --limite 20
investir-gestoras fontes ver <doc_id>
investir-gestoras fontes empresas --ticker PRIO3

# Expurgo de cópias efêmeras (>7 dias ou já lidas)
investir-gestoras fontes expurgar

# Anexar documento local manualmente (adaptador manual)
investir-gestoras fontes anexar carta.pdf --gestora dynamo --data 2026-11-11 --titulo "Carta 131"

# Descoberta auditável e promoção humana (imprime JSON pronto para colar no registro/overlay)
investir-gestoras fontes descobrir --gestora guepardo --semear-t2
investir-gestoras fontes descobertas
investir-gestoras fontes registrar-descoberta --nome "Gestora X" --url https://... --origem https://... --por caio
investir-gestoras fontes promover <id> --por caio --decisao verificada --motivo "site oficial verificado" --restricao nenhuma

# Reclassificação opcional de notícias antigas do radar (de carta -> lead)
investir-gestoras fontes reclassificar-noticias                 # apenas lista (somente leitura)
investir-gestoras fontes reclassificar-noticias --aplicar       # exige backup recente (<24h)
investir-gestoras fontes reclassificar-noticias --reverter <pasta-backup>/reclassificados.json
```

### Backup consistente (SQLite Backup API)

```bash
investir-gestoras backup criar                    # gera $INVESTIR_HOME/backups/<ts>/ + manifesto.json
investir-gestoras backup verificar <pasta>        # confere sha256 e PRAGMA integrity_check
investir-gestoras backup restaurar <pasta>        # simula restauração (dry-run)
investir-gestoras backup restaurar <pasta> --confirmar
```

## 4. Feeds do Radar (`src/investir/radar/padrao.json`)

| Fonte | Como | Tipo no feed |
|---|---|---|
| Notícias por gestora/gestor (21 buscas, RSS das publicações) | Termos procurados nos feeds de Brazil Journal, InfoMoney, Money Times, Seu Dinheiro, E-Investidor e Exame, 7 dias, teto 5/semana | `lead` |
| Notícias por papel vigiado (até 15, RSS das publicações) | Mesmos feeds, ticker ou nome de pregão no título/resumo, 2 dias, 1 ideia/dia | `discussao` |
| Podcasts BR (10: Market Makers, Stock Pickers, Os Economistas, Touros e Ursos, Macro Review, Kinea Investimentos, Mind Asset · Itaú Asset, Itaú Views, Radar do Investidor · BTG, Terraço Econômico) | RSS do podcast, 14 dias, teto 5/semana (sem transcrição autorizada) | `lead` |
| Podcasts internacionais de value/alocação/macro (9: Business Breakdowns, Invest Like the Best, We Study Billionaires, Masters in Business, Odd Lots · Bloomberg, Excess Returns, Animal Spirits, The Meb Faber Show, The Acquirers Podcast) | RSS do podcast, 14 dias, teto 5/semana; feeds sem `<link>` no item usam o `<enclosure>` oficial do episódio | `lead` |
| Newsletters, Substacks em domínio próprio e blogs independentes (16: Paulo Gala, Terraço Econômico, Dica de Hoje; Aswath Damodaran, Collaborative Fund, A Wealth of Common Sense, Of Dollars And Data, Abnormal Returns, TSOH Investment Research, Behind the Balance Sheet, Net Interest, Apricitas Economics, Clark Street Value, Rational Walk, Farnam Street, John H. Cochrane) | RSS/Atom público verificado com `permissao.UA` e `robots.txt`, 14 ou 30 dias, teto 5/semana | `lead` |
| Blogs e insights públicos de gestoras (12: Santa Fé Investimentos, Versa Asset, Tag Investimentos, Perfin, XP Expert · Economia; Oakmark Funds, Smead Capital Management, Miller Value Partners, Vulcan Value Partners, Lyrical Asset Management, Kailash Concepts, Verdad Research) | RSS/Atom oficial da gestora/equipe econômica, 14 ou 30 dias, teto 5/semana (metadados/resumo curto, sem corpo completo nem LLM) | `lead` |
| Portais e colunas de opinião BR (9: NeoFeed, Valor Investe, Valor · Opinião, Pipeline Valor, InfoMoney · Colunistas, Seu Dinheiro · Colunistas, Money Times · Colunas, InvestNews, Exame · Invest) | RSS público sem `exigir_ticker` (sem duplicar URLs já existentes), 7 dias, teto 5/semana | `lead` |
| Mastodon RSS de economistas (3 em `econtwitter.net`: Tim Harford, Stephen Kirchner, Economic Thought) | RSS público de perfil (`/@usuario.rss`), 7 dias, teto 5/semana; posts sem `<title>` usam o início do texto | `lead` |
| Bluesky por autor (`bluesky_autores`, 16 perfis curados: 4 BR — Paulo Gala, Thais Carrança, InfoMoney Oficial, USP Economia — e 12 internacionais — Nick Timiraos, Joey Politano, Bill McBride, Claudia Sahm, Jason Furman, Justin Wolfers, Mohamed El-Erian, Matt Levine, Joe Weisenthal, Robin Wigglesworth, FT Alphaville, Ben Carlson) | AppView pública `public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed` sem login, 7 dias, teto 5/semana; busca por ticker (`searchPosts`) continua opcional com `INVESTIR_BSKY_*` | `discussao` |
| Verde, Encore, Kapitalo, Ibiuna (YouTube) | RSS do canal, sem transcrição autorizada | `lead` |
| XP Asset, Clube do Valor, Fundamentei, Tiago Reis, Investidor Sardinha | RSS do canal, só com ticker | `discussao` |
| Brazil Journal | RSS, 3 dias, só com ticker | `mercado` |
| Casas de análise: BTG, XP, Itaú BBA, Bradesco BBI, Safra, Genial, Empiricus, bancos estrangeiros (busca nas publicações) e Money Times, InfoMoney, Seu Dinheiro (RSS) | só com ticker e verbo de recomendação (eleva, rebaixa, preço-alvo, inicia cobertura); a fonte vira o nome da casa citada | `analise` |
| Oaktree, Berkshire | página de cartas | `carta` |
| Dynamo (cartas) | índice de links/títulos apenas (política ADR 004: sem corpo/LLM) | `carta` |
| CVM CDA (17 gestoras), SEC 13F (7 gurus), fatos relevantes | ver README | `gestora`/`guru`/`fato` |

Sem canal oficial verificado (dez/2026): SPX (canal sem vínculo comprovado), Guepardo, Genoa, Dynamo, Squadra,
Absolute, Legacy. Eles aparecem pelas entrevistas nos podcasts e pelo Google Notícias (sempre como `lead`).

## Saúde da coleta

O bloco **Fontes** em `/radar` separa a última tentativa da última coleta completa bem-sucedida.
Os seis grupos da CLI (`mercado`, `feeds`, `cda`, `13f`, `discussoes`, `historico`) têm
seu próprio registro em `radar.sqlite/coletas` ao concluir cada tentativa. Feeds, investidores 13F,
Bluesky, X, Google Notícias por papel e canais YouTube têm também registros individuais.

| Status persistido | Significado |
|---|---|
| `sucesso_com_novidades` | Coleta completa; novos itens (ou dados de histórico atualizados). |
| `sucesso_sem_novidades` | Consultas válidas sem itens novos, inclusive duplicatas; no histórico também indica verificação do mês já coletado. |
| `parcial` | Parte das consultas foi válida; há falhas ou lacunas explicitadas no detalhe. |
| `erro` | Nenhuma consulta aproveitável ou uma falha que invalida a coleta. |
| `desabilitada` | Não consultada: falta configuração, está desligada ou não há alvos. |
| `sem_comparaveis` | SEC 13F: índice consultado, mas menos de dois relatórios originais de períodos diferentes. Não é sucesso nem ausência de novidades. |

A SEC exige `INVESTIR_SEC_UA` em todo acesso vivo: somente o ambiente privado do operador é aceito,
não a chave antiga do radar.json. Identificação e e-mail devem estar em formato válido (ASCII),
sem valores de exemplo; isso não comprova a identidade/entrega do contato. Cache local permanece
consultável sem contato. A política `investir.sec_contato` sincroniza os consumidores da mesma
instalação (mesmo `INVESTIR_HOME`): intervalo mínimo de 0,25 s entre requisições, com lock no
descritor do diretório aberto para leitura, inclusive entre hosts, retries e redirects. Não há
novo arquivo ou permissão de escrita. O operador deve respeitar o teto agregado da SEC também
se houver outros clientes/instalações no mesmo IP.

X (API oficial, paga por uso) só roda com `INVESTIR_X_BEARER` em `/etc/investir/radar.env`, lendo os
perfis de `x_perfis` (padrao.json), e para no teto `INVESTIR_X_TETO_USD` (padrão US$ 10/mês). Para gastar
pouco (`radar/x.py`): cada @ é consultado uma única vez (US$ 0,01) e só entra se o nome conferir e tiver
seguidores mínimos; vários perfis vão numa busca recente com `from:a OR from:b`, sem repost/resposta e sem
`expansions` (que cobrariam o usuário a cada resposta); `since_id` por grupo faz cada post ser pago uma vez;
perfis falantes ficam no modo `papeis` (só posts com papel acompanhado ou cashtag). O teto é repartido pelos
dias restantes do mês e pelas rodadas do dia (`x_rodadas_dia`, 2), e cada página só é pedida se o pior caso
couber. Gasto do mês aparece no detalhe da subfonte `x` (`gasto_mes_usd`). O teto no console do X é a segunda trava.
A tela e o log mostram somente nomes de configuração e descrições
seguras de falhas, não mensagens brutas de exceção, URLs de configuração ou valores de variáveis.
Uma subfonte opcional desabilitada não invalida as consultas habilitadas de seu grupo.

A CLI `investir-radar [fonte ...]` imprime JSON com `status` geral e `fontes` (resultados por
grupo, incluindo `subfontes`). Algum resultado aproveitável — mesmo sem novidades — dá código 0;
se parte falhou ou não foi habilitada, o status geral é parcial. Só erros, ou só desabilitações,
dão código 1; se só há 13F sem comparáveis, também dá código 1. A falha não apaga itens já gravados. O CDA atualiza seus retratos em uma transação,
e o histórico não substitui uma série válida por série incompleta. Falhas de insumo exigem
nova tentativa no histórico; lacunas naturais de cobertura podem manter o ritmo mensal
quando ao menos metade das gestoras tem fundo localizado, sem marcar sucesso. Verificar um mês
já processado registra a tentativa (`sem_consulta`), mas não redata a última coleta válida.

### Comparação 13F no Radar

A seção **Gestores · SEC 13F** da visão padrão mostra emissor, CUSIP, movimento, peso das
posições consideradas, trimestre e data de entrega, além do link para o XML divulgado na SEC.
CUSIP não é ticker nem CIK; não se cria associação por nome ou semelhança de identificador.
A coleta compara dois originais `13F-HR` distintos no índice recente de cada gestor; revalida
as duas tabelas de posições antes de substituir os retratos e registra os dois trimestres,
datas de entrega e protocolos em `coletas`. A deduplicação conserva a triagem.

**Limitações:** emendas `13F-HR/A` não são aplicadas, inclusive republicações do período; essa
ressalva aparece também no detalhe da fonte. Não há busca em arquivos históricos de submissions.
Assim, menos de dois originais no índice recente significa falta de comparáveis. Resposta HTTP
de erro, índice inconsistente, tabela ilegível ou sem posições comparáveis são erros, não sinais
de venda. Só duas tabelas válidas sem sinal novo (inclusive sinais já registrados) geram
`sucesso_sem_novidades`; 13F antigos sem essa prova são lidos como não confirmados.
O 13F tem defasagem de publicação, e o sinal de aumento/redução usa quantidade e critérios de
materialidade (1% de peso e 25% de variação); não implica uma operação nos últimos dias nem
representa todo o patrimônio do gestor. Opções são excluídas.


### Contrato de leitura compartilhado

`investir.radar.base.saude_fontes(path=None, agora_em=None)` abre a base em somente leitura,
sem rede, sem migração nem criação de arquivo. Retorna `{"status": ..., "fontes": [...]}`:
o status da **base** é `ok` (consultável, não necessariamente saudável), `base_ausente` ou
`erro` (não consultável). Cada linha contém:

- `fonte`, `grupo` (grupo CLI), `status`, `detalhe` (texto seguro);
- `ultima_tentativa`, `ultimo_sucesso`: instante UTC ISO da tentativa, ou `None` se desconhecido;
- `cadencia_dias`, `limite_dias`, `antigo`: frequência esperada, idade máxima e sinalizador.

Mercado: por pregão (1 dia, com limite de 3 dias corridos para fins de semana);
feeds e discussões: 1 dia; CDA e histórico: 31 dias; 13F: 93 dias. Subfontes herdam a
cadência do grupo. Uma coleta válida fica marcada **Antigo** quando ultrapassa o limite,
ou quando a tentativa posterior não teve sucesso completo. Parcial não redata o sucesso
do grupo, mas as subfontes bem-sucedidas registram seus próprios sucessos. Trata-se de
frescor **da coleta no Radar**, não de uma certificação de data do documento, pregão ou cota.

Bases antigas preservam seus registros e IDs; o gravador amplia atomicamente o CHECK de
`coletas`, aceitando também os valores históricos `ok`/`vazio`. A leitura interpreta o
que é comprovável, sem transformar antigos vazios ambíguos em sucesso e sem expor detalhes
livres de erros legados. Grupos que não tinham registro de conclusão aparecem como
`legado` (resultado não confirmado), e fontes nunca registradas como `sem_tentativa`.
Esses dois estados são somente de leitura. A triagem de pesquisa não conta como coleta.

## Republicações da CDA (#89)

Radar e pesquisa usam a mesma política (`radar/cda_revalidacao.py`), configurada em
`$INVESTIR_HOME/radar.json`:

| Chave | Padrão | Regra |
|---|---:|---|
| `cda_revalidacao_meses` | 9 | Competência mais recente do índice e oito competências anteriores, inclusive lacunas de calendário. |
| `cda_revalidacao_dias` | 7 | A partir da última confirmação por GET/SHA-256, baixa novamente os meses dentro da janela, mesmo se os metadados HTTP forem iguais. |
| `cda_meses` | 8 | Janela de comparação/cache solicitada pelo Radar; a coleta mantém pelo menos a janela de revalidação mais um mês de base. |

O prazo assumido é de até 180 dias de sigilo para ações, conforme a
[Resolução CVM 175, Anexo Normativo I, art. 22, §4º, II](https://conteudo.cvm.gov.br/legislacao/resolucoes/resol175.html).
Nove competências dão margem à publicação e à cadência. Reduzir a janela pode perder
republicações sem metadados alterados. As duas rotinas verificam o índice e consultam HEAD
nos meses conhecidos ainda disponíveis que não estejam vencidos na janela. ETag,
Last-Modified e Content-Length diferente são indícios para GET imediato; comprimento igual
não prova igualdade. A confirmação é sempre pelo SHA-256 do ZIP integral baixado. O HEAD
não reinicia a cadência da conferência por hash.

Fora da janela, só há GET diante de mudança detectada, exceto primeira extração, uma
reextração por mudança de configuração/parser ou o bootstrap único de versão legada sem
baseline HTTP. O Radar mantém extratos pequenos dos meses já vistos para recomparar com
os vizinhos mesmo após a saída do ZIP do cache. Pesquisa guarda só o extrato e a referência
ao artefato. As bases são independentes; compare os hashes, não suponha que duas rotinas
executadas em dias diferentes viram a mesma versão. Sem validadores confiáveis, uma revisão
de mesmo tamanho fora da janela não é detectável por HEAD; meses removidos do índice mensal
não são buscados nos arquivos HIST nesta política.

As tabelas aditivas `cda_extratos` e `cda_versoes` mantêm competência, hash, número da
versão, assinatura da extração, primeira extração, extração da versão atual e última revalidação
por GET, em UTC. A versão cresce quando muda o hash ou a assinatura do extrato. O esquema
original de `carteiras` e `cda_meses` continua válido; data legada não comprovável fica nula
(na pesquisa, recupera-se a data de coleta do artefato associado quando disponível).
O registro de versões conserva referências, não as antigas carteiras/ZIPs completos. A data de
competência é diferente da data de extração: **não há consulta point-in-time da CDA**.
Republicação e reextração legada aparecem rotuladas como reconstrução posterior.

O filtro de meses incompletos das PRs #59/#60 permanece: bloco 4 com menos da metade do
maior tamanho da base de comparação não entra nos pares. Validação estrutural dos membros
BLC_4/CONFID, competência, colunas, linhas e números, e guarda de contração abaixo de metade
do tamanho anteriormente válido protegem contra arquivos anômalos (também se uma
republicação faria um mês antes completo ficar parcial). Não são prova absoluta de cobertura.
Falha de download, extração ou transação não substitui os extratos válidos. O cache do Radar
só recebe arquivos validados após o commit. Um mês parcial estruturalmente válido pode ter
metadados sem produzir comparação. As ideias ainda não triadas são reconciliadas pelas
chaves estáveis; quando um par muda, as obsoletas saem, as revisadas mantêm ID se a chave
é a mesma e a segunda rodada idêntica não recria sinais. Decisões já triadas ficam intactas
como registros da versão então consultada.

## 5. Como o peso das fontes do radar se ajusta

Não esperamos meses de acompanhamento próprio. Cada fonte começa com um **peso** (0,8 a 1,2) que multiplica o sinal das
suas ideias no feed:

- **Gestoras: histórico público.** `investir-radar historico` pega o maior fundo de ações de cada gestora na CDA, lê a
  cota no Informe Diário da CVM e calcula o retorno ao ano em 1, 3 e 5 anos contra Ibovespa e CDI (BCB, série 12).
  Excesso médio de +5% a.a. sobre o Ibovespa vira peso 1,10; -5% a.a. vira 0,90. Roda uma vez por mês e aparece em
  "Histórico das gestoras" no /radar. O peso vale também para as notícias e vídeos da gestora.
  A seleção do fundo usa a CDA consultada, inclusive republicações; é retrospecto descritivo, não informação
  disponível à época. Uma versão CDA nova no cache permite refazer a seleção no mesmo mês.
- **Canais sem cota para medir:** peso inicial em `reputacao_inicial` no padrao.json, com o motivo. Entrevista com
  gestor pesa mais; quem vende assinatura ou mede alcance, e não acerto, pesa menos.
- **Placar próprio:** o retorno das ideias de cada fonte contra o BOVA11 desde o evento (/radar); para CDA, desde
  a coleta da versão do sinal, nunca desde a competência antes de se conhecer a divulgação. Revelações
  incertas de sigilo não contam como compra/venda. Quando uma fonte
  tiver 10+ ideias com 30+ dias, o placar próprio prevalece; fonte com placar negativo, ou que você descarta quase
  sempre, sai da lista. A troca é feita pelo Claude sem perguntar, porque nada aqui custa dinheiro.

O placar histórico atual (`investir-radar historico`) e `reputacao_inicial` permanecem ativos no radar conforme ADR 004 §4.1 (qualquer migração para o novo ranking fica atrás de chave de configuração desligada por padrão).

## Testado e descartado

- Agregadores (Quem Tem Boca Investe, Endurion, Ledge, Plutocrata): termos proíbem automação ou não possuem cartas; usados apenas para descoberta manual (`agregador_manual`).
- **Genial Analisa (removida de `padrao.json` em 06/12/2026):** `https://analisa.genialinvestimentos.com.br/feed/` (assim como `/rss.xml`, `/feed.xml`, `/atom.xml` e `/relatorios/feed/`) redireciona para a página HTML sem oferecer feed RSS/Atom; `blog.genialinvestimentos.com.br/robots.txt` veta explicitamente `*/feed/` e `*/atom/`. A cobertura de recomendações da Genial permanece via busca de notícias (`Genial (análise)`).
- **Substacks hospedados em `*.substack.com/feed`** (ex.: Brazil Stocks, Socratic Loop, O Investidor, Investidor em Valor, Suricato Investidor, Laboratório do Investimento, Brazil Investor, Doomberg, Neckar, Kyla Scanlon, Stay-At-Home Macro, Compounding Quality via `.substack.com`, Paul Krugman via `.substack.com`): devolvem HTTP 403 já no `robots.txt` para `permissao.UA`. Somente newsletters em domínio próprio com HTTP 200 e RSS válido foram cadastradas.
- **Podcasts testados e descartados (06/12/2026):**
  - *Outliers (XP)*: `spreaker.com/show/4330197/episodes/feed` devolve HTTP 404.
  - *Acquired*: `feeds.transistor.fm/robots.txt` devolve HTTP 400 (tratado como falha pelo parser de `robots.txt`).
  - *Capital Allocators*: `rss.libsyn.com/robots.txt` devolve HTTP 403 e `capitalallocators.libsyn.com/rss` devolve HTTP 404.
  - *Yet Another Value Podcast / Blog*: encerrou publicações em out/2026 ("Farewell").
  - *Like a Boss* e canais puramente motivacionais/varejo: fora do escopo editorial.
- **Blogs, portais e gestoras descartados na sonda ao vivo (06/12/2026):**
  - HTTP 403 no `robots.txt` ou no feed: Alpha Architect, 25iq, Stratechery, MicroCapClub, Conversable Economist, Novel Investor, Fundsmith, IMF Blog, Morningstar, Status Invest, Nord Research, Investing.com Brasil, Yubb.
  - Veto explícito em `robots.txt`: Naked Capitalism (`Disallow`), `blog.genialinvestimentos.com.br/feed/`.
  - Instabilidade/timeout ou 5xx/429 no `robots.txt`/feed: E-Investidor (subfeeds de colunas/mercado deram 503 em `robots.txt`), Trígono Capital (timeout recorrente), Wolf Street (timeout em `robots.txt`), Kovitz (timeout), Giant Steps (429 em `robots.txt`), Guide (503), Warren (504), Alaska e Ibiuna (500).
  - Sem RSS público válido (404 ou HTML): GMO Insights, Research Affiliates, Man Institute, Baillie Gifford, Oaktree Insights RSS, AQR, OSAM, Blog do IBRE (FGV), Kinea blog, Real Investor, Guepardo, HIX, Dahlia, Verde, Atmos, Encore, Genoa, IP Capital, Opportunity, Brasil Capital, Velt, BTG Content Research, Bloomberg Línea Brasil, NeoFeed subfeeds `/colunas/` e `/opiniao/`.
  - Feed vazio ou abandonado: Bogari RSS (parado em 2015), Constellation RSS (2020), Clube do Valor blog (2020), Equitas (2024), Squadra/Kapitalo/Legacy/Navi/Oceana/Sharp/Charles River/Gávea/Indie/Leblon/Miles/Turim/Vokin (`n=0`), Organon/Tarpon (apenas post padrão "Olá, mundo!"), InfoMoney `/mercados/` e `/economia/` (`n=0`).
  - Duplicata de feed já cadastrado: Brazil Journal `/categoria/colunas/feed/`, `/categoria/opiniao/feed/` e `/tag/opiniao/feed/` devolvem o mesmo conteúdo do feed principal `/feed/`.
  - Excluídos por política do produto: Seeking Alpha, Google Notícias (veta `/rss`), YouTube novo (veta `/feeds/videos.xml`), GDELT (429 em IP de nuvem), raspagem de X/Twitter e LinkedIn.
- **Perfis Bluesky e Mastodon descartados (06/12/2026):** contas sem posts próprios recentes (Tracy Alloway só reposts; Barry Ritholtz sem posts desde set/2026; Monica de Bolle desde out/2026; BNDES pausado desde jul/2026; IPEA/IBGE/FGV/CVM inativos), contas paródia ou pontes não oficiais (`.web.brid.gy`, `-bot.bsky.social`), e perfis Mastodon inativos ou 404 (Dean Baker parado em 2024, Arin Dube em 2023, Jason Furman em 2022, perfis de imprensa com `n=0`).
- XP Asset como canal de gestora: vídeos de produto; entra apenas quando cita papel.

### Rechecagem independente (#137, 06/12/2026)

Removidos Value Investing with Legends e Rational Reminder: na rodada descartável,
seus robots.txt ficaram indisponíveis e os feeds não foram consultados. Permanecem
57 novos RSS/Atom e 16 autores Bluesky (73 fontes novas), com consulta válida nessa
rodada. A indisponibilidade de robots de E-Investidor (fonte legada de notícias)
foi registrada como lacuna parcial nas buscas locais; não é novidade nem sucesso integral.
Veja [evidências da missão](evidencias/issue-116/README.md).
