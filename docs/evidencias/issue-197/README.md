# Evidências — issue #197 (M7 · t3: versões e diff na CLI, no MCP e na ficha)

- Missão #192, parte t3. Branch `agente/197-expor-versoes-e-diff-de-documentos-na-cl` (integra em `mission/192`).
- Data: 08/12/2026. Sem rede, sem modelo, sem navegador e sem capturas de tela.

## O que foi conferido

Superfícies novas, todas em cima do motor já entregue em #194 e #196:

- `investir-pesquisa documentos` (`registrar`, `versoes`, `diff`). Só `registrar` grava, e só em `$INVESTIR_HOME/pesquisa/`.
- `investir-terminal documentos` (`versoes`, `diff`) abre `pesquisa.sqlite` com `banco.abrir_leitura()` (`mode=ro`).
- Ferramentas MCP `pesquisa_documentos_versoes` e `pesquisa_diff_documentos`, com `readOnlyHint=True`.
- Bloco somente leitura «Mudanças em documentos oficiais» em `/empresas/{ticker}`, mais uma linha em «O que mudou» quando o diff compatível tem seção alterada.

Não houve rota nova, mudança em `web/app.py` / `Guarda`, JavaScript, CSS novo, `deploy/` ou systemd.

## Comandos e resultado

| Comando | Resultado | Exit |
|---|---|---:|
| `uv run pytest -q tests/test_pesquisa.py tests/test_terminal.py tests/test_terminal_descoberta.py tests/test_teses.py tests/test_documentos_diff.py tests/test_mudancas_materiais.py tests/test_web.py tests/test_store_server.py::test_nenhuma_ferramenta_de_ordem` | `432 passed, 1 warning in 84.47s` | 0 |
| `uv run pytest -q` | `1060 passed, 1 skipped, 1 warning in 229.64s` | 0 |

O único skip é `tests/test_gestoras_smoke.py`, que só roda com `INVESTIR_SMOKE_REDE=1`. O warning é o aviso já existente do Starlette sobre `httpx` no `TestClient`.

A suíte completa inclui os arquivos de aceite da issue e `test_nenhuma_ferramenta_de_ordem`. Saída resumida em [suite-completa.txt](suite-completa.txt).

## Controles que os testes novos travam

- Registrar com arquivo ausente não cria `pesquisa/`. `versoes` e `diff` com base ausente devolvem lacuna `base_ausente` («Nada foi criado») e não criam pasta, na pesquisa, no terminal e no MCP.
- Duas chamadas de diff do mesmo par devolvem o mesmo `diff_hash` (64 hex). A prova traz trecho, hash, seção, página, localizador e período.
- Período anual contra trimestral no mesmo documento: `compativel=false`, `status=periodo_incompativel`, exit 0, sem o texto do arquivo e sem o número que só estava nele.
- `--anterior v9` e versão publicada depois do corte: exit 1 (`versao_inexistente` / `versao_fora_do_corte`), sem trecho.
- `--max-secoes 0` lista `secoes_nao_lidas` e não devolve seção alterada.
- Depois de gravar, `investir-terminal documentos` não muda nenhum byte de `pesquisa/` (sqlite inclusive). Artefato adulterado no disco: recusa `artefato_invalido`, exit 0, sem o texto trocado, sqlite idêntico.
- MCP: os dois nomes e as descrições não contêm verbo de execução financeira; home inexistente não é criada; o diff com base gravada também não altera a árvore de `pesquisa/`.
- `GET /empresas/{ticker}` com JWT ausente: 403. Com duas versões: seção alterada, trecho literal, página, período e `diff_hash` só dentro de `<details>`. Período incompatível vira lacuna sem o número sentinela. Artefato adulterado vira recusa sem o texto trocado. Título `<script>` e trecho `<img onerror>` saem escapados; `javascript:` não vira `href`; `https://` ganha `rel="noopener"`. Uma versão declara que falta a outra. Empresa sem versão e banco antigo sem a tabela não ganham o bloco e não dão 500. Ticker desconhecido continua 404. Os bytes de `pesquisa/` ficam iguais depois dos GETs.

## Conferência visual para o dono (preview, sem captura)

Esta parte não publica nem abre o painel. No preview do PR, com uma empresa que já tenha versões em `pesquisa.sqlite` (sem versão cadastrada o bloco não aparece, de propósito):

- Bloco «Mudanças em documentos oficiais»: categoria, localizador, página, período, trecho entre aspas e diff resumido.
- «Detalhes técnicos» recolhido, com o hash completo; fora dele, só o prefixo de 12 caracteres.
- Estado de lacuna quando o período é incompatível, e recusa quando o artefato não confere, sem número inventado.
- Uma linha curta em «O que mudou» só se o diff compatível tiver seção alterada.
- Computador e largura estreita (~390 px): a tabela usa a rolagem horizontal que o painel já tem. Não há JavaScript novo.

Rota: `/empresas/{ticker}` (no ar, depois da missão, [ficha](https://investir.mnrs.com.br/empresas/WEGE3); o bloco depende de versões já gravadas na base daquele ambiente).
