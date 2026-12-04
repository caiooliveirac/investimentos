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
| Market Makers, Stock Pickers, Outliers | RSS do podcast, 14 dias, teto 5/semana | `lead` |
| Verde, Encore, Kapitalo, Ibiuna (YouTube) | RSS do canal, sem transcrição autorizada | `lead` |
| XP Asset, Clube do Valor, Fundamentei, Tiago Reis, Investidor Sardinha | RSS do canal, só com ticker | `discussao` |
| Brazil Journal | RSS, 3 dias, só com ticker | `mercado` |
| Oaktree, Berkshire | página de cartas | `carta` |
| Dynamo (cartas) | índice de links/títulos apenas (política ADR 004: sem corpo/LLM) | `carta` |
| CVM CDA (17 gestoras), SEC 13F (7 gurus), fatos relevantes | ver README | `gestora`/`guru`/`fato` |

## 5. Como o peso das fontes do radar se ajusta

O placar histórico atual (`investir-radar historico`) e `reputacao_inicial` permanecem ativos no radar conforme ADR 004 §4.1 (qualquer migração para o novo ranking fica atrás de chave de configuração desligada por padrão).

## Testado e descartado

- Agregadores (Quem Tem Boca Investe, Endurion, Ledge, Plutocrata): termos proíbem automação ou não possuem cartas; usados apenas para descoberta manual (`agregador_manual`).
- Substacks (Brazil Stocks, Socratic Loop, O Investidor): devolvem 403.
- XP Asset como canal de gestora: vídeos de produto; entra apenas quando cita papel.
