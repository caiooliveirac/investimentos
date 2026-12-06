# Evidências — Issue #119 (t1 da missão #116)

**Escopo:** Bluesky público por autor via AppView sem login (`app.bsky.feed.getAuthorFeed`), cota semanal generalizada por fonte/tipo, timeout seguro por grupo HTTP e integração de subfontes `bluesky:` em `base.py` e `saude.py`.

## Alterações principais
- `src/investir/radar/discussoes.py`: constante `BSKY_AUTOR_FEED`, parser puro `de_feed_autor_bluesky()` e coletor HTTP `bluesky_autor()` (sem login), filtrando reposts puros (`reasonRepost`), mantendo posts originais, fixados (com deduplicação interna) e quote-posts (`record#view` e `recordWithMedia#view`), extraindo tickers por código e nome de pregão, e respeitando janela `dias` (padrão 14) e `max` (padrão 5). Mantidos `bluesky()` e `de_posts_bluesky()` para busca autenticada opcional.
- `src/investir/radar/coletor.py`:
  - Generalização da cota semanal via `_teto_semanal()` e `_cota_semanal()`, aplicada em leads, feeds RSS com `cota_semanal`, YouTube e autores Bluesky (tanto `lead` quanto `discussao`), descontando chaves já gravadas antes de podar.
  - Em `rodar_discussoes()`: subfonte `bluesky` retorna `desabilitada` sem requisição HTTP quando nenhuma credencial `INVESTIR_BSKY_*` está definida (evitando HTTP 403), retorna `erro` sem vazar valores se apenas uma credencial estiver preenchida, e mantém o fluxo autenticado opcional quando ambas estão configuradas.
  - Em `rodar_discussoes()`: coleta isolada por autor em `cfg["bluesky_autores"]` com chave `bluesky:<nome>`, respeito a `robots.txt` com cache por host, cota semanal e deduplicação.
  - Em `_rodar()`: timeout HTTP de 30s para `feeds` e `discussoes`, preservando 600s para `cda` e `historico`.
- `src/investir/radar/base.py`: `grupo_fonte()` e `_resultado_registrado()` reconhecem o prefixo `bluesky:` no grupo `discussoes`.
- `src/investir/saude.py`: mapa de prefixos anonimizados em `_radar()` inclui `"bluesky": "Autor Bluesky"`, impedindo `KeyError` e vazamento de nomes/handles em `/api/saude` e `/saude/detalhe`.
- `src/investir/radar/padrao.json`: **não alterado** (fronteira reservada à parte `t3`).

## Comandos executados e resultados

1. Testes focados (Bluesky público por autor, cota, robots, timeouts, modo autenticado, registro legado):
   ```bash
   uv run pytest -q tests/test_radar_bluesky.py
   ```
   Resultado: `11 passed in 1.20s` (HTTP 100% simulado via `httpx.MockTransport`, sem rede real).

2. Testes de regressão do Radar e da Saúde:
   ```bash
   uv run pytest -q tests/test_radar_bluesky.py tests/test_radar.py tests/test_saude.py
   ```
   Resultado após ajuste final de fixture: todos verdes (verificado também na suíte completa).

3. Suíte completa de testes:
   ```bash
   uv run pytest -q
   ```
   Resultado: `719 passed, 1 skipped, 1 warning in 469.67s`.

4. Guardas de PR e higiene de diff:
   ```bash
   git diff --check
   python3 scripts/checar_pr.py --base origin/main
   ```
   Resultado: `git diff --check: ok` · `Segredos/dados locais: 660 arquivos; 0 ocorrências.`

## Controles negativos verificados
- Sem `INVESTIR_BSKY_HANDLE` nem `INVESTIR_BSKY_APP_PASSWORD`: nenhuma requisição enviada a `searchPosts` ou `createSession`; subfonte `bluesky` marcada como `desabilitada` sem degradar o grupo `discussoes`.
- Apenas uma variável `INVESTIR_BSKY_*` definida: subfonte `bluesky` retorna `erro` de configuração incompleta, sem requisição HTTP e sem vazar o valor configurado.
- Erro de login em `_cliente_bluesky`: não interrompe `google_noticias` e não vaza credenciais em JSON, logs, tabela `coletas` nem `/radar`.
- `robots.txt` vetando `/xrpc/` ou retornando 503: `getAuthorFeed` não é consultado (`desabilitada` no veto; `erro` na indisponibilidade).
- Subfonte `bluesky:<sentinela>` em `saude.resumo()`: anonimizada como `bluesky:1` (`Autor Bluesky 1`), sem expor nome ou handle no payload.
- Reposts puros (`reasonRepost`), posts mais antigos que `dias`, tipos diferentes de `lead`/`discussao` e payloads sem chave `"feed"` são filtrados/rejeitados.

## Limitações e pendências
- Todos os testes foram executados offline com HTTP simulado em diretórios temporários; a lista curada de autores públicos em `padrao.json` e a validação contra a AppView real fazem parte da etapa `t3` (#121).
- A exibição dedicada das novas fontes na faixa de vozes e nas pautas do painel faz parte da etapa `t2` (#120).
- Aceite operacional em produção (deploy pelo atualizador automático e execução de `investir-radar feeds discussoes` no servidor): **aguarda operador** após integração da missão #116 na `main`.
