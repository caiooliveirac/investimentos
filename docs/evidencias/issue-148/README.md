# Issue 148: pacote congelado, DCF reverso BR/EUA e point-in-time na pesquisa

Parte t1 da missão 147 (M5, recorte determinístico). Nenhum modelo de IA ligado, nenhum fornecedor pago,
nenhuma rede real nos testes. As guardas `INVESTIR_YAHOO_AUTORIZADO` e `INVESTIR_FUNDAMENTUS_AUTORIZADO`
ficaram intactas.

## Provas

| O que | Onde |
|---|---|
| Suíte completa (`uv run pytest -q`) | [pytest-completo.txt](pytest-completo.txt) |
| Suíte focada (`tests/test_pesquisa.py tests/test_triagem.py tests/test_mercado.py`) | [pytest-focado.txt](pytest-focado.txt) |
| Demonstração offline: BR e EUA fora dos pilotos, diagnóstico de não aplicabilidade e reprodução após mutar o banco | [demo-offline.jsonl](demo-offline.jsonl) (gerado por [demo_offline.py](demo_offline.py)) |

Os dados são **sintéticos** ([tests/fixtures_dossie.py](../../../tests/fixtures_dossie.py)): emissores fictícios
`cvm:99001` (FICT3), `sec:0000999001` (FICU), banco BR, FII BR, banco e REIT EUA. Tabelas Damodaran, Tesouro,
FRED e cadastro CVM falsos ficam registrados como artefatos com data de coleta atual, então o cache é usado
e `httpx.Client` é bloqueado nos testes (qualquer acesso à rede falha o teste).

## Cobertura dos critérios

- **Fatos point-in-time**: `test_fatos_publicacao_reapresentacao_e_periodo_futuro` (antes/depois da publicação,
  reapresentação vence, período com `fim > data-base` recusado mesmo com `publicado_em` errado).
- **Cobertura sem imputar zero**: `test_cobertura_mede_sem_imputar_zero`, `test_fcf_yield_sem_capex_fica_lacuna_e_nao_zero`.
- **Taxa-base no tempo**: `test_series_br_filtra_por_data_base` (DFP de 2025 publicada em 2026 não entra em junho de 2025;
  a memória separa as datas), `test_series_us_recusa_frames_em_consulta_historica` (`sec.frame` nem é chamado).
- **Damodaran**: `test_damodaran_sem_prova_historica` (`DATA_DAMODARAN = "2026-01"`, sem prova em data passada).
- **Preço registrado (EUA)**: `test_preco_registrado_guarda_yahoo_e_moeda`, `test_dossie_eua_sem_preco_registrado_nao_liga_yahoo`.
- **Pacote BR fora dos pilotos + reprodução**: `test_dossie_br_fora_dos_pilotos_congelado_e_reproduzivel`.
  Muda o banco depois de congelar e mostra que `dossie.reproduzir` devolve o mesmo pacote e o mesmo hash
  com `sqlite3.connect` bloqueado. Se alguém editar as entradas congeladas, o hash muda ou a reprodução recusa.
- **Pacote EUA fora dos pilotos**: `test_dossie_eua_fora_dos_pilotos_com_preco_registrado`.
- **Fonte, premissa, unidade e data em todas as entradas**: `_checar_proveniencia`, usado nos dois testes acima.
- **Não aplicabilidade**: `test_nao_aplicavel_recebe_diagnostico_sem_dcf` (banco BR, FII BR, banco EUA, REIT EUA) e
  `test_verificar_aplicabilidade_regras` (seguradora, ETF, SIC 6311/6726/6211, ressalvas de commodity e de concessão regulada).
- **Crescimento exigido 0.0**: `test_reverso_crescimento_zero_e_resposta_nao_lacuna` (reverso, implícito e
  `triagem.expectativa`) e `test_rodar_preserva_crescimento_zero_salva_pacote_e_separa_nao_aplicavel` (triagem completa).
- **`ler_pacote_ate`**: `test_ler_pacote_ate_somente_leitura_e_sem_futuro` (não cria `$INVESTIR_HOME` ausente;
  recusa data-base futura, hash adulterado e conteúdo com data diferente do nome).
- **Insumos mínimos e histórico curto**: `test_historico_curto_e_insumos_minimos`, `test_moeda_dos_fatos_diferente_e_recusada`.

## Limitações declaradas

- `point_in_time_integral` é sempre `False`. Damodaran não guarda edições históricas, a CVM aberta só guarda a
  última versão de cada documento e a taxa-base CVM tem viés de sobrevivência. Tudo isso aparece em
  `point_in_time.limitacoes`.
- A taxa-base dos EUA fica vazia em consulta histórica, porque os frames não trazem `filed`. Nesse caso o
  crescimento usa só o CAGR da empresa, e isso fica registrado como lacuna.
- O diagnóstico de não aplicabilidade não calcula valuation alternativo (P/VP, NAV): fica como pendência.
