# Evidências da issue 220: correção dos achados do gate de aceite (tentativa 3/3)

Missão 201 (M8), parte cor3. Todas as saídas abaixo vêm desta branch, gravadas em 2026-12-14.

| Arquivo | Conteúdo |
| --- | --- |
| `req2-catalisadores.txt` | `tests/test_catalisadores.py`, `tests/test_catalisadores_macro.py` e `tests/test_revisao_issue_38.py` (REQ-2) |
| `req3-terminal-web-teses.txt` | `tests/test_terminal.py`, `tests/test_web.py` e `tests/test_teses.py` (REQ-3) |
| `testes-novos.txt` | Os 5 testes novos: falham no código da tentativa 2/3 (`746010f`) e passam nesta branch |
| `pytest-completo.txt` | Suíte inteira (`uv run pytest -q`) |
| `checagens.txt` | `git diff --check` e `scripts/checar_pr.py --base origin/mission/201` |

## Achado, correção e teste

| Achado | Correção | Teste (falha no código anterior) |
| --- | --- | --- |
| Armazenamento aceitava data que o documento não sustenta (`banco.py`) | `registrar`, `registrar_revisao` e `mudar_estado` recusam `confirmado` quando o trecho conferido da evidência não escreve o dia (ou o intervalo) do evento. Também vale o dia civil em America/Bahia de um instante. Dia e mês sem ano (ex.: "8 e 9 de dezembro" do Copom) contam só para evento de um dia e só se o ano for o da publicação ou o seguinte | `test_armazenamento_recusa_confirmacao_sem_dia_no_trecho_e_remarcacao_mantem_prova_propria` |
| Remarcação gravava a prova nova no membro antigo (`banco.py`) | A anotação de substituído repete o estado do próprio membro com a evidência dele (`_anotar_substituicao`, `_preservar_anterior`). A data antiga não recebe documento que não a escreve | idem |
| Seletor de data pegava a data de publicação ou a data anterior citada no texto (`fontes.py`) | `_escolher_intervalo_texto` remove frases como "anteriormente/originalmente marcada para…" e "previously/originally…". Entre as datas mais precisas, prefere a posterior à publicação | `test_seletor_de_data_ignora_publicacao_e_data_anterior_da_remarcacao` |
| Revisão mais nova que volta a uma data descartada era ignorada (`banco.py`) | Quando a data exata já está substituída ou retirada e a revisão é mais nova que todos os membros, ela entra como novo membro (`#rev:` na referência) e substitui o vigente. Republicação defasada continua no histórico e não reabre | `test_revisao_mais_nova_volta_a_data_descartada_e_republicacao_defasada_nao_reabre` |
| Oficina ordenava por publicação e a retirada podia recriar prazo duplicado (`banco.py`, `fontes.py`) | Prazo da Oficina compara versão antes da publicação. A reativação só acontece se a versão não estiver desatualizada, não houver outro prazo aberto da mesma chave e o membro não tiver sido substituído | `test_oficina_volta_a_data_anterior_e_retirada_nao_recria_prazo_duplicado` |
| Confirmação legada sem prova do dia aparecia como Confirmado (`modelo.py`, `banco.py`, `web/catalisadores.py`) | `_enriquecer` marca `confirmacao_sem_prova` quando falta fonte oficial, trecho conferido, SHA-256 ou dia escrito. A exibição vira "Sem prova da data". `proximos_eventos` tira o item dos próximos e registra a lacuna `confirmacao_sem_prova`. A web (lista, próximos e detalhe) e a voz/MCP herdam a mesma seleção | `test_confirmacao_legada_sem_prova_do_dia_sai_dos_proximos_da_web_e_da_voz` |

Fixtures ajustadas: os trechos artificiais passaram a escrever a data que confirmam (`test_web_descartados_fora_de_proximos_e_ticker_compativel`, os dois testes de voz em `tests/test_terminal.py` e a AGO original em `tests/test_revisao_issue_38.py`). A regra continua igual.

## Cobertura do REQ-2 por cenário

| Cenário | Teste |
| --- | --- |
| Atraso (vencido sem confirmação) | `test_revisoes_remarcacao_cancelamento_fora_de_ordem_duplicatas_e_distintos`, `test_catalisadores_parse_reconciliar_dfp_nao_fecha_itr_e_remarcado` |
| Republicação | `test_revisao_mais_nova_volta_a_data_descartada_e_republicacao_defasada_nao_reabre`, `test_negacao_nao_invalida_e_revisao_antiga_nao_reabre` |
| Cancelamento documentado | `test_revisoes_remarcacao_*`, `test_confirmacao_oficial_vence_inferencia_e_anexo_exige_dia_e_cancelamento_afirmado` |
| Repetição (duplicata) | `test_revisoes_remarcacao_*` |
| Chegada fora de ordem | `test_revisao_mais_nova_volta_a_data_descartada_*`, `test_oficina_versao_desatualizada_nao_retira_nem_reativa_prazo`, `test_oficina_volta_a_data_anterior_*` |
| Virada de fuso (America/Bahia) | `test_fuso_america_bahia_virada_de_data_civil_vs_instante`, `test_trecho_expressa_dia_e_cancelamento_negado_com_virada_de_fuso` |
| Isolamento entre eventos do mesmo emissor | `test_negacao_nao_invalida_e_revisao_antiga_nao_reabre` (AGO e AGE da mesma companhia), `test_revisao_mais_nova_volta_a_data_descartada_*` |
| Revisões descartadas preservadas fora de próximos | `test_web_descartados_fora_de_proximos_e_ticker_compativel`, `test_oficina_volta_a_data_anterior_*` |
| Confirmado mostra data expressa e documento oficial com SHA-256 | `test_armazenamento_recusa_confirmacao_sem_dia_*`, `test_confirmacao_legada_sem_prova_do_dia_*`, `test_ipe_documento_oficial_autorizado_sem_data_e_documento_ausente` |
| Protocolo entregue fica `ocorrido`; janela estimada fica `inferido` com regra | `test_coletar_ipe_calendario_guidance_e_prazo_cvm80`, `test_catalisadores_parse_reconciliar_dfp_nao_fecha_itr_e_remarcado` |
