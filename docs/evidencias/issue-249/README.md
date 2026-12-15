# Evidência da #249 · testes explícitos de aceite (REQ-1, REQ-2, REQ-3)

Parte `r4m8_aceite_te` da missão #201. Sem navegador, sem modelo pago, sem rede real. Fixtures artificiais.

O código medido é `441a641` (`Adicionar testes de aceite de REQ-1, REQ-2 e REQ-3`). Este diretório só registra a saída. A suíte completa abaixo rodou nesse SHA, antes do commit de evidência.

## O que a parte entregou

- `tests/test_pesquisa.py:2086` — `test_aceite_req1_validacao_periodo_anual_piloto_setorial`
- `tests/test_catalisadores.py:2426` — `test_aceite_req2_comprovacao_dia_e_reconvocacao_temporal`
- `tests/test_web.py:3773` — `test_aceite_req3_painel_catalisadores_e_menu_compartilhado`
- `tests/test_terminal.py:1155` — `test_aceite_req3_cli_e_resumo_para_voz_herdam_calendario`
- A investigação completa sem modelo continua em `tests/test_terminal_descoberta.py:419` e `:504` (não foi duplicada).

## Correção de runtime revelada pelo aceite

`src/investir/pesquisa/setorial.py:428` e `:468`. `MIL` e `UNIDADE` são escalas válidas da DFP, mas o piloto misturava as duas no mesmo cálculo de crescimento e de margem bruta. A recusa agora é a lacuna `unidade incompatível`, sem reescalar o número. Nenhum outro arquivo de runtime mudou: calendário, painel, menu, CLI e voz já cumpriam o contrato que os testes novos travam.

## Execuções (código `441a641`)

| Arquivo | Comando | Resultado |
| --- | --- | --- |
| `req1-pytest.txt` | `uv run pytest -q tests/test_pesquisa.py tests/test_terminal_descoberta.py` | 243 passed, 1 warning, 50,61 s, saída 0 |
| `req2-pytest.txt` | `uv run pytest -q tests/test_catalisadores.py tests/test_revisao_issue_38.py tests/test_gestoras_fontes.py` | 94 passed, 1 warning, 44,37 s, saída 0 |
| `req3-pytest.txt` | `uv run pytest -q tests/test_terminal.py tests/test_web.py tests/test_teses.py` | 205 passed, 1 warning, 45,59 s, saída 0 |
| `pytest-completo.txt` | `uv run pytest -q` | 1133 passed, 1 skipped, 1 warning, 302,46 s, saída 0 |
| `checagens.txt` | `git diff --check`; `python3 scripts/checar_pr.py --base origin/mission/201`; `--base origin/main` | saída 0 |

O aviso único é `StarletteDeprecationWarning` (`httpx` com `starlette.testclient`), já presente na suíte. Não foi alterado.

## Contrato travado

REQ-1. Exercício anual de 12 meses civis, inclusive a virada bissexta, e de 52/53 semanas (364/371 dias) calcula crescimento e margem. Trimestre, semestre, período parcial ou estendido, forma `ITR`/`10-Q`, par misto (meses civis × semanas), lacuna do dia bissexto e escala diferente recusam com lacuna explícita. Dois emissores artificiais BR/EUA trazem fórmula, unidade, período fiscal, fonte, documento, validade e limitações. Outro setor não aplica o piloto.

REQ-2. Evento confirmado exige documento oficial com SHA-256 e um dia que pertence àquele evento. Data de outro evento do mesmo emissor, ou de outro emissor, não confirma. Atraso (`Vencido, sem confirmação`), republicação, cancelamento e reconvocação na mesma data seguem a data/hora de publicação oficial, qualquer que seja a ordem de chegada. Histórico só-acréscimo, dedupe e fuso `America/Bahia`. `confirmado` e `inferido` ficam distintos. Prazo de falsificador e da Oficina entra sem tese artificial.

REQ-3 e pré-requisito do menu (REQ-4). No app ASGI, `/catalisadores` responde 403 sem JWT e 200 com JWT artificial. Lista e detalhe mostram o evento reconvocado confirmado (data, `CVM IPE`/`SEC EDGAR`, SHA-256, histórico), `Inferido` e `Vencido, sem confirmação`. Links de empresa, tema e Oficina só quando o alvo existe. Ticker duplicado não troca o emissor. Estado vazio explica o pré-requisito. O menu compartilhado (`web/paginas.py` e `estudo.py`) oculta Catalisadores sem tese vigente na memória íntegra e mostra a entrada quando o pré-requisito está atendido. A CLI `investir-gestoras catalisadores proximos` e `resumo_para_voz` herdam a mesma seleção: reconvocado confirmado, inferido distinto, cancelado e sem prova fora dos próximos, lacuna preservada, fala até 400 caracteres encerrando em «Não é recomendação.» sem sugerir ordem.
