# Revisão independente das PRs do terminal de research · issue #22

**Data:** 2026-12-04 · **Missão:** #7 (parte `t8` — revisão adversarial e QA) · **Branch auditada:** `mission/7` (`7624e62`) + correções na branch `agente/22-revisar-de-forma-independente-as-prs-do`

> **Veredito geral:** **Aprovado com correções aplicadas nesta revisão** para integração na branch da missão (`mission/7`). **NÃO aprovado para merge em `main` nem deploy em produção** antes de resolver os bloqueios que dependem do Caio — especialmente a identificação do SHA em produção no Magalu, a definição da ref `producao` (ausente no remoto) e a estratégia de reconciliação das PRs #1–#6.

---

## 1. Veredito por PR

| Parte | PR / Commit em `mission/7` | Escopo | Veredito | Principais achados |
|---|---|---|---|---|
| **t1** (auditoria) | PR #12 (`06073c7`) | Auditoria de produção e matriz de branches #1–#6 | **Aprovado** | Matriz de ancestralidade e inventário conferem com `git ls-remote` e árvore de `origin/claude/teses-guiadas` (`9b2ceac`). Correto ao recusar inferência de `producao` sem acesso ao VPS. Nota: como t1 entrou por squash em `mission/7`, `9b2ceac` não é ancestral de `mission/7` — requer estratégia de merge descrita na arquitetura. |
| **t2** (referências) | PR #11 (`d9de64e`) | Estudo de 7 repos OSS, 6 produtos e matriz de gaps | **Aprovado** | Verificação de licenças rigorosa (bloqueio correto de `openai/plugins` proprietário e `virattt/dexter` sem `LICENSE`; alerta pertinente sobre ausência de `LICENSE` no próprio Investir). |
| **t3** (fontes) | PR #13 (`9aebddc`) | Catálogo de fontes públicas e termos | **Aprovado** | Sondas HTTP reais e distinção precisa de point-in-time nativo (SEC, Focus, ALFRED) vs arquivamento local (CVM, B3, ANP etc.). Sem chaves gravadas e sem serviços pagos ativados. |
| **t4** (arquitetura) | PR #15 (`f59cd4b`) | Arquitetura, ADRs e contratos entregas 1–2 | **Aprovado com ressalvas** | Desenho coerente (journal `DELETE` para leitura `mode=ro`, isolamento do estado pessoal, leitor em 3 camadas). Ressalvas documentadas em t6/t7: divergência nominal de 6 ferramentas MCP (`iniciar_investigacao` vs `investigacao_iniciar`) e adiamento proposital de `POST /desk/pedir` (painel mantido 100% leitura até aprovação do dono). |
| **t5** (entrega 1) | PR #17 (`3b8100b`) | Evidência rastreável, grafo de cadeias e explorador | **Aprovado após correções** | Núcleo sólido (triggers só de acréscimo + integridade de evidência no SQL). **3 defeitos corrigidos** no commit `26dc56f`: (1) `teses/evidencia.py` colava células `<td>`/`<th>` sem espaço, quebrando conferência ao vivo de `"Direct Customer A 12 %"` no 10-K HTML da SEC; (2) `cadeias.py` definia `caminho()` duas vezes (`profundidade=6` e `10`); (3) `registrar_aresta()` não passava `tem_fato` para `confianca()` e podia levantar `StopIteration` ao fechar lacuna com `fato_id`. |
| **t6** (entrega 2) | PR #19 (`c23f92e`) | Descoberta em linguagem natural, Scout, investigações e MCP | **Aprovado após correções** | Boa arquitetura determinística por padrão (`INVESTIR_LLM=nenhum`), FTS5, isolamento de prompt e testes adversariais. **5 defeitos corrigidos** no commit `19d1df3`: (1) crash `KeyError: 'filtro_aplicado'` na CLI ao rodar `investir-terminal investigar ... --profundidade completa` sem `--agora`; (2) `agentes.risco()` vazava look-ahead (ignorava `em`) e alertava sobre arestas `refutada`/`encerrada`; (3) `agentes.auditor()` somava `aprovadas` mesmo em candidato reprovado e não validava refs `e*`; (4) vazamento de conexões SQLite de `Dados()` no MCP/CLI/trabalhador e falta de `em` em `_extrair()`; (5) caracteres bidi/invisíveis literais em `modelos.py` (alerta Trojan Source) e limite `SAIDA_MAX` medido em caracteres em vez de bytes UTF-8. |
| **t7** (painel web) | PR #21 (`7624e62`) | Explorador, Research Desk e Empresas no painel Starlette | **Aprovado após correções** | Navegação em 8 áreas limpa, rotas antigas preservadas, SVG sem JS dentro da CSP, modo estritamente `ro`. **5 defeitos corrigidos** no commit `df3305b`: (1) `.tr-tabela` herdava `white-space: nowrap` de `.triagem` e forçava `td:last-child { min-width: 260px }`, cortando colunas no desktop (`Relações e evidências` 1427px, `Investigações` 1323px, `Empresas para estudo` 1441px num bloco de 990px); (2) arestas em `hipotese` (`confianca=None`) renderizavam literal `>None<` e classe `c-None`; (3) `_citacao()` aceitava esquemas não-HTTP em `href`; (4) busca no Explorador ignorava `apelidos` de nós (ex.: `"TSMC"` não trazia o tema); (5) `/desk/descobrir` vazava conexões de `Dados()` e `/empresas` contava arestas encerradas/refutadas e chamava `_frase` após fechar `c`. Faltava também teste de guarda JWT nas rotas novas (adicionado). |

---

## 2. Execução de `uv run pytest -q` em cada branch/commit empilhado

Todos os commits da pilha e as referências de base foram executados em worktree destacada limpa (`/tmp/investir-wt-pytest`) com `uv run pytest -q`. Saídas completas em [pytest-pilha.txt](../evidencias/issue-22/pytest-pilha.txt) e [pytest-final.txt](../evidencias/issue-22/pytest-final.txt).

| Referência / Etapa | SHA | Resultado `uv run pytest -q` |
|---|---|---|
| `origin/main` (fase 1) | `f95063a` | `18 passed in 1.79s` |
| `origin/claude/teses-guiadas` (PR #6) | `9b2ceac` | `174 passed, 1 warning in 8.50s` |
| PR #12 · t1 (auditoria) | `06073c7` | `174 passed, 1 warning in 6.06s` |
| PR #11 · t2 (referências) | `d9de64e` | `174 passed, 1 warning in 6.78s` |
| PR #13 · t3 (fontes públicas) | `9aebddc` | `174 passed, 1 warning in 6.47s` |
| PR #15 · t4 (arquitetura) | `f59cd4b` | `174 passed, 1 warning in 6.25s` |
| PR #17 · t5 (entrega 1: evidência/grafo) | `3b8100b` | `194 passed, 1 warning in 11.58s` |
| PR #19 · t6 (entrega 2: descoberta/MCP) | `c23f92e` | `234 passed, 1 warning in 26.47s` |
| PR #21 · t7 (painel web) | `7624e62` | `247 passed, 1 warning in 33.80s` |
| **HEAD pós-revisão (t8, com +9 testes)** | **`df3305b`** | **`256 passed, 1 warning in 39.57s`** |

O único aviso em todas as etapas após a fase 1 é `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated` (pré-existente em `origin/claude/teses-guiadas`).

---

## 3. Verificação dos invariantes

Evidências executadas e salvas em [invariantes.txt](../evidencias/issue-22/invariantes.txt).

| # | Invariante | Status | Evidência (comando / saída / arquivo:linha) |
|---|---|---|---|
| 1 | **Somente leitura no mundo financeiro** (nenhuma ferramenta MCP ou rota que execute ordens) | **OK** | 50 ferramentas MCP registradas em `src/investir/server.py` (incluindo 15 novas em `src/investir/terminal/ferramentas.py`); **0 colisões** com a lista ampliada (`ordem`, `order`, `comprar`, `vender`, `buy`, `sell`, `trade`, `executar`, `enviar`, `transferir`, `pagar`, `aplicar`, `resgatar`, `operar`). Todas as 15 rotas novas em `src/investir/web/app.py:189-203` aceitam apenas `GET`/`HEAD`; `POST` retorna `405` (`tests/test_web.py:417-418`). |
| 2 | **Credenciais fora do código** (sem segredos literais) | **OK** | Varredura regex sobre todo o repositório excluindo `.git`/`.venv`/`docs` retornou **0 segredos literais** (`invariantes.txt` §6). `INVESTIR_SEC_UA`, `INVESTIR_LLM` e `INVESTIR_X_BEARER` são lidos exclusivamente de `os.environ`. Caracteres bidi/invisíveis literais foram removidos de `src/investir/terminal/modelos.py:26` e `tests/test_terminal_descoberta.py:469` (escapes explícitos `\uXXXX`). |
| 3 | **Dados pessoais isolados em `$INVESTIR_HOME`** | **OK** | `src/investir/terminal/banco.py:248-249` e `fila.py:34-35` usam `config.home()`; auditoria AST de imports (`invariantes.txt` §5) e `tests/test_terminal_descoberta.py:501-507` confirmam **0 referências** a `cascade`, `store`, `models`, `sources`, `rv`, `estado.json` ou `politica.json` no pacote `terminal/` e em `web/terminal.py`. `test_prompt_sem_caminho_pessoal` verifica que prompts nunca vazam `config.home()`. |
| 4 | **Cascata intocada** | **OK** | `git diff --stat origin/claude/teses-guiadas..HEAD -- src/investir/cascade.py src/investir/store.py src/investir/models.py src/investir/config.py src/investir/sources/ src/investir/rv/ deploy/` retorna **saída vazia** (zero alterações em relação à base recomendada `9b2ceac`). |
| 5 | **Nenhum serviço pago ativado** | **OK** | `src/investir/terminal/modelos.py:76` define `INVESTIR_LLM` padrão como `"nenhum"` → `executor()` retorna `None` (`invariantes.txt` §5). Nenhum SDK/cliente de API paga (OpenAI, Anthropic, Fiscal.ai, Quartr etc.) foi adicionado em `pyproject.toml`. O caminho opcional do X em `src/investir/radar/coletor.py:225` (pré-existente de `9b2ceac`) segue desligado sem `INVESTIR_X_BEARER`. |
| 6 | **Fontes externas tratadas como dado** | **OK** | `src/investir/terminal/modelos.py:19-28,61-72` aplica `DIRETIVA` (`DADOS_NAO_SAO_INSTRUCOES`), saneamento de controles/zero-width/bidi e neutralização de delimitadores `<<<FIM_DADOS>>>`. `src/investir/terminal/leitor.py:55-118` valida esquema fechado, limite de 16 KB em bytes UTF-8, pontas restritas aos nós-alvo, conferência literal e recusa de frase com instrução dirigida ao modelo. `src/investir/web/terminal.py:536-537` agora recusa links não-HTTP (`javascript:`). |
| 7 | **Evidências com hash, data de publicação e as-of** | **OK** | `src/investir/terminal/banco.py:16-31,224-240` impõe `CHECK` SQL em `publicado_em`, `as_of`, `conteudo_sha256` (64 hex) e triggers que impedem aresta sem evidência, com data divergente ou `sustentada` sem conferência/fato. `evidencia.py:285-286` impede `as_of > publicado_em` (exceto FRE cuja referência pode ser fim do exercício). |
| 8 | **Fatos separados de inferências** | **OK** | `src/investir/terminal/banco.py:37` e `modelo.py:78-94` distinguem `fato_publicado`, `calculo`, `estimativa` e `inferencia`; `fato_publicado` exige evidência conferida e conferência numérica (`evidencia.py:350-369`), `inferencia` proíbe `valor`. O painel (`web/terminal.py:464-467,765-768`) exibe os blocos em colunas separadas e traz aviso explícito de que não é recomendação. |

---

## 4. Conferência por amostragem de 5 arestas da demo contra os documentos originais

Em 2026-12-04, os documentos originais foram baixados diretamente das URLs públicas oficiais (SEC EDGAR com `User-Agent` declarado, portais de RI da NVIDIA, WEG e Novo Nordisk, e portal de Dados Abertos da CVM). Os 4 arquivos de origem citados no `exemplos/cadeias/gravacoes/manifesto.json` tiveram **SHA-256 idêntico byte a byte** aos publicados ao vivo.

| # | Tema / Aresta | Documento original (URL) | SHA-256 conferido | Trecho verificado no documento ao vivo | Resultado |
|---|---|---|---|---|---|
| 1 | **Gargalos de IA** · `MU` (`empresa:sec:0000723125`) `fornecedor` `NVDA` (`empresa:sec:0001045810`) | SEC EDGAR 10-K FY2025: `https://www.sec.gov/Archives/edgar/data/1045810/000104581025000023/nvda-20250126.htm` (HTTP 200, 2.067.632 B) e RI PDF: `https://s201.q4cdn.com/141608511/files/doc_financials/2025/annual/NVIDIA-2025-Annual-Report.pdf` (HTTP 200) | RI PDF: `757b344ab62b...a395cc` (**igual ao manifesto**); EDGAR HTML: `0c25d645794c...7ef9af60` | `"We purchase memory from SK Hynix Inc., Micron Technology, Inc., and Samsung."` | **Confere** no EDGAR HTML e no RI PDF |
| 2 | **Gargalos de IA** · `Direct Customer A` (`empresa:anon:nvda-cliente-a`) `cliente` `NVDA` (exposição `12%`) | Mesmas URLs do 10-K FY2025 da NVIDIA (Item 7 · Concentration of Revenue, coluna `Jan 26, 2025`) | Mesmo SHA-256 acima | `"Direct Customer A 12 %"` | **Confere** no RI PDF; no EDGAR HTML **falhava antes da correção** porque `texto_html` colava `<td>` em `direct customer a12 %`. **Corrigido em `26dc56f`** → agora `conferir_trecho(..., "Concentration of Revenue") == True` ao vivo no EDGAR HTML. |
| 3 | **Gargalos de IA** · `Infraestrutura elétrica` `insumo` `tema:gargalos-ia` (WEG) | RI WEG (Comunicado ao Mercado 23/09/2025): `https://api.mziq.com/mzfilemanager/v2/d/50c1bd3e-8ac6-42d9-884f-b9d69f690602/e08ee3a9-e03a-7705-e0ee-27733c9fdaab?origin=1` (HTTP 200, 68.118 B) | `ea58475c708b...e87b906` (**igual ao manifesto**) | `"These investments specifically target the production of transformers with power ratings from 1 to 10 MVA and voltage up to 46.5 kV, which play a critical role in supporting U. S. expansion of industrial manufacturing, data centers, and grid stability across the United States."` | **Confere** integralmente |
| 4 | **GLP-1** · `NVO` (`empresa:sec:0000353278`) `concorrente` `LLY` (`empresa:sec:0000059478`) | SEC EDGAR Form 20-F 2024: `https://www.sec.gov/Archives/edgar/data/353278/000162828025003920/nvo-20241231.htm` (HTTP 200, 1.389.818 B) e RI PDF: `https://www.novonordisk.com/content/dam/nncorp/global/en/investors/irmaterial/annual_report/2025/novo-nordisk-form-20-f-2024.pdf` (HTTP 200) | RI PDF: `bd93b3085824...4b50a0ba` (**igual ao manifesto**); EDGAR HTML: `7400a46f18b4...15970b` | `"Novo Nordisk and Eli Lilly are the most significant companies in the global GLP-1 market measured by market share."` | **Confere** no EDGAR HTML e no RI PDF |
| 5 | **Saúde BR** · `Hapvida` (`cvm:24392`) `fornecedor` `Rádio e Televisão O Norte` **e** `Bradesco Saúde` `fornecedor` `Fleury` (`cvm:21881`) | CVM Dados Abertos (FRE 2025): `https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/FRE/DADOS/fre_cia_aberta_2025.zip` (HTTP 200, 8.513.541 B) | `335cfec9b980...864e50385` (**igual ao manifesto**) | Hapvida v16 (`DT_RECEB` 2026-05-12): `"Prestação de serviços de planos de assistência à saúde pela Hapvida Assistência Médica S.A. aos funcionários da Rádio e Televisão O Norte S.A"`; Fleury v11 (`DT_RECEB` 2026-04-23): `"Os valores relacionados referem se a contratos de fornecimento de serviços de plano de saúde aos colaboradores do Grupo."` | **Confere** integralmente (ambas as linhas) |

---

## 5. Verificação visual do painel e comparação com as capturas da PR #21

O servidor `INVESTIR_WEB_DEV=1 uv run investir-web` foi executado localmente com os dados gerados por `exemplos/painel/demo.py` e capturado via Chromium do Playwright (1280×900 desktop e 390×844 celular, sem erros de console nem de página).

### Achados na comparação contra PR #21 (`docs/evidencias/issue-20/`)

A inspeção das capturas da PR #21 e a medição DOM em tempo real revelaram **estouro horizontal em 4 das 5 tabelas desktop** porque `terminal.css` aplicou a classe `.triagem` (que define `white-space: nowrap` e `height: 36px` em `painel.css:282`) sem sobrescrever quebra de linha, e ainda aplicou `.tr-tabela td:last-child { min-width: 260px }`:

| Tela (1280×900 desktop, contêiner 990 px) | PR #21 (antes) | Pós-correção (`df3305b`) |
|---|---|---|
| `/explorador/tema/gargalos-ia` — *Relações e evidências* | `scrollW = 1427 px` (**cortava** colunas *Publicada em* e *Evidência* e truncava *"12% da receita de q"*) | `scrollW = 990 px` (**0 overflow**, 5 colunas visíveis) |
| `/desk` — *Investigações* | `scrollW = 1323 px` (**cortava** colunas *Processamento* e *Aberta em*) | `scrollW = 990 px` (**0 overflow**, 9 colunas visíveis) |
| `/desk/1` e `/desk/descobrir` — *Empresas para estudo* | `scrollW = 1441 px` (**cortava** motivos e links de evidência à direita) | `scrollW = 990 px` (**0 overflow**, todos os refs visíveis) |
| `/empresas/WEGE3` — *Cadeias* | `scrollW = 1004 px` (leve estouro horizontal) | `scrollW = 990 px` (**0 overflow**) |
| `/empresas` — *Empresas acompanhadas* | Lacuna vazia de ~250 px antes da última coluna (*Investigações*) causada por `min-width: 260px` | Distribuição proporcional limpa (`scrollW = 990 px`) |

### Capturas pós-correção (`docs/evidencias/issue-22/`)

![Explorador, desktop](../evidencias/issue-22/explorador-desktop.png)
![Tema Gargalos de IA, desktop](../evidencias/issue-22/tema-gargalos-ia-desktop.jpg)
![Tema Gargalos de IA, celular](../evidencias/issue-22/tema-gargalos-ia-celular.png)
![Evidência WEG, desktop](../evidencias/issue-22/evidencia-desktop.png)
![Research Desk, desktop](../evidencias/issue-22/desk-desktop.png)
![Descobrir empresas, desktop](../evidencias/issue-22/desk-descobrir-desktop.png)
![Investigação #1, desktop](../evidencias/issue-22/investigacao-desktop.jpg)
![Empresas, desktop](../evidencias/issue-22/empresas-desktop.png)
![WEGE3, desktop](../evidencias/issue-22/empresa-wege3-desktop.png)

---

## 6. Defeitos objetivos corrigidos nesta revisão

Todos os defeitos objetivos encontrados foram corrigidos em commits pequenos na branch atual, acompanhados de 9 testes de regressão:

1. **`26dc56f` — Extração HTML de tabelas SEC e confiança por fato (`teses/evidencia.py`, `terminal/cadeias.py`, `tests/test_terminal.py`)**
   - Separar células `<td>`/`<th>` com espaço no `_Texto` de `teses/evidencia.py:45-46` (corrige conferência ao vivo de tabelas SEC EDGAR como `"Direct Customer A 12 %"`).
   - Remover definição duplicada de `caminho()` em `terminal/cadeias.py:215-218`.
   - Passar `tem_fato=any(ev.fato_id for ev in evs)` para `confianca()` e aceitar `ev.fato_id` ao fechar lacunas de relação (`cadeias.py:111-112,136,297`).
2. **`19d1df3` — CLI em fila, corte temporal no risco, auditoria, conexões e sanitização (`terminal/cli.py`, `agentes.py`, `investigacoes.py`, `ferramentas.py`, `modelos.py`, `tests/test_terminal_descoberta.py`)**
   - Corrigir `KeyError: 'filtro_aplicado'` em `cli.py:_imprimir_descoberta` ao enfileirar investigação `completa` sem `--agora`.
   - Corrigir look-ahead e filtro de situação em `agentes.py:risco` (`publicado_em <= em` e `situacao = 'sustentada'`).
   - Corrigir contagem de `aprovadas` em `agentes.py:auditor` quando um candidato tem referência inexistente e incluir conferência de refs `e*`.
   - Propagar `em` em `investigacoes.py:_extrair`, proteger `status()` quando `estados` está vazio e fechar conexões SQLite de `Dados()` via `_fechar_dados` em `trabalhar()`, `cli.py` e `ferramentas.py`.
   - Substituir caracteres bidi/invisíveis literais por escapes `\uXXXX` em `modelos.py:26` e `tests/test_terminal_descoberta.py:469`; medir `SAIDA_MAX` em bytes UTF-8 em `modelos.py:118`.
3. **`df3305b` — Tabelas cortadas, hipóteses sem confiança, busca por apelido e segurança no painel (`web/static/terminal.css`, `web/terminal.py`, `tests/test_web.py`)**
   - Corrigir `.tr-tabela` em `terminal.css` (quebra de linha nas células, remoção de `td:last-child { min-width: 260px }`, `tr-nowrap` no `#id`).
   - Tratar `confianca=None` como `"sem confiança"` e classe `c-nenhuma` em `web/terminal.py` (sem `"None"` literal em hipóteses).
   - Validar esquema `http`/`https` em links de `_citacao()`, incluir `apelidos` na busca de temas do Explorador, fechar `Dados()` em `/desk/descobrir`, contar apenas relações ativas em `/empresas` e gerar HTML de hipóteses dentro do contexto aberto de `c` em `/empresas/{ticker}`.
   - Adicionar teste de guarda JWT (`403` sem token, `200` com token) para todas as rotas novas.

---

## 7. Pendências não bloqueantes (para próximas entregas)

- ✅ **Resolvido na missão #25 (PR #30, conferido na revisão #33):** ~~**Comandos somente leitura da CLI entrega 2 criam arquivos vazios:** `terminal/cli.py:_executar_entrega2` chama `banco.conectar()` (e `fila.abrir()` para `investigacao`) mesmo em subcomandos de leitura (`universo contagem`, `custos`, `descobrir`, `investigacao status|consultar|listar|voz`), criando `terminal.sqlite` / `fila.sqlite` em `$INVESTIR_HOME` vazio. O painel e o MCP já usam `abrir_leitura()` sem criar arquivo; alinhar a CLI é melhoria recomendada.~~ Hoje usam `banco.abrir_leitura()` e não criam `terminal.sqlite`/`fila.sqlite` nem `$INVESTIR_HOME`.
- **Heurística `SUSPEITO` no leitor isolado (`terminal/leitor.py:55-58`):** a lista regex de marcas de injeção cobre frases comuns em PT/EN, mas não substitui revisão humana para parafraseamentos indiretos (a defesa real continua sendo o isolamento sem ferramentas + restrição a nós-alvo + trecho literal + autor `leitor:<modelo>`).
- ✅ **Resolvido na missão #25 (PR #30, conferido na revisão #33):** ~~**Consumo de palavras de métrica sem operador em `consulta.py:150`:** se a pergunta contiver `"receita"` sem operador numérico (ex.: `"empresas com receita de nuvem"`), `_filtros_numericos` consome a palavra para evitar laço infinito, impedindo que ela vá para `texto_livre` ou que uma segunda ocorrência com operador na mesma frase seja lida.~~ A palavra sem operador fica no texto livre e a ocorrência seguinte com operador vira filtro.
- **Porte EUA não é point-in-time (`universo.py:188-196`):** usa frames XBRL da SEC (sem `filed`), limitação já declarada na documentação da t6.
- ✅ **Resolvido na missão #25 (PR #30, conferido na revisão #33):** ~~**Divergência de nomes MCP vs arquitetura:** t6 implementou `iniciar_investigacao`, `status_investigacao`, `consultar_investigacao`, `listar_investigacoes`, `cancelar_investigacao`, `resumo_para_voz` (conforme issue #18), enquanto a seção 10.7 de `arquitetura.md` sugeria `investigacao_iniciar` etc. Vale atualizar a seção 10.7 da arquitetura se esses nomes forem considerados definitivos.~~ A §10.7 traz os nomes e assinaturas de `terminal/ferramentas.py` (registrados no `server.py`).
- **Coleta sob demanda de fatos SEC na investigação completa:** `agentes.fundamentalista` lê apenas fatos já ingeridos em `pesquisa.sqlite` (não dispara `sec.ingerir` automaticamente, mantendo a execução determinística/offline; se ausente, abre lacuna explícita).
- **Refinamento de setor BR ("Farmacêutico e Higiene"):** sem `mercado.sqlite` (Fundamentus), empresas de cosméticos/limpeza entram sob `"saude"` com o setor CVM visível no motivo.

---

## 8. Bloqueios e decisões que dependem do Caio

Situação revista em 2026-12-04 (revisão #33, missão #25). A produção (`/opt/investir`) agora segue a `main` com deploy automático a cada 5 minutos, só trocando de versão se `pytest` passar.

1. ~~**Branch `producao` ausente e SHA em produção desconhecido (BLOQUEIO CRÍTICO DE DEPLOY)**~~ — **não se aplica mais:** a produção segue a `main`. O padrão de `deploy/investir-atualizar.sh` passou a ser `${INVESTIR_BRANCH:-main}` (revisão #33).
2. **Estratégia de merge de #1–#6 e `mission/7` para `main`:** superado — a entrega 2 entrou na `main` pela PR #24.
3. ✅ **Resolvido (PRs #31 e #32):** escrita do painel na fila (`POST /desk/pedir`, com `ReadWritePaths=-/var/lib/investir/terminal-fila` no `investir-web.service`, dedupe e limite diário) e units `investir-terminal.{service,timer}` incluídas no deploy.
4. ✅ **Resolvido (PR #30, corrigido na revisão #33):** uso de modelos com o determinístico como padrão (`INVESTIR_LLM` ausente ou `nenhum`); com `INVESTIR_LLM` ligado valem os tetos diários `INVESTIR_LLM_TETO_USD_DIA` / `INVESTIR_LLM_TETO_CHAMADAS_DIA` e o gasto fica em `chamadas_modelo`. Na unit do trabalhador (`ProtectHome=true`) as CLIs de assinatura não rodam: ligar modelos em produção ainda pede configuração própria.
5. **Licença do repositório Investir:**
   - Segue sem arquivo `LICENSE` nem campo `license` em `pyproject.toml`. Definir antes de futuras entregas que considerem `edgartools` (MIT) ou código adaptado de terceiros.
6. **Variáveis externas em produção (`INVESTIR_SEC_UA`, chave FRED e `INVESTIR_X_BEARER`):**
   - Configurar `INVESTIR_SEC_UA` (nome + contato real) fora do Git para coleta ao vivo da SEC; confirmar que `INVESTIR_X_BEARER` (caminho pago do X em `radar/coletor.py`) permanece desligado em produção.
7. **Termos de Fundamentus, Yahoo e brapi / fontes licenciadas:**
   - Nenhuma dependência nova foi criada nas entregas 1–2; confirmar postura antes de expandir cobertura ou adicionar consenso/calendários comerciais (Nasdaq, Quartr, UP2DATA).

---

## 9. Revisão da missão #25 (issue #33): terminal em produção

Revisão independente das PRs #30 (§7 + teto de custo), #31 (`POST /desk/pedir`) e #32 (units do trabalhador), lendo o código e rodando a verificação.

| Verificação | Resultado |
| --- | --- |
| `investir-terminal.service`: `ReadWritePaths` só `terminal/` e `terminal-fila/` (seguido `investigacoes.trabalhar`, `banco.raiz`, `fila.caminho`, `evidencia.abrir_pesquisa`, `teses.evidencia.Dados`, `cadeias.registrar_aresta(offline=True)`); demais bancos em `mode=ro`; mesmo endurecimento do `investir-web.service`; timer `*:0/5` | ok |
| Script cria `terminal` e `terminal-fila` antes de `daemon-reload`/`enable`/`restart` | ok, mas **corrigido** o bootstrap (abaixo) |
| `investir-web.service` ganhou só `ReadWritePaths=-/var/lib/investir/terminal-fila` | ok |
| `/desk/pedir`: mesma origem + Access no middleware, validação de campos, `terminal.sqlite` só em `mode=ro`, dedupe e limite dentro de `BEGIN IMMEDIATE`, HTML escapado | ok (novos testes de concorrência e XSS) |
| CLI de leitura sem criar `.sqlite`; `consulta.py` sem engolir métrica; §10.7 = `server.py`/`ferramentas.py` | ok |
| Teto diário: não consultado em `nenhum`; bloqueia com custo `None` pelo teto de chamadas | ok |
| Teto diário: investigação cai no caminho determinístico | **corrigido** (abaixo) |
| Nada de dado real, e-mail, token ou conteúdo de `/etc/investir/*.env` no repositório (`git grep`) | ok |

Defeitos corrigidos (cada um com teste):

1. **Bootstrap do deploy:** quem instala uma versão é o script da versão *anterior* (o que está rodando). No deploy que trouxe as units do terminal, o script antigo não instalaria `investir-terminal.*`, não habilitaria o timer nem criaria `terminal/` e `terminal-fila/`, e o painel subiria sem a fila gravável (`/desk/pedir` → 503) até o próximo commit. Agora, sem commit novo, o script compara units/script instalados com o repositório e diretórios esperados e, se algo divergir, instala, cria, habilita e reinicia o painel. Testes executam o script num sandbox com `git`/`systemctl`/`install` falsos.
2. **Branch padrão do atualizador:** `producao` (ref inexistente) → `main`.
3. **Teto diário esvaziava a investigação:** com o teto atingido, a primeira chamada (interpretação) levantava `OrcamentoEsgotado` e a investigação completa terminava em `aguardando_dados` sem candidatos. Agora `TetoDiario` pula só as etapas com modelo e o resto segue determinístico, com lacuna explícita. Valor inválido nas variáveis de teto falha fechado (nenhum modelo é chamado) em vez de derrubar a investigação, e `investir-terminal custos` mostra o erro em vez de quebrar.

Não corrigido (registrado): a soma do teto diário não é atômica entre processos (trabalhador e CLI simultâneos podem passar do teto por uma chamada cada); o rodapé do painel ainda diz "Somente leitura" embora radar, teses e fila gravem nos próprios diretórios; `systemd-analyze verify` não existe no container e deve ser rodado no servidor.

Evidências em `docs/evidencias/issue-33/`.
