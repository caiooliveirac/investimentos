# Evidências consolidadas — Missão #147 (M5 determinística: critérios 1, 2, 3 e 5)

Consolidação da entrega das partes `t1` (#148), `t2` (#149), `t3` (#153), `t4` (#150) e da
revisão adversarial independente `t5` (#156) na branch de integração `mission/147`.

- **Recorte entregue:** 100% determinístico, custo zero, somente leitura no mundo financeiro,
  **0 chamadas de modelo de IA** (`INVESTIR_LLM` desligado), nenhuma fonte paga e nenhuma rede
  real nos testes.
- **Revisão adversarial e correções da t5:** detalhadas em
  [../issue-156/README.md](../issue-156/README.md).
- **Código verificado (commit de código + testes):** `995ddcd2426f59b159c74623dcb60995cf9eebe6`
  (executado como usuário sem privilégio `uid=1000(agente)`).

## 1. Verificações exigidas por `AGENTS.md`

| Verificação | Comando | Resultado real | Saída |
|---|---|---|---|
| Suíte focada M5 (6 arquivos) | `uv run pytest -q tests/test_terminal_descoberta.py tests/test_pesquisa.py tests/test_triagem.py tests/test_deploy.py tests/test_web.py tests/test_ingestao_sec.py` | **369 passed**, 0 failed (6m22s) | [pytest-focado.txt](pytest-focado.txt) |
| Suíte completa (sem privilégio) | `uv run pytest -q` | **937 passed, 1 skipped**, 0 failed (8m07s) | [pytest-completo.txt](pytest-completo.txt) |
| Espaços e conflitos | `git diff --check` e `git diff --check origin/main...HEAD` | **ok** (0 problemas) | [checar-pr.txt](checar-pr.txt) |
| Segredos e dados locais (contra `origin/main`) | `python3 scripts/checar_pr.py --base origin/main` | **ok** (`git diff --check: ok`; 0 ocorrências) | [checar-pr.txt](checar-pr.txt) |
| Demonstração offline BR/EUA fora dos pilotos | `uv run python docs/evidencias/issue-147/demo_m5_offline.py` | **ok** (exit 0, 0 chamadas LLM, sem rede) | [demo-m5-resultado.json](demo-m5-resultado.json) |

> Observação: o único `skipped` da suíte completa é pré-existente na árvore; nenhum teste da M5 foi pulado.

## 2. Demonstração reproduzível offline (BR e EUA fora dos pilotos, sem patrimônio)

Script autocontido: [demo_m5_offline.py](demo_m5_offline.py) · saída JSON gerada:
[demo-m5-resultado.json](demo-m5-resultado.json).

Executa em diretório temporário descartável (`tempfile.TemporaryDirectory`), com `INVESTIR_LLM`
desligado, `INVESTIR_YAHOO_AUTORIZADO` e `INVESTIR_FUNDAMENTUS_AUTORIZADO` ausentes, e HTTP
simulado exclusivamente via `httpx.MockTransport` (sem rede real nem patrimônio).

### Emissor BR fora dos pilotos: `FICT3` (`cvm:99001`, Máquinas e Equipamentos, `BRL`)

- Resolvido por cadastro local (`mercado.sqlite` + cadastro CVM em cache + `terminal.sqlite`), fora
  de `dossie.PILOTOS`.
- **Pacote congelado (`data_base = 2025-06-30`):** hash
  `4bfc2d8b7aedf2186549e94c363c4485c4d9e3b1fd57ec84656da311e5798898`.
  Todas as premissas registram `valor`, `origem`, `refs`, `unidade`, `fonte` e `data`.
- **Taxa-base CVM (`data_base <= 2025-06-30`, sem financeiras, porte ≥ R$ 500 mi):** amostra
  `n = 19` (4 emissores), mediana `8,0% a.a.`, crescimento exigido `7,78% a.a.`, percentil `31,6%`,
  `68,4%` atingiram o alvo.
- **Reprodução pura após mutação do banco:** após `UPDATE fatos SET valor = valor * 5`,
  `dossie.montar` gera novo hash, mas `dossie.reproduzir(pacote)` — com `sqlite3.connect` e
  `httpx.Client` bloqueados — reproduz exatamente o mesmo resultado e o mesmo hash congelado.
- **Crescimento exigido `0,0%` não vira lacuna:** com preço ajustado para raiz exata `0.0`,
  confirmado em todos os 4 pontos:
  - Motor (`valuation.reverso` / `dossie.reproduzir`): raiz `0.0` (sem resíduo flutuante).
  - Triagem (`triagem.expectativa`): `crescimento_exigido_5a == 0.0`.
  - Desk (`agentes.valuation`): `Afirmacao(tipo="estimativa", valor=0.0)` e 0 lacunas.
  - Painel web (`/empresas/FICT3`): exibe `0,0% a.a.` e não mostra mensagem de sem solução.

### Emissor EUA fora dos pilotos: `FICU` (`sec:0000999001`, SIC 3561 Pumps & Pumping Equipment, `USD`)

- **Enfileiramento SEC sob demanda (Desk):** investigação completa `"empresas industriais nos EUA"`
  enfileira 1 pedido em `pedidos_sec` (`cik=0000999001`); `pesquisa.sqlite` fica byte a byte idêntico
  (`total_changes == 0`). Repetir a investigação não duplica o pedido (`pedidos_sec == 1`).
- **Ingestão isolada simulada (`ingestao_sec.processar_fila`):** com `INVESTIR_SEC_UA` sintético
  (`Investir-Demo-M5 demo@invalid.test`), executa 2 requisições simuladas (`companyfacts` + `submissions`),
  ingere **55 fatos** (incluindo fato de 2025 publicado em 2026 que fica de fora da data-base `2025-06-30`),
  não altera `fila.sqlite` (bytes idênticos), não vaza o UA na saída JSON e é idempotente na repetição
  (`sem_pendencias`).
- **Execução posterior no Desk:** 2ª investigação gera evidências `armazem='fato'` (`6` registros) com
  `fato_id` e `publicado_em <= 2025-06-30`, auditoria com **0 reprovações** e **0 chamadas LLM**.
- **Pacote congelado (`data_base = 2025-06-30`, preço registrado em `USD` sem Yahoo):** hash
  `df392aef4365a84b4488d5c8f3387738c087aa0a53e8ee5ae094278af92cf9e1`, reproduzido com igualdade
  exata após mutar o banco em 5× (com SQLite e HTTP bloqueados).
- **Point-in-time honesto (`point_in_time_integral: false`):** declara explicitamente anacronismo
  de `Damodaran 2026-01` para `2025-06-30` e recusa de frames XBRL da SEC em consulta histórica.

### Resumo da renderização HTML (rotas reais via `TestClient`, sem navegador)

| Rota | Status | Tamanho | Verificações confirmadas |
|---|---:|---:|---|
| `GET /empresas/FICT3` | 200 | 14.943 B | Fatos oficiais com fonte/publicação, DCF reverso `0,0% a.a.`, taxa-base, premissas com `% a.a.`, aviso `Point-in-time: Damodaran 2026-01`, link `/ativo/FICT3` sem duplicar `grafico.js`, 0 palavras de recomendação |
| `GET /ativo/FICT3` | 200 | 6.349 B | Link discreto `/empresas/FICT3` ("Ficha de pesquisa: fatos, premissas e DCF reverso"), `grafico.js` mantido apenas na ficha de mercado, 0 palavras de recomendação |
| `GET /empresas/FICU` | 200 | 18.922 B | Badge `Fatos SEC disponíveis`, valores em `US$`, link público EDGAR (`https://www.sec.gov/Archives/edgar/data/999001/...`), investigações/candidatos, premissas e lacunas, 0 palavras de recomendação |
| `GET /empresas/BANC3` | 200 | — | Aviso `DCF FCFF genérico não se aplica a BANC3`, sem números DCF |
| `GET /empresas/ADUL3` | 200 | — | Aviso `hash divergente`, nenhum número adulterado (`777777`) exibido |

Durante todos os GETs acima, `pesquisa.sqlite` permaneceu **byte a byte idêntico** (estritamente
somente leitura).

## 3. Controles negativos verificados

| Controle negativo | Comportamento provado | Onde está provado |
|---|---|---|
| Bancos, financeiras, FII e REIT | `aplicavel=False`, `dcf_base=None`, diagnóstico explícito em `BANC3`, `FIIX11`, `FBNK`, `REIX`; `FBNK`/REIT não enfileirados na SEC; ficha web recusa FCFF sem inventar números | `demo_m5_offline.py`, `test_pesquisa.py`, `test_triagem.py`, `test_terminal_descoberta.py`, `test_web.py` |
| Base/período futuro rejeitado | Fatos com `publicado_em > em` ou `fim > em`, pacote futuro (`2099`), triagem futura (`2099`), fundamentos/técnico/preço futuros rejeitados | `test_pesquisa.py`, `test_terminal_descoberta.py`, `test_web.py` |
| Damodaran e frames SEC em consulta histórica | `point_in_time_integral=False`; Damodaran `2026-01` sinalizado como anacronismo; `series_us` devolve amostra vazia sem chamar `sec.frame`; `scout` sinaliza universo da última carga e recusa porte/liquidez históricos | `demo_m5_offline.py`, `test_pesquisa.py`, `test_terminal_descoberta.py`, `test_web.py` |
| SEC bloqueada sem `INVESTIR_SEC_UA` | `processar_fila` devolve `bloqueada` com 0 requisições HTTP e sem vazar valor do UA; `taxa_base.series_us` na data atual degrada para lacuna sem erro | `demo_m5_offline.py`, `test_ingestao_sec.py`, `test_pesquisa.py`, `test_terminal_descoberta.py` |
| Isolamento de escrita no disco | Terminal nunca escreve em `pesquisa/`; `investir-pesquisa ingerir-sec` roda sob usuário sem privilégio com `home`/`terminal-fila`/`terminal`/`radar` em `0o555`/`0o444` e escreve só em `pesquisa/`; `investir-pesquisa-sec.{service,timer}` em `deploy/investir-atualizar.sh` | `demo_m5_offline.py`, `test_deploy.py`, `test_terminal_descoberta.py` |
| CIK inválido em todas as entradas | Rejeitado em `sec.validar_cik`, `fila.pedir_sec`, `ingestao_sec`, `agentes.pedir_sec_sob_demanda`, `dossie.resolver_empresa`, `pesquisa.cli`, `DocumentoSEC` e `empresa_pesquisa` | `demo_m5_offline.py`, `test_ingestao_sec.py`, `test_pesquisa.py` |
| Pacote adulterado, ilegível, XSS e Access | Hash divergente/JSON ilegível viram lacuna sem exibir números; XSS escapado (inclusive `amostra`); rotas `/empresas/{ticker}` exigem JWT Access (403 sem token) e fecham todas as conexões SQLite | `demo_m5_offline.py`, `test_web.py` |
| Custo zero e guardas de fontes | 0 chamadas LLM (`chamadas_llm == 0`); nenhuma nova dependência paga; `INVESTIR_YAHOO_AUTORIZADO`, `INVESTIR_FUNDAMENTUS_AUTORIZADO` e `INVESTIR_RADAR_YAHOO_AUTORIZADO` intactos | `test_pesquisa.py`, `test_terminal_descoberta.py`, `demo_m5_offline.py` |

## 4. Limitações e pendências explícitas

- **Critério 4 da M5 (interpretação de perguntas por IA com 12 perguntas públicas):** **pendente
  até M4 e decisão explícita do Caio**. Nenhum modelo de IA foi ligado neste recorte (`INVESTIR_LLM`
  permanece desligado; `chamadas_llm == 0`).
- **Aceite operacional em produção (VPS): aguarda operador.** Testes locais e demonstração offline
  com fixtures sintéticas não equivalem a aceite em produção. Após a integração na `main` via PR e
  deploy exclusivo pelo `deploy/investir-atualizar.sh`, o operador deve confirmar na VPS:
  1. SHA instalado e convergência das units (`investir-pesquisa-sec.service`, `investir-pesquisa-sec.timer`
     e `systemd-analyze verify`) com `ReadWritePaths=/var/lib/investir/pesquisa`.
  2. Presença/formato válido de `INVESTIR_SEC_UA` em `/etc/investir/radar.env` (sem exibir valor).
  3. Execução real de `investir-pesquisa ingerir-sec` atendendo um pedido da fila, gravação em
     `pesquisa.sqlite` (`fatos` e `ingestao_sec_execucoes`) e abertura do link público EDGAR na ficha
     `/empresas/{EUA}` (ou confirmação de lacuna caso indisponível).
  4. Saúde operacional (`/saude`, `/saude/pronto`, `/saude/detalhe`, `/api/saude`) e integridade da
     memória (`integra`) preservadas.

## 5. Checklist visual curto para o dono (preview do painel, sem capturas de tela)

Ao abrir o preview autenticado do painel (desktop e celular ~390 px):

1. **`/empresas/{BR}`** (ex.: uma ação BR não financeira com pacote/triagem):
   - Tabela **Fatos oficiais e fontes** legível (rolagem horizontal no celular), com período anual/acumulado,
     data de publicação e link do documento abrindo em nova aba.
   - Bloco **DCF reverso e taxa-base**: cartão “Crescimento exigido (5 anos)” mostra valor claro (inclusive
     `0,0% a.a.` sem cara de erro/lacuna), preço usado com data/moeda/fonte, comparação com taxa-base,
     ressalva setorial (quando aplicável) e avisos **Point-in-time** visíveis abaixo dos cartões.
   - Bloco **Premissas do pacote congelado**: taxas anuais formatadas em `% a.a.` (não `0,1x`), com unidade,
     regra/origem, fonte, data e hash curto do pacote.
   - Botão **“Cotações, gráfico, nota e notícias”** levando para `/ativo/{BR}`, sem gráfico duplicado na ficha
     de pesquisa.
2. **`/empresas/{EUA}`** (ex.: empresa EUA com fatos ingeridos e outra com ingestão SEC pendente/bloqueada):
   - Badge de estado SEC coerente (`Fatos SEC disponíveis`, `Ingestão SEC na fila`, `Ingestão SEC bloqueada (configuração)`
     ou `Ingestão SEC não solicitada`), valores em `US$`, link público EDGAR do 10-K/10-Q e bloco **Investigações**
     listando os candidatos e afirmações ligadas ao ticker.
   - Para banco/financeira/FII/REIT: aviso explícito de que o FCFF genérico não se aplica, sem números DCF.
3. **`/ativo/{BR}`**:
   - Link discreto **“Ficha de pesquisa: fatos, premissas e DCF reverso”** no cabeçalho levando de volta a
     `/empresas/{BR}`, sem competir com preço/gráfico/nota de mercado.
