# M2 / #82 · t2 · issue #89 — CDA republicada

**Validação inteiramente artificial. Aceite em produção: PENDENTE do operador.**
Nenhum ZIP real nem requisição à SEC ou à CVM em testes/demonstração.

## Evidências

- [Testes focados](testes-focados.txt) — `uv run pytest -q tests/test_radar.py tests/test_triagem.py tests/test_pesquisa.py`: **135 passed**, 1 aviso, 30,84 s.
- [Suíte completa](testes-completos.txt) — `uv run pytest -q`: **471 passed**, 1 aviso, 144,21 s.
- [Antes/depois e repetição](demonstracao.txt), gerado por [demonstrar.py](demonstrar.py).
  Reproduzir com `uv run python docs/evidencias/issue-82/t2/demonstrar.py`.
- [Política e limitações](../../../radar-fontes.md#republicações-da-cda-89).

O transporte MockTransport aceita somente a URL de índice e os ZIPs
artificiais. As bases temporárias são descartadas; não há credenciais,
dados financeiros reais ou serviços pagos.
O aviso é a depreciação de httpx no Starlette TestClient já existente.

### Caso demonstrado

Sete competências artificiais de janeiro a julho/2026, gestora **G1**, ativos
**TEST3** e **BASE3**. O último mês tem o fundo de TEST3 no CONFID; na
republicação de 22/08 o mesmo mês revela a posição, sem mudar a lista de gestoras.

| Medida | Antes (15/08, v1) | Depois (22/08, v2) |
|---|---:|---:|
| Competência elegível | 202607 | 202607 |
| Primeira extração | 2026-08-15 10:00 UTC | 2026-08-15 10:00 UTC |
| Última revalidação por hash | 2026-08-15 10:00 UTC | 2026-08-22 10:00 UTC |
| SHA-256 (prefixo) | `83c853b2a9b2` | `595731d7e4cb` |
| Fundos em sigilo no Radar | 1 | 0 |
| Retrato de TEST3 no Radar | não divulgado | 200 ações, valor 1600 |
| Convicção TEST (valor; peso) | 1000; 50%, fallback de junho | 1600; 61,54%, julho |
| Meses consecutivos | 6, incertos | 7 |
| Variação de quantidade em 6m | indeterminada | +100% |
| Comprou na fraqueza (critério mecânico) | não comprovado | G1 |
| Sinais de venda/zeragem | nenhum | nenhum |
| Sinais CDA | nenhum | aumento histórico de TEST3 |
| Item de triagem TEST3 | ID 1, valor 1000 | ID 1, valor 1600 (sem novo item) |
| Reconstrução posterior | não; versão consultada | sim; explicitamente não point-in-time |

Hashes completos, datas, contagens e os rótulos exatos estão na saída JSON.
A terceira rodada, na mesma cadência, fez **zero GETs de ZIP nos dois
consumidores, zero novos sinais/itens e manteve todas as tabelas de extrato,
artefatos e itens idênticas**. A rodada em 22/08 verificou todas as
competências da janela por hash; só julho teve versão alterada.

### Cobertura dos critérios (a)–(h)

| Caso | Testes principais |
|---|---|
| a) Parcial → completa | `test_cda_parcial_completa_refaz_pares_sem_perder_triagem`, `test_cda_primeira_rodada_parcial_guarda_versao_sem_fingir_comparacao`, `test_cda_parcial_completa_atualiza_mes_da_conviccao` |
| b) Republicação após sigilo sem alterar gestoras | `test_cda_revelacao_neutra_e_republicacao_remove_sinal_obsoleto`, `test_cda_republicada_atualiza_conviccao_retrato_e_triagem`, `test_cda_pesquisa_migracao_legada_republicada_sem_mudar_gestoras` |
| c) Conteúdo diferente com tamanho igual | `test_cda_revalidacao_mes_antigo_mesmo_tamanho_e_janela` (ETag e Last-Modified), `test_cda_pesquisa_revalidacao_por_hash_mesmo_tamanho_e_frequencia` (inclusive ETag igual) |
| d) Repetição e deduplicação | Os testes de janela e parcial→completa conferem snapshots de tabelas/IDs; `test_cda_hash_igual_nao_cria_versao_so_por_etag_e_head_opcional` cobre validador novo com conteúdo idêntico. |
| e) Sigilo não é venda; revelação não é compra nova | `test_cda_revelacao_neutra_e_republicacao_remove_sinal_obsoleto`, `test_conviccao_sigilo_atual_nao_inventa_reducao_nem_zerou`, teste anterior de proteção por fundo |
| f) Convicção, retrato, triagem e consulta com valor novo | `test_cda_republicada_atualiza_conviccao_retrato_e_triagem` (inclui item de qualidade triado preservado) |
| g) Datas, hash, versão e rótulo | Testes de migração legada nos dois bancos, parcial→completa (HTML padrão, detalhe e MCP), consulta da triagem e `test_placar_cda_nao_da_credito_antes_da_coleta` |
| h) Janela/frequência | Os testes de mesmo tamanho verificam lista de GETs em dias 0/1/6/7, HEAD e mês antigo fora da janela sem indício HTTP; teste de hash igual verifica padrão de nove competências e HEAD 405. |
| Falha e atomicidade | `test_cda_revalidacao_atomica_preserva_tambem_cache`, `test_cda_pesquisa_revalidacao_invalida_preserva_extrato_e_artefatos`, teste anterior de rollback do Radar na comparação. |

Os testes novos usam `tests/fixtures_cda.py` (ZIPs de tamanho controlado,
dados de gestora/ativos artificiais e índice/HEAD/GET simulados).

Não houve mudança em SEC 13F, política de contato SEC, deploy, terminal,
autenticação, origem de POST ou política RV. Não houve deploy manual. O
operador ainda precisa conferir o último mês elegível e cobertura das
gestoras em produção, bem como os demais itens do critério 4 da #82.
