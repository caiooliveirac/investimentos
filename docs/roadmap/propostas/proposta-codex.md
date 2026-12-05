# Proposta de Roadmap de Fronteira — Ângulo de Engenharia (Código, Testes e Deploy)

> **Metadados da auditoria**
> - **Missão / Parte:** `#43` · parte `t1` (issue `#45`) — proposta independente pelo ângulo de engenharia (código, testes, bancos e deploy).
> - **Independência:** produzida sem leitura nem espera da proposta paralela de produto/documentos.
> - **Base auditada:** commit `f424132` na branch de integração `mission/43` (código-fonte em `9c0a264`). Nota de engenharia: `origin/main` está 2 commits à frente (`0829c5e` PR `#59` e `463bd61` PR `#60`, correções no histórico de CDA do radar).
> - **Tamanho real do repositório:** `18.393` linhas de Python em `src/investir/` (66 arquivos `.py`), `4.881` linhas em `tests/` (16 arquivos `test_*.py`), `17` arquivos em `deploy/`, `50` ferramentas MCP em `src/investir/server.py`, `37` rotas HTTP + `/static` em `src/investir/web/app.py`.
> - **Resultado da suíte de testes:** `uv run pytest -q` → **`301 passed, 1 warning in 68.85s (0:01:08)`** (warning de depreciação do `httpx` no `TestClient` em `tests/test_radar.py:6`).
> - **Limite de visibilidade:** não há acesso ao servidor de produção (VPS). Tudo que depende de `/etc/investir/*.env`, `/var/lib/investir/*`, timers ativos ou estado da VPS está marcado como **não verificado daqui**, com comando seguro de conferência na [Seção 7](#7-checklist-de-conferência-em-produção-não-verificado-daqui).

---

## Conclusão executiva (para o Caio)

Do ponto de vista de engenharia, o `investimentos` **não é um protótipo quebrado**: a arquitetura central (memória imutável encadeada por hash, motor de cascata determinístico, DCF reverso auditável, leitor isolado contra injeção de prompt e 301 testes passando) é tecnicamente séria e acima da média.

O motivo real de o sistema parecer "parado no lugar" apesar de 18 mil linhas de código é outro: **temos peças muito boas construídas em paralelo que não fecham o circuito de ponta a ponta em produção — e quando algo falha ou fica vazio, o sistema falha em silêncio.**

Quatro fatos de engenharia resumem o gargalo atual:
1. **Circuitos abertos em produção:** o agendador não roda `investir-pontuar` (deixando a pontuação de renda variável vazia e travando o bolso satélite), não carrega o `universo` nem as sementes do Terminal de Research, não permite concluir tese guiada pelo painel (exige SSH para baixar fonte e rodar debate), e a tese estruturada v2 (`EquityThesis`) nasce `pending_verification` sem existir nenhum código que a promova a `verificada`.
2. **Falha silenciosa (cegueira operacional):** `investir-mercado` e `investir-radar` capturam exceções e sempre terminam com código de saída `0` (o systemd acha que deu tudo certo), `/saude` devolve apenas `"ok"` sem testar nada, `/radar` esconde erros de coleta e `13F` vazio, e `pesquisa/conviccao.py` congela para sempre qualquer mês de CDA baixado enquanto ainda incompleto ou sob sigilo.
3. **Modelos de ponta trancados fora do servidor:** apesar de você pagar os planos de topo (Claude, ChatGPT, Gemini), em produção o terminal roda com `INVESTIR_LLM=nenhum`, o endurecimento `ProtectHome=true` bloqueia CLIs de assinatura no systemd, não há executor para Gemini, e mesmo com LLM ligado a interpretação por modelo em `terminal/investigacoes.py:155-162` hoje é apenas registrada em log sem melhorar a consulta real.
4. **Dívida de governança e colisão de branches:** o repositório não tem `CLAUDE.md`, `AGENTS.md`, `DECISIONS.md`, `LICENSE`, CI (`.github/`) nem roadmap único; além disso, existem **8 branches remotos fora da `main`**, incluindo 2 branches grandes não integrados (`origin/claude/project-thread-nmz7su` e `origin/mission/38`) que já colidem nos mesmos temas e arquivos (ambos criam `tests/test_catalisadores.py`).

A recomendação de engenharia é direta: **primeiro fechar os circuitos quebrados, dar visibilidade de saúde e organizar governança/branches (ondas 1 e 2); só depois acelerar novas entregas de fronteira (onda 3), com os três modelos integrados por uma ponte segura.**

---

## 1. Inventário verificado

Classificação por módulo a partir da leitura do código em `src/investir/`, da infraestrutura em `deploy/` e da execução real de `uv run pytest -q` (`301 passed, 1 warning in 68.85s`).

Legenda usada:
- **Funciona e tem teste:** comportamento verificado no código e exercitado por testes automatizados.
- **Funciona sem teste:** implementado no código, mas sem testes automatizados cobrindo o fluxo real.
- **Pela metade:** parte existe e pode até ter teste unitário, mas o circuito falha, trava ou fica incompleto no uso real/produção.
- **Só no papel:** descrito em documento ou interface, sem implementação funcional.

| Módulo | O que existe no código | Classificação | Evidência (código e testes) |
|---|---|---|---|
| **Núcleo (`cascade`, `store`, `server`, `config`, `cli`, `models`, `sources/bcb`, `research`)** | Motor de cascata financeira (dívida cara → reserva → satélite → núcleo → aguardar), memória SQLite só de acréscimo com cadeia SHA-256, 50 ferramentas MCP registradas em `server.mcp`. | **Funciona e tem teste** (núcleo de regras e memória) | `src/investir/cascade.py`, `src/investir/store.py`, `src/investir/models.py`, `src/investir/server.py`; `tests/test_cascade.py` (11), `tests/test_store_server.py` (10). Risco: `store.py:60-72` grava sem `BEGIN IMMEDIATE`. |
| **Núcleo — CLI e BCB** | Comandos `investir-ritual` e `investir-pontuar`, cliente HTTP para séries do Banco Central (Selic, CDI, IPCA). | **Funciona sem teste** | `src/investir/cli.py` (46L, 0 testes diretos), `src/investir/sources/bcb.py` (43L, só mockado em testes; `sources/bcb.py:28` abre `httpx.Client` sem fechar). |
| **Núcleo — `EquityThesis` v2 (`research.py`)** | Contrato estruturado de tese de empresa com validação de hash de dossiê e fatos. | **Pela metade** | `src/investir/research.py:62-153` + `tests/test_research.py` (11). Entra sempre como `research_status="pending_verification"` (`research.py:148`), mas `src/investir/rv/politica.py:89` exige `"verificada"` e **não existe código nem ferramenta alguma** que faça essa transição. |
| **Núcleo — itens da Fase 1 (`SPEC.md`)** | Importador de posição B3, coletor brapi, checagem automática de segredos, validação no Mac/launchd (substituído por systemd no VPS). | **Só no papel** | `SPEC.md:49-54` (6 critérios abertos sem código correspondente). |
| **Renda variável (`analise/` + `rv/`)** | Pontuação de ações e FIIs, adaptador para `mercado.sqlite`, política de satélite (limites por ativo/grupo, gatilhos de saída), serviço de RV. | **Funciona e tem teste** (lógica pura) / **Pela metade** (em produção) | `src/investir/analise/{fundamentos,adaptador}.py`, `src/investir/rv/{politica,servico}.py`; `tests/test_analise.py` (13), `tests/test_adaptador.py` (2), `tests/test_rv.py` (14). Em produção, `investir-pontuar` (`pyproject.toml:36`) **não é chamado por nenhum timer nem pelo coletor de mercado**, deixando `pontuacao` vazia e travando todas as teses (`rv/politica.py:96-98`). Código morto/duplicado em `analise/tecnico.py` e `analise/ranking.py`. |
| **Mercado (`mercado/`)** | Banco `mercado.sqlite`, parser COTAHIST (B3), CVM FIIs, raspagem Fundamentus, indicadores técnicos, notícias RSS. | **Funciona e tem teste** (coletores individuais) / **Funciona sem teste** (orquestrador `coletor.py:rodar`) | `src/investir/mercado/{base,cotahist,cvm_fii,fundamentus,indicadores,noticias}.py`; `tests/test_mercado.py` (17), `tests/test_cvm_fii.py` (5). `src/investir/mercado/coletor.py:188-247` (`rodar`/`main`) tem 0 testes e sempre retorna exit code `0`. |
| **Radar (`radar/`)** | Banco `radar.sqlite`, parser CVM CDA, histórico de gestoras, feeds/cartas, discussões (Bluesky/X), detector de movimento de mercado, jogo de pautas/dossiê, ferramentas MCP. | **Funciona e tem teste** (núcleo e histórico) / **Funciona sem teste** (`rodar_cda`, `rodar_13f`, `rodar_feeds`, `rodar_discussoes`) | `src/investir/radar/{base,cda,dossie,feeds,discussoes,jogo,mercado,historico,ferramentas}.py`; `tests/test_radar.py` (34). `radar/coletor.py` só tem teste para `mercado` e `historico`; `radar_vincular` (MCP) não tem teste. |
| **Radar — 13F (`sec13f.py`)** | Coleta de formulários 13F-HR da SEC para gestores globais (`tipo="guru"`). | **Pela metade** | `src/investir/radar/coletor.py:165-168` pula coleta sem `INVESTIR_SEC_UA`; mesmo com UA configurado, `src/investir/radar/sec13f.py:95-100` grava `tickers=[]` (só CUSIP), e `src/investir/radar/dossie.py:128,163` descarta itens sem ticker nas pautas e exclui `"guru"` nas leituras — o 13F fica invisível na visão padrão de `/radar`. |
| **Pesquisa (`pesquisa/`)** | Motor de DCF reverso (`pesquisa/valuation.py`), fatos CVM/SEC point-in-time, taxa-base, armazenamento de artefatos brutos, exportador, protocolo/árbitro de debate, pontuação da triagem, medição de convicção. | **Funciona e tem teste** (motores de cálculo e parsers) | `src/investir/pesquisa/{valuation,fatos,cvm,sec,taxa_base,artefatos,exportar}.py`; `tests/test_pesquisa.py` (23), `tests/test_triagem.py` (7). |
| **Pesquisa — orquestração, CLI, MCP e dados de mercado** | `pesquisa/mercado.py` (Yahoo/FRED/Tesouro/Damodaran), `pesquisa/dossie.py:montar`, `pesquisa/triagem.py:rodar`, `pesquisa/conviccao.py:backfill`, `pesquisa/cli.py`, `pesquisa/ferramentas.py` (7 ferramentas MCP), executores `rodar_claude`/`rodar_codex`. | **Funciona sem teste** (e partes **Pela metade**) | **Zero testes** chamam `pesquisa/mercado.py` (181L), `pesquisa/cli.py` (153L), `pesquisa/ferramentas.py` (143L), `dossie.montar()` (486L), `triagem.rodar()` ou `conviccao.backfill()`. `dossie.PILOTOS` (`pesquisa/dossie.py:42-46`) só libera 2 empresas (`WEGE3`, `MSFT`); `pesquisa/cli.py:105` não salva pacotes individuais da triagem; `pesquisa/conviccao.py:70-75` congela meses de CDA incompletos; `pesquisa/mercado.py:146-147` tem data fixa `"2026-01"`. |
| **Teses guiadas (`teses/`)** | Contrato `guiada-1`, oficina (`teses.sqlite`), verificação de trechos e métricas, juiz de debate cego, registro na memória, páginas `/teses`. | **Funciona e tem teste** (núcleo e rotas web) / **Funciona sem teste** (`teses/cli.py`, `teses/ferramentas.py`) / **Pela metade** (fluxo completo no painel) | `src/investir/teses/{modelo,evidencia,oficina,debate,servico}.py`, `src/investir/web/teses.py`; `tests/test_teses.py` (11). `teses/cli.py` e `teses/ferramentas.py` (6 MCP) têm 0 testes. No uso real, não dá para concluir uma tese pelo painel: baixar documento (`investir-teses fonte`) e rodar debate (`investir-teses debate`, `web/teses.py:261`) exigem linha de comando no servidor. `teses/modelo.py:124` restringe `emissor` a `^cvm:\d+$` (exclui empresas EUA). |
| **Terminal de Research (`terminal/`)** | Entregas 1 e 2: banco `terminal.sqlite`, grafo de cadeias causais, explorador, falsificadores, lacunas, universo BR+EUA com FTS5, intérprete determinístico, scout, fila `fila.sqlite`, leitor isolado, orçamento/teto de modelo, 15 ferramentas MCP, CLI. | **Funciona e tem teste** (melhor cobertura do repo) / **Pela metade** (em produção e agentes avançados) | `src/investir/terminal/*.py` (16 arquivos); `tests/test_terminal.py` (22), `tests/test_terminal_descoberta.py` (58). Em produção: nenhum timer carrega `universo`, sementes de cadeias ou `falsificadores checar`; `setorial` não implementado (`terminal/agentes.py:34` e `terminal/investigacoes.py:192-196`); `valuation` só BR (`terminal/agentes.py:111`); `fundamentalista` não busca SEC sob demanda; `bull_bear` é resumo fixo (`terminal/agentes.py:126-136`); `INVESTIR_LLM=nenhum` e `ProtectHome=true`. |
| **Terminal — Entregas 3 a 6 e Fase 2** | Skills setoriais, diff de guidance/transcrições, catalisadores reais, Form 4/VLMO/forense, replay/backtest/paper trading. | **Só no papel** | `docs/terminal-research/arquitetura.md` §8; páginas `/catalisadores` e `/laboratorio` em `src/investir/web/terminal.py:1313-1345` mostram apenas cards "Em breve". |
| **Painel Web (`web/`)** | Servidor Starlette com autenticação Cloudflare Access JWT, PWA, páginas `/`, `/mercado`, `/ativo/{ticker}`, `/radar`, `/teses`, `/desk`, `/temas`, `/empresas`, `/dados`, `/saude`. | **Funciona e tem teste** (rotas e segurança) / **Só no papel** (`/catalisadores`, `/laboratorio`) | `src/investir/web/*.py`; `tests/test_web.py` (54), mais testes integrados em `test_radar.py` e `test_teses.py`. Problemas: `web/terminal.py` com 1.354 linhas; `web/paginas.py:30-35` omite regra `3a-satelite` na Home; `web/dados.py:44-90` vaza conexões SQLite e roda checagem completa da cadeia SHA-256 a cada acesso. |
| **Deploy (`deploy/`)** | 8 services systemd, 7 timers, 1 `.path` (`investir-ritual.path`), script `investir-atualizar.sh` (puxa `main` a cada 5 min, roda `pytest`, instala se passar). | **Funciona e tem teste** (script e regras básicas) / **Pela metade** (lacunas operacionais) | `deploy/*`; `tests/test_deploy.py` (10). Lacunas: `DIRS` em `deploy/investir-atualizar.sh:14` omite `radar` e `pesquisa`; sem rollback nem backup de SQLite; roda `pytest` como `root` (pulando testes de permissão em `test_web.py:706` e `test_deploy.py:190`); faltam timers/passos para `investir-pontuar`, carga do `universo` e `falsificadores checar`. Estado real no servidor: **não verificado daqui**. |

**Resumo da suíte `uv run pytest -q` (rodada em `/work/repo`):**
- **Total:** `301 passed, 1 warning` em `68.85s`.
- **Distribuição por arquivo:** `test_terminal_descoberta.py` (58), `test_web.py` (54), `test_radar.py` (34), `test_pesquisa.py` (23), `test_terminal.py` (22), `test_mercado.py` (17), `test_rv.py` (14), `test_analise.py` (13), `test_teses.py` (11), `test_research.py` (11), `test_cascade.py` (11), `test_store_server.py` (10), `test_deploy.py` (10), `test_triagem.py` (7), `test_cvm_fii.py` (5), `test_adaptador.py` (2).
- **Warning único:** `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead.` (origem: `tests/test_radar.py:6`).

---

## 2. Caminho de ponta a ponta (onde cada fluxo quebra ou degrada)

Abaixo está o trajeto real no código dos cinco fluxos centrais, destacando o ponto exato em que cada um trava ou perde valor em produção sem configuração extra.

### Fluxo 1 — Ritual diário (decisão de aporte na Home `/`)
1. **Entrada de dados:** Caio preenche o formulário `/dados` (`src/investir/web/meus_dados.py`), que faz `POST /dados` e grava atomicamente em `$INVESTIR_HOME/entrada/estado.json` (`web/meus_dados.py:133-138`).
2. **Disparo:** `deploy/investir-ritual.path:5` vigia `/var/lib/investir/entrada/estado.json` e aciona `deploy/investir-ritual.service`, que também roda diariamente às 07:00 (`deploy/investir-ritual.timer:5`).
3. **Execução:** `investir-ritual` (`src/investir/cli.py:32-42`) chama `server.ritual_diario()` (`src/investir/server.py:55-86`), que lê `estado.json` via `config.load_state()` (`src/investir/config.py:30-31`), busca Selic/CDI/IPCA no BCB (`sources/bcb.py:34`), calcula o estado da carteira de RV via `rv/servico.py`, roda `cascade.propose()` (`src/investir/cascade.py`) e grava evento `proposta` em `investir.sqlite`.
4. **Exibição:** a Home `/` (`src/investir/web/paginas.py`) lê o último evento `proposta` em `investir.sqlite` via `src/investir/web/dados.py`.

**Onde quebra ou degrada:**
- **Sem `estado.json`:** `config.load_state()` lança `FileNotFoundError`; `cli.py:38-40` imprime JSON `{"status": "sem-estado"}` e sai com código `2` (falha diária no systemd, **não verificado daqui** se o arquivo já foi criado via `/dados`). A Home `/` fica vazia para a cascata.
- **Sem `investir-pontuar` agendado:** `rv/servico.py` lê a tabela `pontuacao` de `mercado.sqlite`. Como nenhum timer nem `mercado/coletor.py` chama `investir-pontuar`, `pontuacao` fica vazia ou congelada. Resultado: `rv/politica.py:96-98` marca todo candidato como `"sem pontuação"` (bloqueado), e a etapa `3a-satelite` (`cascade.py:139-181`) nunca recebe alocação.
- **Bug de tela mesmo se o satélite destravar:** o dicionário `REGRAS` em `src/investir/web/paginas.py:30-35` só lista `1-divida-cara`, `2-reserva`, `3-nucleo` e `4-aguardar`. Se o motor alocar em `3a-satelite` (`cascade.py:181`), `_cascata()` (`web/paginas.py:252`) ignora essa regra e **não exibe a recomendação de satélite na Home**.

### Fluxo 2 — Coleta do radar (mercado, feeds, discussões, CDA e 13F)
1. **Agendamento:** `deploy/investir-radar.timer:5-6` dispara às 06:40 e 22:15 (seg–sex) o comando `investir-radar` (`deploy/investir-radar.service:16`), lendo `/etc/investir/radar.env` se existir.
2. **Coleta:** `src/investir/radar/coletor.py:rodar()` executa sequencialmente `mercado`, `cda`, `13f`, `feeds`, `discussoes`, `historico` e grava em `radar/radar.sqlite`.
3. **Exibição:** `/radar` (`src/investir/web/radar.py`) monta pautas agrupadas por ticker via `src/investir/radar/dossie.py:pautas()` e leituras sem ticker via `radar/dossie.py:leituras()`.

**Onde quebra ou degrada:**
- **Sem `INVESTIR_SEC_UA` (13F):** `radar/coletor.py:165-168` grava `status="vazio"` na tabela `coletas` e sai sem baixar nada.
- **Mesmo com `INVESTIR_SEC_UA` (bug estrutural do 13F):** `src/investir/radar/sec13f.py:95-100` cria itens `tipo="guru"` com `tickers=[]` (só tem o código CUSIP da SEC, sem tradução para ticker). Na hora de montar `/radar`, `radar/dossie.py:128` só agrupa itens que têm `tickers`, e `radar/dossie.py:163` (`leituras`) só aceita `tipo in ("carta", "discussao", "manual")`. Logo, **itens 13F somem da visão padrão de `/radar`** (só aparecem filtrando manualmente `/radar?vista=lista` ou `?tipo=guru`).
- **CDA no histórico:** nesta branch (`mission/43`), `radar/coletor.py:298` ainda pega `cdas[-2]` cegamente do cache (corrigido recentemente na `origin/main` pelos PRs `#59` e `#60`, commits `0829c5e` e `463bd61`). Além disso, `radar/cda.py:53,89,123` e `radar/historico.py:61,83` abrem `ZipFile` sem `with`, vazando descritores.
- **Silêncio nas falhas:** qualquer exceção nas fontes é engolida por `radar/coletor.py`, e `main()` sempre retorna `0` (`radar/coletor.py:382`). Na tela `/radar`, `web/radar.py:255,287` exibe apenas o horário da última coleta — **não mostra que 13F está vazio nem que uma fonte deu erro**.
- **Inversão de camada e sem `INVESTIR_X_BEARER`:** `radar/coletor.py:196,201` importa a função privada `wdados._conn()` de `src/investir/web/dados.py` para ler teses (e não fecha a conexão); sem token do X, buscas de discussão ficam só no Bluesky.

### Fluxo 3 — Pesquisa CVM/SEC, convicção, triagem e DCF reverso
1. **Agendamento:** aos sábados 07:30 (`deploy/investir-pesquisa.timer:5`), `deploy/investir-pesquisa.service:13-14` executa dois comandos: `investir-pesquisa conviccao` e `investir-pesquisa triagem --ingerir`.
2. **Convição (CDA 24 meses):** `pesquisa/cli.py:95-99` chama `pesquisa/conviccao.py:backfill()`, baixando zips da CVM CDA e gravando em `pesquisa/pesquisa.sqlite` (`cda_meses` e `carteiras`).
3. **Triagem B3 + DCF reverso:** `pesquisa/cli.py:100-118` ingere DFP/ITR da CVM (`cvm.ingerir_todas`), roda `triagem.rodar()` (que calcula DCF reverso em `pesquisa/valuation.py`), junta a convicção, salva um JSON resumo em `pesquisa/triagem/AAAA-MM-DD.json` e injeta destaques no `radar.sqlite`.
4. **Dossiê profundo e debate:** só rodam manualmente via CLI (`investir-pesquisa dossie TICKER` e `investir-pesquisa debate TICKER`).

**Onde quebra ou degrada:**
- **Bug de congelamento em `pesquisa/conviccao.py`:** `pesquisa/conviccao.py:70-75` verifica se `(periodo, assinatura)` já está em `cda_meses`; se estiver, **pula o mês para sempre sem checar `Content-Length` nem completude**. Um mês baixado na primeira semana (incompleto ou sob sigilo de 3 meses da CVM) fica congelado como incompleto para sempre em `pesquisa.sqlite`.
- **Triagem não gera dossiês individuais:** `pesquisa/cli.py:105` chama `triagem.rodar(c, merc, hoje, args.limite)` sem passar `guardar_pacotes`. Assim, nenhuma empresa triada ganha pasta em `pesquisa/dossies/{ticker}/`, e as ferramentas MCP `pesquisa_dossie`, `pesquisa_dcf` e `pesquisa_reverso` continuam sem pacote para essas empresas.
- **Dossiê travado em 2 pilotos:** `pesquisa/cli.py:38-41` bloqueia qualquer ticker fora de `dossie.PILOTOS` (`pesquisa/dossie.py:42-46`), que hoje só contém `WEGE3` e `MSFT`.
- **SEC sem UA consistente:** se alguém rodar ingestão SEC, `pesquisa/artefatos.py:41-44` cai no fallback `UA_PADRAO` (sem e-mail), contrariando a política da SEC (risco de HTTP 403), diferente do que faz `radar/coletor.py:165-167`.
- **Datas congeladas no código:** `pesquisa/mercado.py:146-147` grava séries do Damodaran com rótulo fixo `"2026-01"` / `"jan/2026"` e `pesquisa/dossie.py:306-312` fixa janela `2014–2025` no código.
- **Debate cego só local e sem Gemini:** `pesquisa/debate.py:147-196` só tem executores `claude` e `codex` (sem `gemini`), chamando subprocessos de CLI que não rodam sob systemd `ProtectHome=true`.

### Fluxo 4 — Tese guiada (da ideia à memória imutável)
1. **Criação e edição:** Caio cria rascunho em `/teses` (`POST /teses/nova`) e edita citações, premissas e invalidações em `/teses/{id}/editar` (`POST /teses/{id}/salvar`), gravando em `teses/teses.sqlite` (`src/investir/teses/oficina.py`).
2. **Verificação de evidências:** `teses/evidencia.py:verificar()` confere se o trecho literal citado existe no texto extraído de `teses/artefatos/{sha256}` e lê métricas atuais em `mercado.sqlite`, `pesquisa.sqlite` e `radar.sqlite`.
3. **Debate cego:** `teses/debate.py` roda dois modelos em paralelo, um juiz determinístico valida cada referência citada contra as evidências e registra o veredito em `teses.sqlite`.
4. **Registro na memória:** botão no painel (`POST /teses/{id}/registrar`) enfileira pedido em `teses.sqlite`; a cada 15 minutos (`deploy/investir-teses.timer`), `deploy/investir-teses.service` roda `investir-teses registrar`, que grava o evento `tese` em `investir.sqlite`.

**Onde quebra ou degrada:**
- **Impossível concluir pelo painel (2 muros de SSH):**
  1. Para a Etapa 1 (fonte auditada), o formulário em `web/teses.py:340` pede que o Caio cole manualmente o `sha256 do documento`, mas o painel não baixa o PDF/HTML — é obrigatório rodar `investir-teses fonte <url>` por SSH no servidor.
  2. Para a Etapa 4 (debate cego), `web/teses.py:260-261` apenas mostra o aviso *"O debate roda no servidor: `investir-teses debate <id>`"*. Não existe botão no painel, nem fila de debate, nem serviço systemd para isso.
- **Sem empresas americanas:** `src/investir/teses/modelo.py:124` valida `emissor` com regex `^cvm:\d+$`, bloqueando emissores `sec:` para métricas `fato:*`.
- **Escrita não atômica entre bancos:** `src/investir/teses/servico.py:86-99` grava primeiro em `investir.sqlite` (`store.append`) e só depois registra o aceite em `teses.sqlite`. Uma falha entre os dois commits deixa o pedido pendente e permite duplicar a tese na próxima execução do timer.
- **Vazamento de conexões e fragilidade de WAL:** `teses/evidencia.py:Dados` abre até 3 conexões SQLite sem método `.close()`, e é instanciado a cada requisição em `web/teses.py:67` e `teses/servico.py:23,40,77`; além disso, como `radar.sqlite` e `teses.sqlite` usam `WAL`, o leitor `ro` depende da gambiarra `immutable=1` em `teses/evidencia.py:261-268`, que retorna `None` (dado some!) se houver arquivo `-wal` ativo no momento da leitura.

### Fluxo 5 — Investigação do Terminal de Research (de `POST /desk/pedir` até o resultado)
1. **Pedido no painel:** em `/desk`, Caio envia uma pergunta via `POST /desk/pedir` (`src/investir/web/terminal.py:827-904`), que valida origem/rate-limit e grava apenas na fila `terminal-fila/fila.sqlite` (`terminal/fila.py:76-84`).
2. **Coleta pelo trabalhador:** a cada 5 minutos (`deploy/investir-terminal.timer`), `deploy/investir-terminal.service:17` roda `investir-terminal trabalhar --limite 3` (`terminal/investigacoes.py:337-360`).
3. **Pipeline de agentes (`terminal/investigacoes.py:150-245`):**
   - `interprete` traduz a pergunta usando `vocabulario.toml` (determinístico) e, se `exe` existir, também roda `interpretar_llm`.
   - `scout` filtra candidatos nas tabelas `universo` e `nos`/`arestas` (`terminal.sqlite`).
   - Em profundidade `completa`: roda `fundamentalista` (lê `pesquisa.sqlite`), `setorial`, `valuation` (lê triagem BR), `extrator_cadeias` (se LLM ativo e houver documentos no cache) e `bull_bear`.
   - `auditor` verifica se cada afirmação tem evidência válida; `risco` checa restrições; `sintese` gera o resumo e grava em `resultados` (`terminal.sqlite`).
4. **Leitura:** `/desk/{id}` (`web/terminal.py`) exibe candidatos, afirmações, lacunas e auditoria.

**Onde quebra ou degrada em produção sem configuração:**
- **Sem bootstrap de `universo` e sementes:** nenhum timer ou passo de deploy executa `investir-terminal universo carregar --br --eua`, `investir-terminal universo sic` ou `investir-terminal cadeia importar`. Se a carga manual não tiver sido feita no VPS (**não verificado daqui**), `universo` e `nos` ficam vazios e **toda investigação termina em `evidencia_insuficiente`** (`terminal/investigacoes.py:227-228`).
- **Sem `INVESTIR_LLM` (e com `ProtectHome=true`):** em `terminal/modelos.py:84`, o padrão é `"nenhum"`; e `deploy/investir-terminal.service:14,22` avisa que CLIs de assinatura (`claude`/`codex`) não funcionam com `ProtectHome=true`. Logo, `interpretar_llm` e `extrator_cadeias` ficam permanentemente desligados.
- **Mesmo ligando `INVESTIR_LLM` hoje:** em `terminal/investigacoes.py:152-165`, o retorno de `interpretar_llm` é salvo apenas no log (`"llm": lado`), enquanto o `scout` sempre usa a consulta determinística `q` — ou seja, **o LLM não melhora a interpretação de perguntas livres**.
- **Lacunas fixas na profundidade completa:**
  - `setorial` não está implementado (`terminal/agentes.py:34` e `terminal/investigacoes.py:192-196` → sempre gera lacuna).
  - `fundamentalista` (`terminal/agentes.py:62-101`) nunca busca fatos SEC sob demanda (e o serviço tem `ReadOnlyPaths=/var/lib/investir`, só escrevendo em `terminal/` e `terminal-fila/`). Para empresas EUA fora de `MSFT`, sempre retorna lacuna de dados.
  - `valuation` (`terminal/agentes.py:111`) só funciona para `pais == "BR"` que estejam na última triagem.
  - `bull_bear` (`terminal/agentes.py:126-136`) não faz debate entre modelos; apenas reescreve em texto fixo os motivos da triagem e riscos já listados.
  - `falsificadores checar` não tem timer em `deploy/`, então sinais de invalidação de temas econômicos nunca são verificados automaticamente.

---

## 3. Dívidas que travam a evolução

Apenas dívidas confirmadas diretamente nos arquivos do repositório:

### 3.1. Arquivos monolíticos (concentração de HTML, SQL e regra de negócio)
Sete arquivos concentram **4.316 linhas (23,5% de todo o `src/investir/`)**, misturando consultas SQL, lógica de domínio e grandes blocos de HTML em f-strings sem motor de templates:
- `src/investir/web/terminal.py` — **1.354 linhas** (11 rotas + HTML + SQL + formulários + validações).
- `src/investir/web/teses.py` — **551 linhas**.
- `src/investir/web/paginas.py` — **541 linhas**.
- `src/investir/web/paginas_mercado.py` — **499 linhas**.
- `src/investir/terminal/investigacoes.py` — **499 linhas**.
- `src/investir/pesquisa/dossie.py` — **486 linhas**.
- `src/investir/radar/coletor.py` — **386 linhas**.

Impacto: qualquer mudança de layout ou de uma nova tela (ex.: Catalisadores ou melhoria na Oficina de Teses) exige editar arquivos enormes, aumenta conflito de merge entre agentes paralelos e dificulta testar lógica separada de HTML.

### 3.2. Duplicação estrutural entre módulos
- **3 armazéns de artefatos/evidência incompatíveis:**
  1. `src/investir/pesquisa/artefatos.py` — grava em `pesquisa/brutos/<aa>/<sha>` com índice em `pesquisa.sqlite`, controle de taxa, mapa `TERMOS`, suporte a `INVESTIR_SEC_UA` e escrita atômica.
  2. `src/investir/teses/evidencia.py:70-101` — grava em `teses/artefatos/<sha>.{pdf,html,txt}` + `.txt.extraido` + `.json`, sem índice SQLite, sem controle de taxa, sem `INVESTIR_SEC_UA` e sem escrita atômica (`write_bytes` direto).
  3. `src/investir/terminal/evidencia.py` — atua como ponte entre os dois armazéns anteriores mais `fato:*`; e `src/investir/terminal/explorador.py:171-179` chega a **copiar bytes fisicamente** de `pesquisa/brutos` para `teses/artefatos` quando gera um rascunho de tese.
- **4 representações diferentes de tese no mesmo sistema:** `tese` livre v1 (`server.py:90`), `EquityThesis` v2 (`research.py:62`), `TeseGuiada` `guiada-1` (`teses/modelo.py:121`) e `TemaEconomico` (`terminal/modelo.py:147`).
- **2 motores de debate cego:** `src/investir/pesquisa/debate.py` (368L) e `src/investir/teses/debate.py` (221L) duplicam execução paralela com `ThreadPoolExecutor`, compromissos por hash e tolerância numérica (`_bate` com 0,5% e escalas).
- **2 coletores independentes de CVM CDA:** `src/investir/radar/coletor.py:rodar_cda` (8 meses, cache em disco, checa `HEAD`/`Content-Length`, grava em `radar.sqlite`) versus `src/investir/pesquisa/conviccao.py:backfill` (26 meses, sem revalidação de `Content-Length`, grava em `pesquisa.sqlite`).
- **2 motores de indicadores técnicos divergentes:** `src/investir/analise/tecnico.py` (`vol_1a` de 252 dias, `drawdown_1a` pico-a-vale, tolerância de desdobramento `0.08` — hoje só usado em `tests/test_analise.py`) versus `src/investir/mercado/indicadores.py` (`vol_60d` de 60 dias, `drawdown_52s` fechamento/máxima, tolerância `0.06` — usado em produção).

### 3.3. Sete bancos SQLite, modos de journal mistos, concorrência e vazamento de conexões
O sistema mantém **7 arquivos SQLite distintos** sob `$INVESTIR_HOME`:
1. `investir.sqlite` (`store.py:52`) — journal padrão, sem `timeout=30`, e `Store.append()` (`store.py:60-72`) lê `_last_hash()` e faz `INSERT` **sem `BEGIN IMMEDIATE`**: duas escritas simultâneas (`investir-ritual`, `investir-teses`, MCP) podem quebrar a cadeia SHA-256 ou gerar `OperationalError: database is locked`.
2. `mercado.sqlite` (`mercado/base.py:21,122`) — `journal_mode=DELETE`, `timeout=30`.
3. `radar/radar.sqlite` (`radar/base.py:37,98`) — `journal_mode=WAL` (conflita com leitores `mode=ro` sem permissão de criar `-shm`).
4. `pesquisa/pesquisa.sqlite` (`pesquisa/banco.py:16,79`) — `journal_mode=DELETE`, sem `timeout=30`.
5. `teses/teses.sqlite` (`teses/oficina.py:20,89`) — `journal_mode=WAL` (exige gambiarra `immutable=1` em `teses/evidencia.py:261-268`).
6. `terminal/terminal.sqlite` (`terminal/banco.py:14,255,300`) — `journal_mode=DELETE`, `timeout=30`, `BEGIN IMMEDIATE` (padrão mais maduro do repo).
7. `terminal-fila/fila.sqlite` (`terminal/fila.py:20,57`) — `journal_mode=DELETE`, `timeout=30`.

Problemas adicionais confirmados:
- **Vazamento de conexões SQLite:** em Python, `with conn:` controla transação e **não fecha a conexão**. `src/investir/web/dados.py:44,63,74,90` abre conexão nova a cada consulta com `with c:` e nunca fecha; o mesmo ocorre com `teses/evidencia.py:Dados` (3 conexões sem `.close()`), `server.py:37` (`_store()`) e `radar/coletor.py:201` (`wdados._conn()`).
- **Custo escondido em todo GET do painel:** `web/dados.py:85-100,163` chama `integridade()` (recalcula SHA-256 de todos os eventos da memória) a cada carregamento da Home. Conforme a memória cresce, toda página fica mais lenta.
- **Referências cruzadas sem integridade referencial:** `radar.itens.tese_id` e `teses.registros.evento_id` apontam para `investir.events.id` entre bancos diferentes sem transação atômica.

### 3.4. Lacunas de teste e lentidão da suíte no ciclo de deploy
- **Módulos e orquestradores críticos com 0 testes:** `src/investir/cli.py`, `src/investir/pesquisa/cli.py`, `src/investir/pesquisa/ferramentas.py`, `src/investir/pesquisa/mercado.py`, `src/investir/pesquisa/dossie.py:montar`, `src/investir/pesquisa/triagem.py:rodar`, `src/investir/pesquisa/conviccao.py:backfill`, `src/investir/teses/cli.py`, `src/investir/teses/ferramentas.py`, `src/investir/mercado/coletor.py:rodar`, `src/investir/radar/coletor.py:rodar_{cda,13f,feeds,discussoes}`, `src/investir/radar/ferramentas.py:radar_vincular`.
- **Suíte lenta para o deploy a cada 5 min:** `uv run pytest -q` levou `68.85s` — grande parte porque a fixture `chave` em `tests/test_web.py:46` tem escopo de função (gera um par de chaves RSA 2048 bits novo para cada um dos ~54 testes).
- **Testes de segurança pulados no deploy real:** `deploy/investir-atualizar.service` roda como `root`, fazendo o `pytest` pular verificações de permissão de diretório (`tests/test_web.py:706-707` e `tests/test_deploy.py:190`).
- **Deploy sem rede de segurança:** `deploy/investir-atualizar.sh:14` esquece `/var/lib/investir/radar` e `/var/lib/investir/pesquisa` na lista `DIRS` (se faltarem em um ambiente limpo, `investir-radar.service` e `investir-pesquisa.service` falham no systemd com `226/NAMESPACE` por terem `ReadWritePaths=` estrito sem `-`). Além disso, não há backup pré-upgrade nem rollback automático se `investir-web` falhar ao subir, e a linha `10` fixa `sudo -u ubuntu gh auth token`.

### 3.5. Cegueira operacional (falta de observabilidade)
Hoje, se uma coleta quebrar de madrugada, **o Caio não fica sabendo**:
- `mercado/coletor.py:243` e `radar/coletor.py:382` sempre retornam exit code `0`, mesmo quando todas as fontes falham — o `systemd` registra tudo como verde (`active/success`).
- `/saude` (`src/investir/web/app.py:181`) devolve literal `"ok"`, sem checar idade dos bancos, frescor das coletas, presença de `estado.json`, tamanho de `universo` ou fila parada no terminal.
- Enquanto `/mercado` ao menos exibe faixa de erro de coleta (`web/paginas_mercado.py:232-234`), `/radar` (`web/radar.py:255,287`) só mostra a data da última coleta e esconde fontes com erro ou `13f` vazio.
- Não há página única de saúde do sistema nem notificação ativa (e-mail/Telegram/push) para falha de timer ou dado vencido.

### 3.6. Governança documental ausente e documentos desatualizados
Confirmado diretamente na raiz e em `docs/`:
- **Não existem no repositório:** `CLAUDE.md`, `AGENTS.md`, `DECISIONS.md` (`SPEC.md:4` ainda aponta para um link externo `claude.ai/artifact/...`), `LICENSE` (nem campo `license` em `pyproject.toml`), `.github/` (sem CI de PRs) e um roadmap consolidado em `docs/` (o plano está fragmentado em `SPEC.md`, `docs/referencias-e-gaps.md` §5, `docs/terminal-research/arquitetura.md` §8 e `docs/terminal-research/revisao.md` §7–§9).
- **Deriva confirmada entre docs e código:**
  - `README.md:34-37` afirma que o painel *"Só aceita GET"*, e o rodapé de `src/investir/web/paginas.py:158` diz *"Somente leitura"*, mas `src/investir/web/app.py:63-68` aceita **7 rotas `POST`** (`/radar/{id}/triagem`, `/teses/nova`, `/teses/{id}/salvar`, `/teses/{id}/comentar`, `/teses/{id}/registrar`, `/desk/pedir`, `/dados`).
  - `SPEC.md` parou na v0.1 (Fase 1) e lista `launchd` (substituído por `systemd`).
  - `docs/terminal-research/arquitetura.md` §6 promete ferramentas MCP de escrita (`tema_economico_salvar`, `cadeia_registrar_aresta`, `falsificadores_checar`) que não existem em `src/investir/terminal/ferramentas.py` (foram substituídas por consultas de leitura `cadeia_caminho`, `cadeia_gargalos`, `cadeia_empresas_expostas`).

### 3.7. Higiene de Git: 8 branches remotos abertos e colisões em curso
Confirmado com `git branch -r`:
- **5 branches obsoletos já absorvidos (squash) na `main`**, mas ainda abertos no remoto: `origin/claude/analise-renda-variavel` (`06eb38c`), `origin/research/evidence-based-stock-picking` (`18fdbd0`), `origin/radar/qualidade-conviccao` (`8ce94eb`), `origin/claude/teses-guiadas` (`9b2ceac`), `origin/claude/project-thread-3l6wso` (`b94ef6d`).
- **3 branches não integrados divergindo da `main` — e 2 deles colidindo entre si:**
  - `origin/claude/project-thread-9cuvz9` (`dc23cc1`, +318/-23 linhas): casas de análise no radar.
  - `origin/claude/project-thread-nmz7su` (`d1c1592`, +2.317/-43 linhas): Catalisadores (Copom/IBGE) + Laboratório, criando `tests/test_catalisadores.py`.
  - `origin/mission/38` (`aa20d48`, +27.485/-74 linhas em 124 arquivos): gestoras/fontes/ranking/teses/catalisadores, **também criando `tests/test_catalisadores.py`** (conflito garantido com `nmz7su`).
- **Defasagem desta missão:** `origin/mission/43` (`f424132`) está 2 commits atrás de `origin/main` (`0829c5e` `#59` e `463bd61` `#60`).

---

## 4. Pendências conhecidas (causa no código e menor conserto)

### 4.1. `INVESTIR_SEC_UA` vazio e 13F parado
- **Situação em produção:** **não verificado daqui** (ver Seção 7).
- **Causa no código (3 pontos):**
  1. `src/investir/radar/coletor.py:165-168`: sem `INVESTIR_SEC_UA` em `/etc/investir/radar.env`, a função grava `status="vazio"` e pula a coleta 13F.
  2. `src/investir/pesquisa/artefatos.py:26,41-44`: quando `INVESTIR_SEC_UA` falta, cai no `UA_PADRAO` sem e-mail (contra a regra da SEC Fair Access, sujeito a bloqueio HTTP 403).
  3. `src/investir/radar/sec13f.py:95-100` + `src/investir/radar/dossie.py:128,163`: mesmo com a variável preenchida, o 13F grava `tickers=[]` (só CUSIP) e some da visão padrão de `/radar`.
- **Menor conserto possível:**
  1. Definir `INVESTIR_SEC_UA="Investir <contato>"` em `/etc/investir/radar.env` (fora do git) e rodar `investir-radar 13f`.
  2. Unificar a checagem em `pesquisa/artefatos.py:41-44` para falhar fechado (com mensagem clara) quando `provedor == "sec"` e `INVESTIR_SEC_UA` estiver vazio.
  3. No curto prazo, incluir `"guru"` em `radar/dossie.py:163` (ou mapear CUSIP → ticker via tabela local/SEC `company_tickers`) para os 13Fs aparecerem imediatamente na tela principal de `/radar`.

### 4.2. Ritual diário sem `estado.json` (e satélite invisível)
- **Situação em produção:** **não verificado daqui** (ver Seção 7).
- **Causa no código:**
  1. `src/investir/config.py:30-31` procura `$INVESTIR_HOME/entrada/estado.json` (ou `$INVESTIR_HOME/estado.json`). Sem esse arquivo, `src/investir/cli.py:38-40` termina com código `2` (`sem-estado`) todos os dias às 07:00.
  2. Mesmo após salvar `/dados`, `investir-pontuar` (`src/investir/cli.py:15-29`) não está em nenhum timer de `deploy/`, bloqueando o bolso satélite (`rv/politica.py:96-98`).
  3. `src/investir/web/paginas.py:30-35` não contém a chave `"3a-satelite"` no mapa `REGRAS`, ocultando eventual alocação satélite na Home.
- **Menor conserto possível:**
  1. Preencher `/dados` uma vez no painel (dispara automaticamente `deploy/investir-ritual.path:5`) e exibir banner explícito na Home quando `estado.json` ainda não existir.
  2. Adicionar `ExecStart=/opt/investir/.venv/bin/investir-pontuar` ao final de `deploy/investir-mercado.service` (logo após `investir-mercado`).
  3. Adicionar `"3a-satelite": ("3a", "Satélite (renda variável)")` em `REGRAS` (`src/investir/web/paginas.py:30-35`).

### 4.3. CVM CDA (histórico no radar e congelamento na convicção)
- **Situação em produção:** **não verificado daqui** (ver Seção 7).
- **Causa no código:**
  1. Na `origin/main`, o bug do histórico do radar (`cdas[-2]`) já recebeu dois consertos recentes (`0829c5e` `#59` e `463bd61` `#60`), ainda não trazidos para `mission/43`.
  2. O bug **ainda aberto na `main`** está em `src/investir/pesquisa/conviccao.py:70-75`: `backfill()` guarda `(periodo, assinatura)` em `cda_meses` e pula o mês permanentemente em rodadas futuras sem conferir `Content-Length` nem se o mês estava incompleto/sob sigilo.
  3. `radar/coletor.py` e `pesquisa/conviccao.py` baixam e parseiam os mesmos arquivos mensais da CVM em duplicidade.
- **Menor conserto possível:**
  1. Em `pesquisa/conviccao.py:70-75`, revalidar via `HEAD` (ou reusar o cache/lógica de `radar/coletor.py:rodar_cda`) os últimos 4 meses e qualquer mês cujo `bytes_blc4` esteja abaixo do limiar de mês completo de `cda.meses_completos()`.
  2. Fechar os `ZipFile` com gerenciador `with` em `radar/cda.py:53,89,123` e `radar/historico.py:61,83`.

### 4.4. Demais pendências críticas mapeadas no código

| Pendência | Causa exata no código | Menor conserto possível |
|---|---|---|
| **Modelos desligados em produção (`INVESTIR_LLM` e `ProtectHome=true`)** | `terminal/modelos.py:84-94` assume `"nenhum"` e só aceita `claude`/`codex`; `deploy/investir-terminal.service:14,22` mantém `ProtectHome=true`, impedindo CLIs de assinatura; `terminal/investigacoes.py:155-165` ignora a saída de `interpretar_llm`. | Definir uma ponte segura de modelos (API oficial por chave em `/etc/investir/terminal.env` com `chmod 600` **ou** worker isolado só para debate/LLM sem quebrar o hardening do serviço principal), adicionar suporte a `gemini` e fazer `terminal/investigacoes.py` usar a consulta validada do LLM quando o intérprete determinístico tiver `nao_entendido`. |
| **Teto diário de LLM não atômico entre processos** | `terminal/modelos.py:155-244` consulta `gasto_hoje(c)` antes da chamada e só grava em `chamadas_modelo` depois. Dois processos concorrentes podem ultrapassar o teto simultaneamente. | Reservar a vaga antes de chamar o modelo dentro de `BEGIN IMMEDIATE` (inserindo linha `estado='em_andamento'` com estimativa conservadora e atualizando ao finalizar). |
| **Porte EUA não point-in-time** | `terminal/universo.py:171-196` usa o endpoint SEC XBRL `frames` (`CY{ano}`), que não traz data de arquivamento (`filed`), podendo introduzir viés de dado conhecido depois. | Documentar o porte como descritivo fora de testes históricos (já parcial em `receita_ref`) e, para filtragem point-in-time de empresas EUA, ler fatos de `pesquisa.sqlite` que já gravam `filed` (`pesquisa/sec.py`). |
| **Fatos SEC não coletados sob demanda na investigação** | `terminal/agentes.py:62-101` só lê `pesquisa.sqlite` em modo leitura; `deploy/investir-terminal.service:35-36` proíbe escrita em `pesquisa/`; `deploy/investir-pesquisa.service:14` só ingere CVM BR. | Criar comando `investir-pesquisa ingerir-sec --cik ...` (acionável por fila ou pelo serviço `investir-pesquisa` com lista de tickers/CIKs solicitados em lacunas abertas) mantendo o isolamento de permissão do terminal. |
| **Tese estruturada `EquityThesis` v2 permanentemente bloqueada** | `research.py:148` grava `research_status="pending_verification"`; `rv/politica.py:89` exige `== "verificada"`; não existe função nem ferramenta que registre verificação. | Decidir em `DECISIONS.md` se `EquityThesis` v2 é aposentada em favor de `TeseGuiada` (`guiada-1`) — caminho mais limpo — ou criar evento `verificacao_tese` lido por `rv/politica.py`. |
| **Licença indefinida** | Não há arquivo `LICENSE` na raiz nem campo `license` em `pyproject.toml`. | Adicionar `LICENSE` explícito (ex.: licença proprietária privada / *All Rights Reserved* para repo pessoal, ou MIT se desejar abrir) e declarar em `pyproject.toml`. |
| **Termos de uso (Fundamentus, Yahoo, brapi)** | `pesquisa/artefatos.py:30-37` lista termos de CVM/SEC/FRED/BCB/Damodaran, mas `mercado/fundamentus.py` raspa HTML sem API oficial, `pesquisa/mercado.py:29,70` acessa `query1.finance.yahoo.com` (uso pessoal não comercial sujeito a quebra) e `brapi` (`SPEC.md:51`) não foi implementado. | Registrar em `DECISIONS.md` o enquadramento de uso estritamente pessoal/não comercial, adicionar `fundamentus` e `yahoo` ao mapa `TERMOS` de `pesquisa/artefatos.py`, reduzir dependência de raspagem (priorizando CVM DFP/ITR + COTAHIST B3 para fundamentos/preços BR) e só adotar `brapi` se aprovado pelo Caio. |

---

## 5. Proposta de roadmap priorizado (ângulo de engenharia)

A estratégia abaixo segue três ondas: **(1) Consertar o que está quebrado ou cego em produção**, **(2) Limpar a fundação que hoje multiplica retrabalho**, e **(3) Ligar a inteligência de fronteira sobre terreno firme**.

| # | Iniciativa | Impacto | Esforço | Risco | Dependências | Como medir (critério objetivo) |
|---|---|---|---|---|---|---|
| **1** | **Fechar circuitos quebrados P0 de produção** (`investir-pontuar` no timer de mercado; `3a-satelite` na Home; corrigir congelamento de `cda_meses` em `pesquisa/conviccao.py`; unificar checagem de `INVESTIR_SEC_UA` e exibir `13F` no `/radar`; sincronizar `mission/43` com PRs `#59`/`#60`; preencher `estado.json` via `/dados`). | **Altíssimo** | **P** | Baixo | Nenhuma | `pontuacao` populada automaticamente após cada coleta; `13F` visível em `/radar`; meses completos de CDA atualizados automaticamente; ritual diário sem exit code `2` por 7 dias seguidos. |
| **2** | **Governança de repositório, higiene de branches e CI** (criar `CLAUDE.md`, `AGENTS.md`, `DECISIONS.md`, `LICENSE` + `pyproject.toml`, atualizar `README.md`/`SPEC.md`/rodapé do painel; adicionar workflow mínimo em `.github/workflows/` rodando `pytest`; arquivar/remover os 5 branches obsoletos e decidir destino único para `9cuvz9`, `nmz7su` e `mission/38` antes de abrir novas frentes). | **Altíssimo** | **P** | Baixo | Nenhuma | 0 branches zumbis no remoto; PRs bloqueados no GitHub se `pytest` falhar; `CLAUDE.md`/`AGENTS.md`/`DECISIONS.md`/`LICENSE` presentes e sem contradição com o código. |
| **3** | **Observabilidade real e segurança de deploy** (fazer coletores retornarem erro parcial/falha explícita em tabela e métricas; `/saude` com JSON real de frescor dos 7 bancos, último ritual, fila e erros; página/painel de saúde operacional + aviso de falha em `/radar`; incluir `radar/` e `pesquisa/` em `DIRS` de `deploy/investir-atualizar.sh`, backup diário/pré-deploy dos SQLites, rollback se `investir-web` não responder em `/saude`, e rodar `pytest` do deploy sem `root`). | **Alto** | **M** | Baixo | #2 | Qualquer coleta falhando ou dado >48h aparece em vermelho em `/saude` e no topo do painel; 0 testes pulados por `root` no deploy; backup automático validado. |
| **4** | **Blindagem de dados e unificação de artefatos/conexões** (padronizar `journal_mode=DELETE` + `timeout=30` + `BEGIN IMMEDIATE` nos 7 bancos, incluindo `Store.append`; eliminar vazamento de conexões em `web/dados.py`, `teses/evidencia.py` e `server.py`; cachear `integridade()` por `MAX(id)`; unificar download/armazenamento de artefatos sobre `pesquisa/artefatos.py`, eliminando cópia física em `terminal/explorador.py` e `teses/evidencia.py`; resolver destino da `EquityThesis` v2). | **Alto** | **M** | Médio | #2 | 0 vazamentos de conexão (`ResourceWarning` zerado nos testes); teste de concorrência em `Store.append` com 2 processos passando sem corromper hash; tempo de resposta da Home independente do tamanho da memória; 1 único armazém de artefatos. |
| **5** | **Colocar o Terminal de Research e Teses Guiadas em operação completa** (timer semanal de carga `universo` BR+EUA + `cadeia importar` + `falsificadores checar`; ingestão SEC sob demanda via fila segura para `investir-pesquisa`; botão/fila no painel para baixar fonte e disparar debate em `/teses` sem SSH; suportar `emissor sec:` em `teses/modelo.py`; tornar teto diário de `terminal/modelos.py` atômico via reserva em SQLite). | **Altíssimo** | **G** | Médio | #1, #3, #4 | Investigação de empresa BR ou EUA no `/desk` retorna candidatos e fatos reais (não `evidencia_insuficiente`); Caio cria, verifica fonte, debate e registra tese guiada 100% pelo navegador; teste de concorrência prova que o teto USD/chamadas nunca é estourado. |
| **6** | **Ponte segura para modelos de fronteira (Claude, ChatGPT, Gemini)** (arquitetar executor suportado em produção sem desligar `ProtectHome=true` do trabalhador principal; adicionar provedor `gemini` aos debates cegos e ao terminal; fazer `terminal/investigacoes.py` aproveitar a consulta validada do `interpretar_llm` em perguntas fora do vocabulário fixo; evoluir `bull_bear` de texto fixo para debate cego real com auditoria de referências). | **Altíssimo** | **G** | Médio-Alto | #5 | 3 fornecedores distintos (`claude`, `codex/openai`, `gemini`) rodam sob teto diário atômico em produção; taxa de `nao_entendido` em perguntas reais cai >50%; cada afirmação de `bull_bear` passa no `auditor` com evidência verificável. |
| **7** | **Fechar buracos críticos de teste e acelerar `pytest` para <15s** (escopo de módulo na fixture RSA em `tests/test_web.py:46`; corrigir warning `httpx`/`TestClient`; criar testes integrados com `MockTransport` para `cli.py`, `mercado/coletor.py:rodar`, `radar/coletor.py`, `pesquisa/{mercado,dossie,triagem,conviccao,cli,ferramentas}.py` e `teses/{cli,ferramentas}.py`). | **Alto** | **M** | Baixo | #2 | `uv run pytest -q` cai de `68.85s` para `<15s`, com `0 warnings`; 100% dos pontos de entrada CLI e das 50 ferramentas MCP exercitados por ao menos um teste automatizado. |
| **8** | **Fatiar monólitos e destravar Entrega 3+ do Terminal** (quebrar `web/terminal.py` [1.354L] e `pesquisa/dossie.py` [486L] em submódulos coesos; remover código morto `analise/tecnico.py` e `analise/ranking.py`; sobre a base limpa, entregar skills setoriais, diff CVM/SEC de balanços e catalisadores reais eliminando as abas "Em breve"). | **Alto** | **G** | Médio | #4, #5, #7 | Nenhum arquivo em `src/investir/` acima de 500 linhas; abas `/catalisadores` e `/laboratorio` saem de "Em breve" ou saem do menu até terem dados reais; agente `setorial` sai de `implementado=False`. |

### O que NÃO fazer agora (e por quê)
1. **Não reescrever para Postgres, microserviços ou SPA em React/Next.js:** SQLite em modo `DELETE` com `BEGIN IMMEDIATE` e HTML server-side em Starlette atendem com folga um sistema pessoal de 1 usuário e mantêm o deploy simples. O problema hoje não é a stack — é conexão vazada, `WAL` misturado e arquivos grandes sem divisão modular.
2. **Não implementar backtest/walk-forward/paper trading (Entrega 6 / `/laboratorio`) agora:** sem dados point-in-time limpos (porte EUA ainda usa SEC `frames`, `cda_meses` congela mês incompleto, `pontuacao` está parada), qualquer backtest produziria números ilusórios com viés de futuro (*look-ahead bias*).
3. **Não multiplicar agentes ou prompts antes de destravar observabilidade, `universo` e a ponte de modelos:** hoje até o `interpretar_llm` já implementado é ignorado pelo `scout` e o trabalhador roda com `INVESTIR_LLM=nenhum`. Adicionar mais agentes só aumentaria código dormente.
4. **Não contratar APIs pagas de dados de mercado (B3/EUA) agora:** primeiro extrair valor real das fontes gratuitas oficiais já integradas (CVM DFP/ITR/CDA/FII, B3 COTAHIST, SEC EDGAR/13F, BCB, FRED, Tesouro). Qualquer API paga exige decisão explícita de custo-benefício depois de os coletores gratuitos estarem 100% saudáveis.
5. **Não abrir novas features paralelas antes de resolver `origin/mission/38` e `origin/claude/project-thread-nmz7su`:** continuar criando código novo enquanto existem 27 mil linhas não conciliadas em branches colidentes só vai agravar retrabalho e conflitos de merge.

---

## 6. Candidatas a missão (prontas para disparar)

| # | Missão | Objetivo (uma frase) | Tamanho | Dependências | Critérios de aceite verificáveis |
|---|---|---|---|---|---|
| **M1** | **Destravar circuitos P0 de produção (RV, 13F, CDA e Ritual)** | Corrigir os quatro circuitos já prontos que hoje falham ou ficam invisíveis em produção sem alterar a arquitetura central. | **P** | Nenhuma | (1) `deploy/investir-mercado.service` executa `investir-pontuar` e `test_deploy.py` valida; (2) `3a-satelite` aparece na Home quando há alocação satélite (teste em `test_web.py`); (3) `pesquisa/conviccao.py` revalida meses incompletos/recentes (teste regressivo com mês parcial → completo); (4) `pesquisa/artefatos.py` falha fechado sem `INVESTIR_SEC_UA` e itens `guru`/13F aparecem na visão padrão de `/radar`; (5) `pytest` verde. |
| **M2** | **Governança do repositório, CI e limpeza de branches** | Estabelecer as regras vivas do repositório (`CLAUDE.md`, `AGENTS.md`, `DECISIONS.md`, `LICENSE`), alinhar documentação desatualizada, ativar CI de PRs e conciliar os branches abertos. | **P** | Nenhuma | (1) Existem na raiz `CLAUDE.md`, `AGENTS.md`, `DECISIONS.md` e `LICENSE` (+ `license` em `pyproject.toml`); (2) `README.md` e rodapé de `web/paginas.py` refletem fielmente as rotas GET/POST atuais; (3) workflow `.github/workflows/ci.yml` roda `uv run pytest -q` em todo PR; (4) os 5 branches obsoletos são encerrados e há decisão registrada sobre `9cuvz9`, `nmz7su` e `mission/38`. |
| **M3** | **Saúde operacional, observabilidade de coletas e deploy com rollback** | Eliminar falhas silenciosas de coleta e proteger o deploy automático com `/saude` real, backup pré-atualização e execução de testes sem privilégio de `root`. | **M** | M2 | (1) `GET /saude` devolve status real de frescor dos bancos, fila do terminal, presença de `estado.json` e erros de coleta; (2) `/radar` exibe banner quando qualquer fonte tiver erro ou `13f` estiver vazio; (3) `deploy/investir-atualizar.sh` cria todos os diretórios de `ReadWritePaths` (incluindo `radar` e `pesquisa`), faz backup SQLite, executa `pytest` como usuário sem privilégio (0 testes pulados por `root`) e faz rollback se o serviço não responder; (4) testes em `test_deploy.py` e `test_web.py` passam. |
| **M4** | **Confiabilidade SQLite e armazém único de artefatos** | Padronizar os 7 bancos SQLite para concorrência segura, eliminar vazamentos de conexão e unificar o armazenamento de documentos entre pesquisa, teses e terminal. | **M** | M2 | (1) Todos os 7 bancos usam `journal_mode=DELETE`, `timeout=30` e `BEGIN IMMEDIATE` em escrita (incluindo `Store.append`), removendo o hack `immutable=1`; (2) teste multiprocesso em `Store.append` grava 50 eventos concorrentes com `integridade().ok == True`; (3) `web/dados.py`, `teses/evidencia.py` e `server.py` fecham todas as conexões; (4) `teses/evidencia.py` e `terminal/explorador.py` passam a reusar o armazém de `pesquisa/artefatos.py` sem copiar arquivos entre pastas; (5) `integridade()` é cacheada por último `id`. |
| **M5** | **Terminal de Research e Teses Guiadas completos de ponta a ponta** | Tornar o Terminal operacional em produção (universo, sementes, SEC sob demanda, falsificadores e teto atômico) e permitir concluir uma tese guiada 100% pelo painel web. | **G** | M1, M3, M4 | (1) Existe timer/serviço em `deploy/` carregando `universo` BR+EUA, sementes de cadeias e rodando `falsificadores checar`; (2) lacuna de dados SEC dispara ingestão segura via fila para `investir-pesquisa`; (3) teto diário em `terminal/modelos.py` usa reserva atômica testada sob concorrência; (4) `/teses/{id}` permite anexar URL (baixa/extrai texto automaticamente) e disparar debate via fila sem SSH; (5) `teses/modelo.py` aceita `emissor` `sec:\d+`. |
| **M6** | **Ponte segura multi-modelo (Claude × ChatGPT × Gemini) e aceleração da suíte** | Integrar os três fornecedores de fronteira de forma compatível com o hardening do servidor e reduzir o tempo do `pytest` para menos de 15 segundos cobrindo os módulos hoje sem teste. | **G** | M3, M5 | (1) Executor seguro suporta `claude`, `openai/codex` e `gemini` com `ProtectHome=true` preservado e teto diário atômico; (2) `terminal/investigacoes.py` usa a consulta validada de `interpretar_llm` quando há termos fora do vocabulário determinístico; (3) `bull_bear` gera debate cego real auditado; (4) `uv run pytest -q` roda em `<15s` com `0 warnings`, cobrindo `cli.py`, `mercado/coletor.py`, `radar/coletor.py`, `pesquisa/{cli,ferramentas,mercado,dossie,triagem,conviccao}.py` e `teses/{cli,ferramentas}.py`. |

---

## 7. Checklist de conferência em produção (**não verificado daqui**)

Como não há acesso ao servidor de produção, os comandos **somente leitura** abaixo (sem imprimir segredos nem valores de `.env`) permitem ao Caio ou a um agente operador confirmar o estado real no VPS:

```bash
# 1. Versão em execução no VPS e validação dos arquivos systemd
git -C /opt/investir log -1 --oneline
systemd-analyze verify /etc/systemd/system/investir-*.service /etc/systemd/system/investir-*.timer /etc/systemd/system/investir-*.path

# 2. Estado dos serviços, timers e do gatilho de estado.json
systemctl list-timers 'investir*' --all
systemctl status investir-web investir-ritual.path --no-pager

# 3. Existência de estado.json e presença (sem expor valores) das variáveis de ambiente
ls -la /var/lib/investir/entrada/estado.json /var/lib/investir/estado.json 2>&1
for f in /etc/investir/*.env; do
  [ -f "$f" ] && echo "=== $f ===" && grep -E '^(INVESTIR_SEC_UA|INVESTIR_LLM|INVESTIR_X_BEARER|INVESTIR_LLM_TETO)=' "$f" | sed 's/=.*/=<definida>/'
done

# 4. Verificação rápida (somente leitura) dos bancos críticos
sqlite3 -readonly /var/lib/investir/mercado.sqlite "SELECT COUNT(*) AS pontuacoes, MAX(data) FROM pontuacao; SELECT fonte, status, ts FROM coletas ORDER BY id DESC LIMIT 10;"
sqlite3 -readonly /var/lib/investir/radar/radar.sqlite "SELECT fonte, status, detalhe, ts FROM coletas ORDER BY id DESC LIMIT 12;"
sqlite3 -readonly /var/lib/investir/pesquisa/pesquisa.sqlite "SELECT periodo, bytes_blc4 FROM cda_meses ORDER BY periodo DESC LIMIT 8;"
sqlite3 -readonly /var/lib/investir/terminal/terminal.sqlite "SELECT pais, COUNT(*) AS n, COUNT(setor) AS com_setor, COUNT(porte) AS com_porte FROM universo GROUP BY pais; SELECT COUNT(*) AS nos FROM nos;"
sqlite3 -readonly /var/lib/investir/terminal-fila/fila.sqlite "SELECT COUNT(*) AS pedidos FROM pedidos;"
```
