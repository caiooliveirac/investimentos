# Evidência integrada da missão #201 (M8 · Catalisadores comprovados e um piloto setorial)

Parte r2f1 (#226). Auditoria do candidato integrado contra REQ-1..REQ-4, sem navegador, sem modelo, sem rede real.

## Sincronização

| Ref | SHA |
| --- | --- |
| `origin/main` (= merge-base) | `cf13d2714f2544735e6167cff156836cb3a2871c` |
| Candidato (`origin/mission/201`, ponto de partida desta parte) | `28fa90dadc748b73c6a9940048de587728498e5f` |

`origin/main` não avançou além de `cf13d27`; não havia o que integrar e nada da missão foi perdido.

## Resultado da auditoria

Nenhuma lacuna nova em REQ-1, REQ-2, REQ-3 ou REQ-4: os achados abertos pelos revisores (validade ausente, datas sem prova, recibo órfão no menu etc.) já estavam fechados por cor1..cor3 (#210, #215, #220), com testes. Nenhum código de runtime foi alterado nesta parte; só evidência.

## Execuções (arquivos nesta pasta)

| Arquivo | Comando | Resultado |
| --- | --- | --- |
| `req1-pytest.txt` | `uv run pytest -q tests/test_pesquisa.py tests/test_terminal_descoberta.py` | 220 passed |
| `req2-pytest.txt` | `uv run pytest -q tests/test_catalisadores.py tests/test_revisao_issue_38.py tests/test_gestoras_fontes.py` | 82 passed |
| `req3-pytest.txt` | `uv run pytest -q tests/test_terminal.py tests/test_web.py tests/test_teses.py` | 199 passed |
| `pytest-completo.txt` | `uv run pytest -q` | 1092 passed, 1 skipped |
| `checagens.txt` | `git diff --check`; `checar_pr.py --base origin/main` e `--base origin/mission/201` | 0 ocorrências |

## Matriz contrato → código → teste → resultado

### REQ-1 · Research Desk, piloto de software

| Contrato | Código | Teste | Resultado |
| --- | --- | --- | --- |
| Contrato declarativo fechado, sem execução dinâmica | `src/investir/pesquisa/setorial.py:192` (`_proibir_codigo`), `:218` (`validar_definicao`) | `tests/test_pesquisa.py:1753` | ok |
| Fórmula determinística (crescimento, margem), unidade, período fiscal | `setorial.py:57`, `:65`, `:607` (`_periodo`) | `test_pesquisa.py:1783`, `:1871` | ok |
| Fonte, documento, hash das entradas | `setorial.py:595` (`_calculado`) | `test_pesquisa.py:1783` | ok |
| Validade vigente e vencida | `setorial.py:570` (`_validade`), `:421`, `:461`; DIAS_VALIDADE `:30` | `test_pesquisa.py:1811` | ok |
| Limitações e lacuna por indicador | `setorial.py:585` (`_lacuna`) | `test_pesquisa.py:1783`, `:1871` | ok |
| Recusa a setor amplo CVM e a outro setor | `setorial.py:305` (`classificacao_sustentada`), `:352` | `test_pesquisa.py:1753` | ok |
| Versão posterior à data-base ignorada | `setorial.py:370` | `test_pesquisa.py:1821` | ok |
| Investigação completa, dois emissores, sem modelo | `src/investir/terminal/investigacoes.py`, `agentes.py:206-222` (validade e fonte visíveis) | `test_terminal_descoberta.py:419` | ok |

### REQ-2 · Calendário com prova e histórico

| Contrato | Código | Teste | Resultado |
| --- | --- | --- | --- |
| CVM IPE: coleta, data expressa, documento | `fontes.py:905` (`coletar_ipe`) | `test_catalisadores.py:171`, `:663` | ok |
| SEC EDGAR: submissions e documento datado | `fontes.py:1474` (`coletar_sec`) | `test_catalisadores.py:218`, `:754` | ok |
| Falsificadores e Oficina | `fontes.py:271` (`escopo_emissores`), `:394` (`vinculos_autorizados`) | `test_catalisadores.py:955`, `:1567`, `:1762` | ok |
| Confirmado exige dia e documento com SHA-256; competência não confirma | `banco.py:640` (`registrar_revisao`) | `test_catalisadores.py:1288`, `:1553` | ok |
| Inferido marcado; atraso `Vencido, sem confirmação`; ocorrido fora dos próximos | `banco.py:1367`, `:1530` (`proximos_eventos`) | `test_catalisadores.py:171`, `:857` | ok |
| Republicação, cancelamento, fora de ordem, duplicata, eventos distintos do mesmo emissor | `modelo.py:539`, `:647`; `banco.py:640` | `test_catalisadores.py:857`, `:1716` | ok |
| Fuso America/Bahia | `modelo.py:328` (`hoje_painel`) | `test_catalisadores.py:1075`, `test_web.py:3531` | ok |
| Tabelas só-acréscimo, compatíveis com banco antigo | `banco.py` (triggers `gc_*`) | `test_catalisadores.py:97`, `:552` | ok |
| Comandos `coletar` e `reconciliar` | `comandos.py:33`, `:54`, `:110`; `fontes.py:2232` | `test_catalisadores.py:171`, `:528` | ok |

### REQ-3 · `/catalisadores`, menu e voz

| Contrato | Código | Teste | Resultado |
| --- | --- | --- | --- |
| 403 sem JWT, 200 com JWT; lista e detalhe | `web/catalisadores.py:517` (`tela`), `:769` (`detalhe`) | `test_web.py:3351` | ok |
| Links de empresa, tema, tese e Oficina só se comprovados; sem tese artificial | `web/catalisadores.py:229`, `:271`, `:350`, `:404` | `test_web.py:3351`; `test_catalisadores.py:404` | ok |
| Estado vazio útil | `web/catalisadores.py:506` (`_vazio`) | `test_catalisadores.py:404`; `test_web.py:3167` | ok |
| Menu condicional (memória íntegra vs adulterada/ausente) | `estudo.py:408`, `web/paginas.py:124` | `test_web.py:3167`, `:3248`, `:3292` | ok |
| `resumo_para_voz` ≤ 400 caracteres, lacunas, sem recomendação | `terminal/investigacoes.py:528`, `:627` | `test_terminal.py:864`, `:994` | ok |
| CLI e MCP com o mesmo payload | `investigacoes.py:627` | `test_terminal.py:864` | ok |

### REQ-4 · Piloto BR/EUA e fora do menu sem tese

| Contrato | Código | Teste | Resultado |
| --- | --- | --- | --- |
| BR/EUA, prazo de falsificador, confirmado distinto de inferido | `fontes.py:905`, `:1474`; `banco.py:1530` | `test_catalisadores.py:171`, `:218`, `:857` | ok |
| Fora do menu sem tese adotada; pré-requisito explicado | `estudo.py:408`; `web/catalisadores.py:506` | `test_web.py:3167`, `:3248` | ok |

## Controles negativos cobertos

Setor amplo CVM e outro setor sem número; contrato com código; validade vencida sem número; versão posterior à data-base; denominador, unidade, período e número não finito; competência sem dia não confirma; cancelamento negado; versão antiga fora de ordem; recibo órfão e memória adulterada ocultam o menu; 403 sem JWT.

## Evidências das partes

`docs/evidencias/issue-202/` (#202), `issue-203/` (#203), `issue-206/` (#206), `issue-210/` (#210), `issue-215/` (#215), `issue-220/` (#220).

## Para o operador conferir (sem captura de tela)

- `/catalisadores`: data, selo Confirmado / Inferido / `Vencido, sem confirmação`, fonte (`CVM IPE`, `SEC EDGAR`), SHA-256, links só onde existe alvo.
- `/desk/{id}` de uma investigação de software: crescimento, margem, validade, limitações e lacunas.
- Menu: «Catalisadores» só aparece com tese registrada vigente.

## Aguarda operador

Produção e adoção de tese real: sem tese real em acompanhamento o piloto permanece fora do menu (pré-requisito registrado). Nada foi implantado; somente leitura, sem alerta de compra, sem fornecedor pago.
