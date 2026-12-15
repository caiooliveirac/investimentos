# Evidência da #258 · quociente fora da faixa de float no piloto setorial

Parte `r5r5_req1_over` da missão #201. Sem navegador, sem modelo pago, sem rede real. Fixtures artificiais.

O código medido é `7f94716` (correção do quociente em `73461c8`, mais a base da missão `b576f28`). As suítes rodaram nesse SHA, antes do commit desta evidência.

## O que a parte entregou

- `src/investir/pesquisa/setorial.py` — `crescimento_anual_receita` e `margem_bruta_exercicio` recusam quociente `inf`/`nan` e `OverflowError` com `NumeroNaoFinito`. `_exigir_finitos` e `_problema_medida` tratam inteiro fora da faixa de float. `_crescimento` e `_margem` viram lacuna `número não finito` só no indicador afetado, com os fatos e a validade da publicação.
- `src/investir/terminal/agentes.py` — o agente `setorial` não passa valor não finito para `Afirmacao`. Outro tipo de valor segue o contrato e continua levantando erro.
- `tests/test_pesquisa.py:2253` — `test_quociente_fora_da_faixa_de_float_levanta_numero_nao_finito` (1e308/1e-10, sinais negativos, `10**400`, `10**307`).
- `tests/test_pesquisa.py:2258` — `test_problema_medida_int_fora_da_faixa_de_float_nao_estoura`.
- `tests/test_pesquisa.py:2268` — `test_piloto_quociente_fora_da_faixa_vira_lacuna_do_indicador`.
- `tests/test_terminal_descoberta.py:505` — `test_investigacao_quociente_fora_da_faixa_vira_lacuna_sem_derrubar_o_desk`.
- `tests/test_terminal_descoberta.py:569` — `test_agente_setorial_nao_entrega_valor_nao_finito_nem_mascara_contrato`.

## Execuções (código `7f94716`)

| Arquivo | Comando | Resultado |
| --- | --- | --- |
| `req1-pytest.txt` | `uv run pytest -q tests/test_pesquisa.py tests/test_terminal_descoberta.py` | 257 passed, 1 warning, 77,41 s, saída 0 |
| `pytest-completo.txt` | `uv run pytest -q` | 1150 passed, 1 skipped, 1 warning, 306,08 s, saída 0 |
| `checagens.txt` | `git diff --check`; `python3 scripts/checar_pr.py --base origin/mission/201` | saída 0 |
| `casos.txt` | chamadas diretas das duas operações | `NumeroNaoFinito` nos quocientes que estouram; 1100/1000 continua 0,10 |

O aviso único é `StarletteDeprecationWarning` (`httpx` com `starlette.testclient`), já presente na suíte.

## Contrato travado

Entrada finita cujo quociente não cabe em float (`1e308 / 1e-10`, variantes negativas, inteiro acima da faixa) não publica `inf`. O indicador afetado fica em lacuna `número não finito`, com os fatos de entrada e a validade da publicação. O outro indicador segue `calculado`. A investigação completa do Research Desk para software termina `concluida`, sem `ValidationError`, e mantém o emissor saudável e a lacuna de classificação do emissor amplo.

Quociente que ainda cabe em float (`1e308 / 2` = `5e307`) continua `calculado`. O texto do KPI (`valor * 100`) é que estoura e imprime `inf`. Não é o defeito desta issue; o valor gravado em `Afirmacao` permanece finito.
