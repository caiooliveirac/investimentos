# Fontes do Radar e Registro de Gestoras

Tudo aqui é gratuito, público e sem contornar login, paywall ou termos de uso. O projeto separa **fontes oficiais versionadas de gestoras** (ADR 004, `src/investir/gestoras/fontes/registro.json`) das **pistas/feeds do radar** (`src/investir/radar/padrao.json`).

## 1. Registro versionado de gestoras (ADR 004)

O registro de fontes oficiais vive em `src/investir/gestoras/fontes/registro.json`, validado por Pydantic (`investir.gestoras.fontes.modelo`), cobrindo 32 gestoras mapeadas na pesquisa da missão #38:

- **Permissão explícita por fonte:** nenhuma fonte entra em coleta sem `estado="ativa"` e `permissao.estado="verificada"` (com `robots_url`, `verificado_em` e `verificado_por`).
- **Respeito a `robots.txt` e termos:** o coletor relê `robots.txt` por host em cada rodada, usa user-agent identificável sem dados pessoais (`investir-pessoal/0.1 (leitura de documento publico; uso pessoal)`), respeita `Crawl-delay` e intervalo mínimo por host (`>= 5s`, `>= 10s` para `dados.cvm.gov.br`), e pula fontes cujo `robots.txt` bloqueie o caminho ou vete agentes de IA.
- **Três níveis de retenção:**
  - `integral`: bytes e texto em `$INVESTIR_HOME/teses/artefatos/` via `teses.evidencia.guardar`.
  - `efemera`: bytes e texto retidos por no máximo 7 dias (ou até a leitura), depois expurgados mantendo `<sha>.json`, hash, link e trechos citados (Sharp, Alaska, Perfin).
  - `metadados`: apenas título, URL e data, sem download de corpo e sem envio a modelo (`llm=false`). Usado para notícias e fontes com restrição de IA/termos.
- **Sobreposição (`$INVESTIR_HOME/radar.json`):** a chave `gestoras_fontes` sobrepõe por `id` de fonte (`desativar`, `ajustes`, `fontes`, `gestoras`). `ajustes` nunca altera `permissao`, `retencao` nem `llm`; relaxar política em relação ao versionado exige `permissao.autorizacao`. Overlay inválido não derruba a coleta (cai no registro versionado e registra o erro em `tentativas`).
- **Descoberta autônoma auditável:** `investir-gestoras fontes descobrir` grava candidatas em `$INVESTIR_HOME/gestoras/fontes.sqlite` (`descobertas`) com agente, URL de origem, regra (`link_no_site_oficial`, `sitemap`, `wp_api`, `cadastro_cvm`, `agregador_manual`, `manual`) e data. Nunca ativa fonte sozinha; a promoção exige decisão humana (`promover --por <quem>`).

## 2. Classificação: fonte primária × entrevista × notícia (lead)

- **Fonte primária (`classe="primaria"`):** carta ou relatório oficial publicado pela própria gestora.
- **Entrevista/transcrição (`classe="entrevista"`):** apenas com transcrição da própria gestora ou canal autorizado com permissão verificada.
- **Notícia (`classe="noticia"`):** Google Notícias, podcasts sem transcrição autorizada e vídeos no YouTube entram no radar como **`tipo="lead"` ("Pista")**, nunca como `"carta"`, com cota semanal de 5 itens por fonte e `llm=false`.

## 3. CLI `investir-gestoras`

### Fontes e ingestão

```bash
# Validar registro versionado e overlay ($INVESTIR_HOME/radar.json)
investir-gestoras fontes validar

# Listar as 32 gestoras e suas fontes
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
| Google Notícias por gestora/gestor (21 buscas) | RSS de busca, 7 dias, teto 5/semana | `lead` |
| Google Notícias por papel vigiado (até 15) | RSS de busca, 3 dias, 1 ideia/dia | `discussao` |
| Market Makers, Stock Pickers | RSS do podcast, 14 dias, teto 5/semana | `lead` |
| Verde, Encore, Kapitalo, Ibiuna (YouTube) | RSS do canal, sem transcrição autorizada | `lead` |
| XP Asset, Clube do Valor, Fundamentei, Tiago Reis, Investidor Sardinha | RSS do canal, só com ticker | `discussao` |
| Brazil Journal | RSS, 3 dias, só com ticker | `mercado` |
| Casas de análise: BTG, XP, Itaú BBA, Bradesco BBI, Safra, Genial, Empiricus, bancos estrangeiros (Google Notícias) e Money Times, InfoMoney, Seu Dinheiro, Genial Analisa (RSS) | só com ticker e verbo de recomendação (eleva, rebaixa, preço-alvo, inicia cobertura); a fonte vira o nome da casa citada | `analise` |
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

O 13F exige `INVESTIR_SEC_UA` (ou configuração SEC válida no radar.json); X continua desligado
sem `INVESTIR_X_BEARER`. A tela e o log mostram somente nomes de configuração e descrições
seguras de falhas, não mensagens brutas de exceção, URLs de configuração ou valores de variáveis.
Uma subfonte opcional desabilitada não invalida as consultas habilitadas de seu grupo.

A CLI `investir-radar [fonte ...]` imprime JSON com `status` geral e `fontes` (resultados por
grupo, incluindo `subfontes`). Algum resultado aproveitável — mesmo sem novidades — dá código 0;
se parte falhou ou não foi habilitada, o status geral é parcial. Só erros, ou só desabilitações,
dão código 1. A falha não apaga itens já gravados. O CDA atualiza seus retratos em uma transação,
e o histórico não substitui uma série válida por série incompleta. Falhas de insumo exigem
nova tentativa no histórico; lacunas naturais de cobertura podem manter o ritmo mensal
quando ao menos metade das gestoras tem fundo localizado, sem marcar sucesso. Verificar um mês
já processado registra a tentativa (`sem_consulta`), mas não redata a última coleta válida.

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

## 5. Como o peso das fontes do radar se ajusta

Não esperamos meses de acompanhamento próprio. Cada fonte começa com um **peso** (0,8 a 1,2) que multiplica o sinal das
suas ideias no feed:

- **Gestoras: histórico público.** `investir-radar historico` pega o maior fundo de ações de cada gestora na CDA, lê a
  cota no Informe Diário da CVM e calcula o retorno ao ano em 1, 3 e 5 anos contra Ibovespa e CDI (BCB, série 12).
  Excesso médio de +5% a.a. sobre o Ibovespa vira peso 1,10; -5% a.a. vira 0,90. Roda uma vez por mês e aparece em
  "Histórico das gestoras" no /radar. O peso vale também para as notícias e vídeos da gestora.
- **Canais sem cota para medir:** peso inicial em `reputacao_inicial` no padrao.json, com o motivo. Entrevista com
  gestor pesa mais; quem vende assinatura ou mede alcance, e não acerto, pesa menos.
- **Placar próprio:** o retorno das ideias de cada fonte contra o BOVA11 desde o evento (/radar). Quando uma fonte
  tiver 10+ ideias com 30+ dias, o placar próprio prevalece; fonte com placar negativo, ou que você descarta quase
  sempre, sai da lista. A troca é feita pelo Claude sem perguntar, porque nada aqui custa dinheiro.

O placar histórico atual (`investir-radar historico`) e `reputacao_inicial` permanecem ativos no radar conforme ADR 004 §4.1 (qualquer migração para o novo ranking fica atrás de chave de configuração desligada por padrão).

## Testado e descartado

- Agregadores (Quem Tem Boca Investe, Endurion, Ledge, Plutocrata): termos proíbem automação ou não possuem cartas; usados apenas para descoberta manual (`agregador_manual`).
- Substacks (Brazil Stocks, Socratic Loop, O Investidor): devolvem 403.
- XP Asset como canal de gestora: vídeos de produto; entra apenas quando cita papel.
