# Evidências — issue #202 (M8 · t1: piloto de indicadores de software)

- Missão #201, parte t1. Branch `agente/202-entregue-o-piloto-de-indicadores-de-soft` (integra em `mission/201`, `cf13d27`).
- Data: 13/12/2026. Sem rede na suíte, sem modelo, sem navegador e sem capturas de tela.

## O que foi conferido

Contrato `piloto-software-1` em `src/investir/pesquisa/setorial.py` e a etapa setorial da investigação completa.

- Setor único: software. Outro setor continua com a lacuna «Análise setorial: disponível na entrega 3».
- Operações enumeradas, chamadas por função: `crescimento_anual_receita` e `margem_bruta_exercicio`. Unidade percentual em fração (0,10 = 10%). Validade: 548 dias após a publicação mais recente usada.
- Dois emissores artificiais no fluxo completo, sem chamada de modelo: BR `cvm:90001` (SOFT3, setor de mercado Programas e Serviços) e EUA `sec:0000090001` (SFTW, SIC 7372). Números de teste: receita 1000 → 1100 (crescimento 0,10) e lucro bruto 660 sobre receita 1100 (margem 0,60).
- Referências públicas de demonstração, não baixadas: TOTVS S.A. (TOTS3, CD_CVM 19992), DFP 2025 `https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/DFP/DADOS/dfp_cia_aberta_2025.zip`; Microsoft (MSFT, CIK 0000789019, SIC 7372), companyfacts `https://data.sec.gov/api/xbrl/companyfacts/CIK0000789019.json`.
- Classificação só com SETOR_ATIV amplo (AMPL3) vira lacuna «classificação não sustentada», sem número.

## Comandos e resultado

| Comando | Resultado | Exit |
|---|---|---:|
| `uv run pytest -q tests/test_pesquisa.py tests/test_terminal_descoberta.py` | `220 passed, 1 warning in 67.49s` | 0 |
| `uv run pytest -q` | `1066 passed, 1 skipped, 1 warning in 275.32s` | 0 |
| `git diff --check` e `git diff --check mission/201...HEAD` | ok | 0 |
| `python3 scripts/checar_pr.py --base mission/201` | `git diff --check: ok`; 776 arquivos; 0 ocorrências | 0 |

O skip é `tests/test_gestoras_smoke.py` (`INVESTIR_SMOKE_REDE=1`). O warning é o aviso já existente do Starlette sobre `httpx` no `TestClient`.

Saídas: [aceite.txt](aceite.txt), [suite-completa.txt](suite-completa.txt), [checagem.txt](checagem.txt).

## Controles que os testes travam

- Cálculo no fluxo completo da investigação, com zero linhas em `chamadas_modelo`, auditoria sem reprovação e o mesmo `entradas_sha` em duas rodadas.
- Linhagem: evidência `armazem=fato`, documento, artefato de 64 hex e publicação até a data de corte.
- Validade vencida (publicação 2024-03-20, corte 2026-06-30) não publica número.
- Fato com `publicado_em` posterior ao corte fica de fora e o número anterior permanece. Artefato cuja versão oficial sai depois do corte também fica de fora, mesmo com o fato antedatado; se a versão anterior do mesmo período existe, ela é a que entra.
- Denominador inválido, unidade ou escala incompatível, período não comparável ou não anual, número não finito e demonstrativo sem consolidação viram lacuna, sem valor.
- Contrato com operação livre, chave `import`, texto `eval(...)`, setor `bancos` ou conta BR divergente do mapa da DRE é recusado. `avaliar(..., setor="saude")` devolve `setor alheio ao piloto`.

## Conferência visual para o dono

Esta parte não cria tela, CSS nem rota. O resultado entra na investigação que o Desk já mostra em `/desk/{id}`. Não há captura. O que olhar, quando existir uma investigação completa de software nesse ambiente:

- Afirmações de cálculo com crescimento e margem em fração, método, documento, data de publicação e limitações.
- Lacuna de classificação quando a fonte é só o setor amplo da CVM.
- Lacunas de receita recorrente, saúde de segmento e limitações de consolidação, calendário, aquisições e reconhecimento.
- Outro setor ainda com «Análise setorial: disponível na entrega 3».
