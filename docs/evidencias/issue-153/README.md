# Issue #153 (t3 da missão #147): Desk × SEC sob demanda × pacotes congelados × point-in-time

Tudo é determinístico, sem rede real e sem modelo de IA. Os testes usam fixtures sintéticas: `tests/fixtures_dossie.py`, que vem de t1, e o EDGAR simulado por `httpx.MockTransport`.

## Critério → teste (`tests/test_terminal_descoberta.py`)

| Critério | Teste |
|---|---|
| Investigação completa sem fatos SEC enfileira um pedido por CIK validado, sem escrever em `pesquisa.sqlite` (contagem de todas as tabelas e `total_changes` iguais) | `test_m5_sec_sob_demanda_ponta_a_ponta` (passo 1) |
| Repetir a investigação não duplica o pedido | idem (passo 2: `pendente`, 1 linha em `pedidos_sec`) |
| Sem `INVESTIR_SEC_UA`: trabalhador `bloqueada`, zero acesso HTTP; o terminal mostra a lacuna `INVESTIR_SEC_UA` e mantém os candidatos | idem (passo 3) |
| Com contato: `ingestao_sec.processar_fila` (HTTP simulado) ingere; a próxima investigação traz `fato_publicado`/`calculo` com `armazem='fato'`, `fato_id`, `publicado_em <= em`, auditoria com 0 reprovações e valuation EUA lido do pacote congelado; os fatos não são duplicados | idem (passos 4 e 5) |
| Banco/financeira EUA não é enfileirado (FCFF inútil): `nao_aplicavel` | idem (`FBNK`) |
| SEC 503: pedido continua na fila e a lacuna diz "SEC indisponível"; fila somente leitura ou ausente → `fila_indisponivel`; teto diário → `limite_atingido`; CIK inválido → `cik_invalido` | `test_m5_sec_indisponivel_e_fila_somente_leitura_preservam_candidatos` |
| Crescimento exigido `0.0` pela triagem BR → `Afirmacao(valor=0.0)` e nenhuma lacuna (inclusive na chamada antiga, sem `em`) | `test_valuation_crescimento_zero_pela_triagem_br` |
| Crescimento `0.0` por pacote congelado BR e EUA, com comparação à taxa-base | `test_valuation_crescimento_zero_pelo_pacote[BR/US]` |
| Investigação completa com triagem de crescimento `0.0` e uma triagem futura (rejeitada) | `test_investigacao_completa_com_crescimento_zero_nao_vira_lacuna` |
| Pacote ou triagem posterior a `em` rejeitados com lacuna explícita; pacote de outro emissor ignorado | `test_valuation_rejeita_base_futura_e_outro_emissor` |
| FCFF não aplicável (REIT) → lacuna explicando o setor, sem DCF genérico | `test_valuation_nao_aplicavel_explica_sem_dcf` |
| `Dados(hoje=em)` filtra fundamentos, técnico e triagem por data | `test_dados_filtra_fundamentos_tecnico_e_triagem_por_data` |
| Scout recusa base futura mesmo quando o `Dados` foi aberto em outra data; liquidez da última carga recusada em data passada; receita BR histórica vem do fato publicado até `em`; frames EUA recusados | `test_scout_historico_recusa_base_futura_e_sinaliza_universo` |
| Aviso de universo da última carga (não point-in-time integral) e bloco `cobertura` sem imputar zero | `test_scout_cobertura_sem_imputar_zero_e_universo_da_ultima_carga` |
| Fatos antes e depois da publicação; reapresentação só vale depois da data em que foi publicada | `test_fatos_antes_e_depois_da_publicacao_e_reapresentacao` |
| As descrições dos agentes não prometem point-in-time integral | `test_descricoes_de_agentes_nao_prometem_point_in_time_integral` |
| `investir-pesquisa dossie` fora dos pilotos (BR, EUA e REIT não aplicável) grava o pacote que o terminal lê | `test_cli_pesquisa_dossie_fora_dos_pilotos_br_eua_e_nao_aplicavel` |
| Zero chamadas de modelo | asserções `chamadas_modelo == 0` nos testes de investigação |

## Saídas

- [pytest-focado.txt](pytest-focado.txt): os cinco arquivos dos critérios de aceite e o teste de deploy.
- [pytest-completo.txt](pytest-completo.txt): a suíte completa.
