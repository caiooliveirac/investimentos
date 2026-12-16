# Evidência integrada da missão #201 (M8 · Catalisadores comprovados e um piloto setorial)

Partes r2f1 (#226) e r3r3_req3 (#235). Auditoria do candidato integrado contra REQ-1..REQ-4, sem navegador, sem modelo, sem rede real. A matriz histórica abaixo vale para o candidato `d0cde87` (`mission/201` com #233 e #234) mais os testes de regressão da #235.

A #249 (código `441a641`) acrescentou testes explícitos de aceite por requisito e a recusa de escala mista no piloto. Os números dessa execução estão em `docs/evidencias/issue-249/` e na seção «Aceite explícito da #249».

## Sincronização

| Ref | SHA |
| --- | --- |
| `origin/main` (= merge-base) | `cf13d2714f2544735e6167cff156836cb3a2871c` |
| Candidato da #226 (`origin/mission/201`) | `28fa90dadc748b73c6a9940048de587728498e5f` |
| Base da #235 (`mission/201` com período anual real e prova por evento) | `d0cde87` |
| Base da #260 (`origin/mission/201` após #249) | `6264be6` |
| Candidato da #260 (`r5r5_req3_req4`, código + testes) | `68003f5` |

`origin/main` não avançou além de `cf13d27`; não havia o que integrar e nada da missão foi perdido.

## Resultado da auditoria

Nenhuma lacuna nova em REQ-1, REQ-2, REQ-3 ou REQ-4: os achados abertos pelos revisores (validade ausente, datas sem prova, recibo órfão no menu etc.) já estavam fechados por cor1..cor3 (#210, #215, #220), com testes. Na #235 as três superfícies (`web/catalisadores.py`, `comandos.py`, `investigacoes.py`) foram conferidas contra o `banco.py` corrigido (#234): nenhum desvio, então nenhum código de runtime mudou; entraram só testes de regressão e esta matriz.

## Execuções (arquivos nesta pasta)

| Arquivo | Comando | Resultado |
| --- | --- | --- |
| `req1-pytest.txt` | `uv run pytest -q tests/test_pesquisa.py tests/test_terminal_descoberta.py` | 323 passed (junto com REQ-2) |
| `req2-pytest.txt` | `uv run pytest -q tests/test_catalisadores.py tests/test_revisao_issue_38.py tests/test_gestoras_fontes.py` | 323 passed (mesma execução de REQ-1) |
| `req3-pytest.txt` | `uv run pytest -q tests/test_terminal.py tests/test_web.py tests/test_teses.py` | 201 passed |
| `pytest-completo.txt` | `uv run pytest -q` | 1115 passed, 1 skipped |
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
| Período fiscal anual por datas reais (12 meses de calendário, não rótulo) e forma do artefato | `setorial.py:484` (`_par_anual`), `:496` (`_ultimo_anual_valido`), `:541` (`_anual`) | `test_pesquisa.py:1934`, `:1976`, `:2005` | ok |
| Investigação completa, dois emissores, sem modelo | `src/investir/terminal/investigacoes.py`, `agentes.py:206-222` (validade e fonte visíveis) | `test_terminal_descoberta.py:419`, `:504` | ok |
| Aceite explícito (#249): 12 meses civis com virada bissexta, 52/53 semanas, recusa de trimestre, semestre, parcial, estendido, `ITR`/`10-Q`, par misto, lacuna bissexta e escala; dois emissores BR/EUA; outro setor | `setorial.py:428`, `:468` (escala `MIL` × `UNIDADE` vira lacuna `unidade incompatível`) | `test_pesquisa.py:2086` | ok em `441a641` |

### REQ-2 · Calendário com prova e histórico

| Contrato | Código | Teste | Resultado |
| --- | --- | --- | --- |
| CVM IPE: coleta, data expressa, documento | `fontes.py:905` (`coletar_ipe`) | `test_catalisadores.py:171`, `:663` | ok |
| SEC EDGAR: submissions e documento datado | `fontes.py:1474` (`coletar_sec`) | `test_catalisadores.py:218`, `:754` | ok |
| Falsificadores e Oficina | `fontes.py:271` (`escopo_emissores`), `:394` (`vinculos_autorizados`) | `test_catalisadores.py:955`, `:1567`, `:1762` | ok |
| Confirmado exige dia e documento com SHA-256; competência não confirma | `banco.py:640` (`registrar_revisao`) | `test_catalisadores.py:1288`, `:1553` | ok |
| Inferido marcado; atraso `Vencido, sem confirmação`; ocorrido fora dos próximos | `banco.py:1367`, `:1530` (`proximos_eventos`) | `test_catalisadores.py:171`, `:857` | ok |
| Republicação, cancelamento, fora de ordem, duplicata, eventos distintos do mesmo emissor | `modelo.py:539`, `:647`; `banco.py:640` | `test_catalisadores.py:857`, `:1716` | ok |
| Prova do dia por evento (dia de outro evento, metadado IPE, data anterior e outro emissor não confirmam) | `banco.py:1445` (`_data_sustentada`), `modelo.py` | `test_catalisadores.py:1869`, `:1823` | ok |
| Reconvocação oficial com a mesma data prevalece; cancelamento antigo fica no histórico; repetição idempotente | `banco.py:759` (`registrar_revisao`) | `test_catalisadores.py:2052` | ok |
| Fuso America/Bahia | `modelo.py:328` (`hoje_painel`) | `test_catalisadores.py:1075`, `test_web.py:3531` | ok |
| Tabelas só-acréscimo, compatíveis com banco antigo | `banco.py` (triggers `gc_*`) | `test_catalisadores.py:97`, `:552` | ok |
| Comandos `coletar` e `reconciliar` | `comandos.py:33`, `:54`, `:110`; `fontes.py:2232` | `test_catalisadores.py:171`, `:528` | ok |
| Aceite explícito (#249): prova do dia só do próprio evento; reconvocação na mesma data pela publicação oficial; atraso, republicação, cancelamento, histórico só-acréscimo, dedupe e fuso; confirmado distinto de inferido; falsificador e Oficina sem tese artificial | calendário já corrigido (`banco.py`, `modelo.py`, `fontes.py`); sem mudança de runtime na #249 | `test_catalisadores.py:2426` | ok em `441a641` |

### REQ-3 · `/catalisadores`, menu e voz

| Contrato | Código | Teste | Resultado |
| --- | --- | --- | --- |
| 403 sem JWT, 200 com JWT; lista e detalhe | `web/catalisadores.py:517` (`tela`), `:769` (`detalhe`) | `test_web.py:3351` | ok |
| Links de empresa, tema, tese e Oficina só se comprovados; sem tese artificial | `web/catalisadores.py:229`, `:271`, `:350`, `:404` | `test_web.py:3351`; `test_catalisadores.py:404` | ok |
| Estado vazio útil | `web/catalisadores.py:506` (`_vazio`) | `test_catalisadores.py:404`; `test_web.py:3167` | ok |
| Menu condicional (memória íntegra vs adulterada/ausente) | `estudo.py:408`, `web/paginas.py:124` | `test_web.py:3167`, `:3248`, `:3292` | ok |
| `resumo_para_voz` ≤ 400 caracteres, lacunas, sem recomendação | `terminal/investigacoes.py:528`, `:627` | `test_terminal.py:864`, `:994` | ok |
| CLI e MCP com o mesmo payload | `investigacoes.py:627` | `test_terminal.py:864` | ok |
| Três superfícies, mesmo cenário: reconvocado `Confirmado`; confirmação com prova de outro evento fora de `Confirmado` e dos próximos; `Inferido` distinto | `web/catalisadores.py:517`, `:769`; `comandos.py:390` (`proximos`), `:410` (`ver`); `investigacoes.py:528`, `:627` | `test_web.py:3598`; `test_terminal.py:1051` | ok |
| Paridade CLI × voz × MCP (`eventos` iguais, ≤ 400 caracteres, termina em «Não é recomendação.») | `investigacoes.py:593` (`_montar_fala`) | `test_terminal.py:1051` | ok |
| Aceite explícito do painel e do menu compartilhado (#249) | `web/catalisadores.py`, `web/paginas.py:124`, `estudo.py:408` | `test_web.py:3773` | ok em `441a641` |
| Aceite explícito: CLI `catalisadores proximos` e `resumo_para_voz` herdam a seleção do calendário (#249) | `investigacoes.py:528`, `comandos.py` | `test_terminal.py:1155` | ok em `441a641` |
| Aceite #260: identidade explícita no briefing (`_sujeitos_investigacao`) prevalece sobre ticker duplicado; link `/empresas/{ticker}?emissor=...` desambiguado em `/catalisadores` e resolvido sem mistura em `/empresas/{ticker}` e `pesquisa.sqlite` (400 inválido, 404 inexistente, 403 sem JWT) | `investigacoes.py:534`, `web/catalisadores.py:230`, `web/terminal.py:1639`, `web/empresa_pesquisa.py:276` | `test_terminal.py:1270`, `test_web.py:4003` | ok em `68003f5` |

### REQ-4 · Piloto BR/EUA e fora do menu sem tese

| Contrato | Código | Teste | Resultado |
| --- | --- | --- | --- |
| BR/EUA, prazo de falsificador, confirmado distinto de inferido | `fontes.py:905`, `:1474`; `banco.py:1530` | `test_catalisadores.py:171`, `:218`, `:857` | ok |
| Fora do menu sem tese adotada; pré-requisito explicado | `estudo.py:408`; `web/catalisadores.py:506` | `test_web.py:3167`, `:3248` | ok |
| Pré-requisito do menu no mesmo fluxo do aceite do painel (#249): oculto sem tese vigente na memória íntegra; visível só com o pré-requisito | `estudo.py:408`; `web/paginas.py:124` | `test_web.py:3773` | ok em `441a641` |
| Aceite #260: data negada em 8-K nunca exibe `Confirmado` na lista `/catalisadores`, no filtro `?estado=confirmado`, no detalhe `/catalisadores/{id}` (inclusive `Histórico de estados`) nem no briefing de voz; reprodução ponta a ponta `reproduzir_req4.py` com controle negativo 8-K | `web/catalisadores.py:368`, `:396`, `:660`, `:984`; `investigacoes.py:567`, `:590` | `test_terminal.py:1371`, `test_web.py:4210`, `docs/evidencias/issue-247/reproduzir_req4.py` | ok em `68003f5` |

## Controles negativos cobertos

Setor amplo CVM e outro setor sem número; contrato com código; validade vencida sem número; versão posterior à data-base; denominador, unidade, período e número não finito; competência sem dia não confirma; cancelamento negado; versão antiga fora de ordem; recibo órfão e memória adulterada ocultam o menu; 403 sem JWT.

## Evidências das partes

`docs/evidencias/issue-202/` (#202), `issue-203/` (#203), `issue-206/` (#206), `issue-210/` (#210), `issue-215/` (#215), `issue-220/` (#220), `issue-232/` (#232), `issue-249/` (#249), `issue-260/` (#260).

## Aceite explícito da #249

Medido no código `441a641`, usuário sem privilégio, sem navegador. Saídas em `docs/evidencias/issue-249/`.

| Comando | Resultado |
| --- | --- |
| `uv run pytest -q tests/test_pesquisa.py tests/test_terminal_descoberta.py` | 243 passed, 1 warning, 50,61 s |
| `uv run pytest -q tests/test_catalisadores.py tests/test_revisao_issue_38.py tests/test_gestoras_fontes.py` | 94 passed, 1 warning, 44,37 s |
| `uv run pytest -q tests/test_terminal.py tests/test_web.py tests/test_teses.py` | 205 passed, 1 warning, 45,59 s |
| `uv run pytest -q` | 1133 passed, 1 skipped, 1 warning, 302,46 s |

A única mudança de runtime da #249 é a recusa de escala mista em `setorial.py:428` e `:468`. Os testes de calendário, painel, menu, CLI e voz passaram sem correção nesses módulos.

## Rodada r5 (`#260` · `r5r5_req3_req4`)

Medido no commit `68003f5`, usuário sem privilégio, sem navegador, sem rede real. Saídas completas em `docs/evidencias/issue-260/`.

| Comando | Resultado |
| --- | --- |
| `uv run pytest -q tests/test_terminal.py tests/test_web.py tests/test_teses.py` | 209 passed, 1 warning, 70,64 s |
| `uv run python docs/evidencias/issue-247/reproduzir_req4.py` | `REQ-4 OK` (exit 0) |
| `uv run pytest -q` | 1137 passed, 1 skipped, 1 warning, 415,48 s |
| `git diff --check`; `python3 scripts/checar_pr.py --base origin/main` e `--base origin/mission/201` | 0 ocorrências (exit 0) |

## Rodada r6/r7 (`#265` e `#268`) · matriz consolidada

Candidato de código da #268: `97bc46c` sobre `fd07044` (`#265`, `origin/mission/201`). Usuário sem privilégio, sem navegador, sem rede real. Saídas em `docs/evidencias/issue-268/` (e `issue-265/`).

| Requisito | Código | Teste | Resultado |
| --- | --- | --- | --- |
| REQ-1 piloto de software | `setorial.py:428`, `:468`, `:484` | `tests/test_pesquisa.py`, `tests/test_terminal_descoberta.py` (seções acima) | atendido |
| REQ-2 calendário com prova e histórico | `banco.py` (`registrar_revisao`, `proximos_eventos`), `fontes.py` | `tests/test_catalisadores.py` | atendido |
| REQ-3 `/catalisadores`, voz, sem mistura de emissores | `banco.py:_classificar_filtro_sujeitos`, `_lacuna_casa_filtro_sujeitos`; `web/catalisadores.py` | `test_req3_filtro_por_identidade_explicita_nao_mistura_emissores_mesmo_ticker`, `test_filtro_por_ticker_inequivoco_preserva_lacunas_de_rodada`, `test_filtro_por_ticker_ambiguo_nao_mistura_lacunas_de_rodada` | atendido |
| REQ-4 piloto BR/EUA fora do menu sem tese | `docs/evidencias/issue-247/reproduzir_req4.py` | saída `req4.txt`: `REQ-4 OK` (exit 0) | atendido |
| REQ-A1 reconciliação só da assembleia correspondente (#265) | `fontes.py`, `banco.py` | `test_reconciliacao_prova_identidade_da_assembleia` | atendido (`docs/evidencias/issue-265/`) |
| REQ-A2 data negada/recusada sanitizada (#265) | `banco.py` (`mensagem_sem_prova` em `proximos_eventos`) | `test_catalisadores_data_legada_recusada_no_access_cli_e_voz`; novo teste da #268 confere que a lacuna sanitizada sobrevive ao filtro por ticker sem vazar a data | atendido |

Correção da #268 (`banco.py`, `_resolver_tickers_inequivocos` e `_lacuna_casa_filtro_sujeitos`): ticker puro só passa a casar lacunas de rodada quando mapeia para exatamente um sujeito `empresa:cvm:`/`empresa:sec:` em `gc_catalisadores` ou `nos` (leitura, tolera `nos` ausente). Ticker duplicado entre emissores não é expandido; identidade explícita não muda.

| Comando | Resultado |
| --- | --- |
| `uv run pytest -q tests/test_catalisadores.py` | 100 passed, 1 warning |
| `uv run python docs/evidencias/issue-247/reproduzir_req4.py` | `REQ-4 OK` (exit 0) |
| `uv run pytest -q` | 1212 passed, 1 skipped, 1 warning, 565,25 s (`pytest-completo.txt`) |
| `git diff --check`; `python3 scripts/checar_pr.py --base origin/main` | ver `docs/evidencias/issue-268/checagens.txt` |

O aceite operacional em produção **aguarda operador** (ver o fim deste documento).

## Para o operador conferir (sem captura de tela)

- `/catalisadores`: data, selo Confirmado / Inferido / `Vencido, sem confirmação`, fonte (`CVM IPE`, `SEC EDGAR`), SHA-256, links só onde existe alvo.
- `/desk/{id}` de uma investigação de software: crescimento, margem, validade, limitações e lacunas.
- Menu: «Catalisadores» só aparece com tese registrada vigente.
- Evento reconvocado com a mesma data: `Confirmado`, e o detalhe mostra o cancelamento antigo em «Histórico de revisões»; a convocação cancelada aparece como `Invalidado`.
- Evento importado cuja evidência escreve o dia de outro evento: selo «Sem prova da data», fora dos próximos; nunca `Confirmado`.

## Limite conhecido da fala de voz

Com lacuna de fonte do calendário, o corte de 400 caracteres preserva só o primeiro próximo evento (ordem de sacrifício em `_montar_fala`). O segundo evento (por exemplo um `Inferido`) continua no payload `catalisadores.eventos`, na CLI e no MCP.

## Aguarda operador

Produção e adoção de tese real: sem tese real em acompanhamento o piloto permanece fora do menu (pré-requisito registrado). Nada foi implantado; somente leitura, sem alerta de compra, sem fornecedor pago.
