# Evidências Consolidadas — Missão #115: Expansão do Registro de Fontes de Gestoras

- **Status operacional em produção:** **aguarda operador** (nenhum comando rodado na VPS; validação e testes realizados apenas localmente em sandbox descartável).
- **Registro canônico consolidado:** [registro.json](../../../src/investir/gestoras/fontes/registro.json) (`schema_version="gestoras-1"`, SHA-256 canônico `fc0558d19b4df9558649f103054e7922606cc080259e9b1eb5b6dd050fba516d`).
- **Veículos CVM consolidados:** [veiculos.json](../../../src/investir/gestoras/ranking/veiculos.json) (`schema_version="veiculos-1"`, SHA-256 canônico `14f4e87902cd58694f9c42b91fc5e8977a8d1112ea0d54a7a204b73413a07bd4`).
- **Documentação atualizada:** [docs/radar-fontes.md](../../radar-fontes.md).

---

## 1. Índice das entregas da missão #115

| Etapa | Issue | Escopo | Evidências |
|---|---|---|---|
| t1 | #124 | Expansão de adaptadores (`sitemap_xml`, 2 etapas em `ListaHTML`, `JsonIndice` com `__NEXT_DATA__`/POST seguro), datas bilíngues EN/PT, carga modular `catalogo/*.json` e ampliação de `apelidos.json` (`85 -> 211` entidades) | [docs/evidencias/issue-124/README.md](../issue-124/README.md) |
| t2 | #125 | Mapeamento e validação ao vivo de boutiques brasileiras independentes de ações (lote 1) + rechecagem das 4 casas sem fonte (`arx`, `tarpon`, `tempo`, `truxt`) | [br-boutiques/README.md](br-boutiques/README.md) · [issue-125](../issue-125/README.md) |
| t3 | #126 | Mapeamento e validação ao vivo de grandes gestoras, assets de bancos e multimercados BR com cartas de RV (lote 2) | [br-institucionais/README.md](br-institucionais/README.md) · [issue-126](../issue-126/README.md) |
| t4 | #127 | Mapeamento e validação ao vivo de gestoras internacionais com cartas públicas de ações (lote 3) | [internacionais/README.md](internacionais/README.md) · [issue-127](../issue-127/README.md) |
| t5 | #136 | Consolidação única em `registro.json`, remoção de `catalogo/*.json`, cruzamento CVM (`cnpj_gestora` e `veiculos.json`), atualização de `docs/radar-fontes.md` e consolidação dos testes offline | [docs/evidencias/issue-136/README.md](../issue-136/README.md) |

---

## 2. Resumo quantitativo consolidado (`registro.json`)

| Lote / Origem | Gestoras totais | Gestoras ativas (verificadas) | Fontes ativas (verificadas) | Pausadas / vetadas (`metadados`) | Sem arquivo público | Retenção das ativas (`integral` / `efemera`) |
|---|---:|---:|---:|---:|---:|---|
| Base original (missão #38 · BR) | 32 | 26 | 26 | 2 | 4 | `23` integral / `3` efêmera |
| t2 — BR Boutiques independentes | 25 | 22 | 22 | 3 | 0 | `18` integral / `4` efêmera |
| t3 — BR Institucionais / bancos / MM | 19 | 16 | 18 | 3 | 0 | `10` integral / `8` efêmera |
| t4 — Internacionais | 23 | 18 | 18 | 5 | 0 | `12` integral / `6` efêmera |
| **Total consolidado (`registro.json`)** | **99** | **82** | **84** | **13** | **4** | **`63` integral / `21` efêmera** |

### Conferência contra as metas da missão #115
- **Gestoras totais:** `99` (meta: `>= 72`, sendo `+67` novas gestoras sobre as 32 originais).
- **Novas gestoras com fonte `ativa` e `permissao.estado="verificada"`:** `56` (meta: `>= 40`; total consolidado: **`82` gestoras ativas / `84` fontes ativas**, acima do piso de `>= 66`).
- **Recorte geográfico:**
  - **Brasileiras:** `76` gestoras (`64` ativas / `66` fontes ativas, `8` pausadas/vetadas, `4` sem arquivo).
  - **Internacionais:** `23` gestoras (`18` ativas / `18` fontes ativas, `5` pausadas/vetadas, `0` sem arquivo).
- **Fontes pausadas/vetadas (`estado="pausada"`, `permissao.estado="vetada"`, `retencao="metadados"`, `llm=false`):** `13` (`dynamo`, `opportunity`, `esh`, `logos`, `versa`, `safra-asset`, `western-asset`, `bnp-paribas-asset`, `fundsmith`, `oakmark`, `hosking-partners`, `artisan-partners`, `horizon-kinetics`).
- **Unicidade e limpeza:** `0` slugs duplicados, `0` IDs de fonte duplicados, `0` URLs duplicadas; shards temporários `src/investir/gestoras/fontes/catalogo/*.json` removidos após consolidação (mantendo `registro.carregar_versionado()` tolerante à ausência de `catalogo/`).
- **Distribuição de adaptadores nas 84 fontes ativas:** `lista_html` (48), `wp_media` (14), `wp_posts` (8), `rss` (5), `url_fixa` (5), `json_indice` (3), `graphql` (1).

---

## 3. Cobertura CVM (`cnpj_gestora` e `veiculos.json`)

Consulta realizada em `2026-12-06` diretamente no arquivo oficial público `https://dados.cvm.gov.br/dados/FI/CAD/DADOS/registro_fundo_classe.zip` (edição CVM de `2026-12-05`, baixado em `/tmp` e descartado após validação; jamais commitado no repositório). Todos os CNPJs de gestor e de classe foram validados programaticamente contra `registro_fundo.csv` e `registro_classe.csv`.

- **`cnpj_gestora` em `registro.json`:**
  - **76 / 76 gestoras brasileiras** (32 originais + 44 novas) possuem `cnpj_gestora` confirmado no cadastro CVM.
  - **23 / 23 gestoras internacionais** mantêm `cnpj_gestora: []` e não entram em `veiculos.json`.
- **Cobertura consolidada em `src/investir/gestoras/ranking/veiculos.json`:**
  - **Gestores brasileiros:** `69` (`32` originais + `37` novos inequívocos: `4um`, `arbor`, `artica`, `bayes`, `dahlia`, `fama`, `forpus`, `indie`, `leblon`, `mantaro`, `mar-asset`, `norte`, `polo`, `prumo`, `reach`, `safari`, `stk`, `studio`, `vista`, `vokin`, `esh`, `logos`, `versa`, `legacy`, `kapitalo`, `ibiuna`, `occam`, `ace-capital`, `rio-bravo`, `adam`, `neo`, `jgp`, `bahia-asset`, `empiricus-gestao`, `principal-claritas`, `asset-1`, `novus-capital`).
  - **Estratégias:** `132` (`62` originais + `70` novas) — distribuição por mandato: `69` `long_only`, `29` `long_bias`, `23` `macro`, `11` `long_short`.
  - **Veículos mapeados:** `264` (`137` originais + `127` novos); **nenhum** veículo `master` está marcado com `referencia=true`; **100%** dos slugs de `veiculos.json` existem em `registro.json`.

---

## 4. Lacunas declaradas

### 4.1 Gestoras BR novas fora de `veiculos.json` (7 casas — CNPJ confirmado em `registro.json`)

| Slug | CNPJ gestor (CVM) | Motivo objetivo da lacuna em `veiculos.json` |
|---|---|---|
| `miles` | `23.303.230/0001-25` (`MILES INFRA LTDA.`) | Os fundos históricos Miles Acer Long Bias e Miles Virtus foram cancelados na CVM; o único FIA ativo atual (`MILES INFRA AÇÕES`, `66.582.445/0001-35`, constituído em `2026-05-04`) não representa série flagship histórica inequívoca. |
| `galt` | `09.175.140/0001-75` (`GALT CAPITAL CONSULTORIA DE INVESTIMENTOS LTDA.`) | Múltiplas estratégias de ações recentes (`Galt Jacarandá`, `Galt Sequoia`, `AL FIA`, `Tigres`) sem único veículo flagship aberto inequívoco e com série recente (`2024–2025`). |
| `bradesco-asset` | `60.746.948/0001-12` (`BANCO BRADESCO S.A.`), `62.375.134/0001-44` (`BRAM DTVM` histórico) | O CNPJ atual concentra mais de 2.000 fundos ativos (445 abertos de Ações/MM entre indexados, mono-ação, dividendos, IBrX e multimercados) sem único veículo flagship vinculável à Carta do Gestor institucional. |
| `santander-asset` | `10.231.177/0001-52` (`SANTANDER BRASIL GESTÃO DE RECURSOS LTDA`) | Grande asset bancária com 573 fundos ativos (137 abertos de Ações/MM) sem único veículo flagship inequívoco da Carta Mensal institucional. |
| `safra-asset` | `65.913.436/0001-17` (`SAFRA ASSET CTVM S.A.`) | Grande asset bancária com 665 fundos ativos (incluindo fundos *Manager* de terceiros) e fonte vetada por `robots.txt`; sem único veículo flagship inequívoco. |
| `western-asset` | `07.437.241/0001-41` (`Franklin Templeton Brasil Ltda.`) | CNPJ compartilhado entre fundos Franklin Templeton e Western Asset (179 ativos, maioria RF/BDR/exterior) e fonte vetada por `robots.txt`; mantida fora de `veiculos.json` para não misturar gestoras no ranking automático. |
| `bnp-paribas-asset` | `02.562.663/0001-25` (`BNP PARIBAS ASSET MANAGEMENT BRASIL LTDA`) | Grande asset bancária com 165 fundos ativos (maioria RF/Access exterior) e fonte vetada por `robots.txt`; sem único veículo flagship inequívoco. |

### 4.2 Outras lacunas conhecidas
- **4 gestoras originais sem arquivo público (`arx`, `tarpon`, `tempo`, `truxt`):** rechecadas ao vivo em `2026-12-06` na t2; permanecem sem cartas discursivas públicas acessíveis sem contornar TLS/cadastro (detalhes em [br-boutiques/README.md](br-boutiques/README.md)).
- **3 gestoras com arquivo histórico anterior a 2025 (`miles`, `studio`, `vista`):** mantidas ativas para monitoramento e aproveitamento do acervo histórico, complementando as 53 novas gestoras ativas com documentos de 2025–2026.
- **Candidatas internacionais adiadas na t4:** `berkshire-hathaway`, `oaktree`, `gmo`, `giverny-capital` e `vulcan-value` ficaram documentadas em [internacionais/README.md](internacionais/README.md) para eventual incorporação futura (já existe suporte EN em `datas.py` entregue na t1).
- **Validação operacional / produção:** nenhuma coleta, backfill ou deploy foi executado na VPS.

---

## 5. Pós-deploy (aguarda operador)

> **Importante:** O deploy em produção ocorre exclusivamente via `deploy/investir-atualizar.sh` após o merge da missão #115 na `main`. Aceite local offline ou sondagem em `/tmp` **não** equivale a aceite operacional.

Após o merge na `main` e a conclusão do deploy automático pelo atualizador (`deploy/investir-atualizar.sh`), o operador deve confirmar SHA/units/saúde do painel (`/saude`, `/saude/pronto`, `/saude/detalhe`, `/api/saude`) e executar no servidor, na ordem abaixo:

```bash
# 1. Confirmar registro consolidado (99 gestoras, 97 fontes, 84 ativas, overlay_erros=[])
investir-gestoras fontes validar

# 2. Rodada inicial de coleta recorrente (respeitando limites por host e janela de 30 min)
investir-gestoras fontes rodar --max-min 30

# 3. Backfill retomável em lotes a partir de 2025-01 para popular as novas fontes
investir-gestoras fontes backfill --desde 2025-01 --lote 20 --max-min 40

# 4. Conferir saúde por fonte e total de gestoras com documentos efetivamente baixados
investir-gestoras fontes saude
```

O objetivo operacional da missão #115 só deve ser marcado como atingido em produção após o operador verificar em `investir-gestoras fontes saude` que `>= 40` gestoras passaram a ter documentos efetivamente baixados e extraídos sem anomalias.
