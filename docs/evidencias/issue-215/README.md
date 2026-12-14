# Evidências da issue 215: correção dos achados do gate de aceite (tentativa 2/3)

Missão 201 (M8), parte cor2. Todas as saídas abaixo vêm desta branch e foram gravadas em 2026-12-14. Os testes usam fixtures artificiais e HTTP simulado, sem rede real.

| Arquivo | Conteúdo |
| --- | --- |
| `req2-catalisadores.txt` | `tests/test_catalisadores.py` (REQ-2) |
| `req3-terminal-web-teses.txt` | `uv run pytest -q tests/test_terminal.py tests/test_web.py tests/test_teses.py` (critério do REQ-3) |
| `testes-novos.txt` | Os testes criados ou ajustados nesta issue |
| `pytest-completo.txt` | Suíte inteira (`uv run pytest -q`) |
| `checagens.txt` | `git diff --check` e `scripts/checar_pr.py --base origin/mission/201` |

## Achado, correção e teste

| Achado | Correção | Teste (falha no código anterior) |
| --- | --- | --- |
| REQ-3: a rota autenticada `/catalisadores` (e o detalhe) usava `date.today()` do servidor (UTC). Às 23h30 em America/Bahia o servidor já está no dia seguinte e o prazo que vence hoje aparecia como "Vencido, sem confirmação" um dia antes | `web/catalisadores.py` usa `hoje_painel()`, o mesmo dia do calendário compartilhado (`banco.calendario`, `proximos_eventos`, `detalhe`). O `?hoje=` explícito continua valendo. A ponte do radar (`web/radar.py`) também passou a usar `hoje_painel()` | `tests/test_web.py::test_rota_catalisadores_usa_dia_do_painel_na_virada_utc` |
| REQ-2: a coleta podia rejeitar a confirmação oficial de uma janela. A inferência (prazo CVM 80, checagem) não tem publicação, então era ordenada pelo horário de registro, e uma confirmação publicada antes desse registro virava "versão anterior" | `banco.registrar_revisao`: para confirmação oficial com evidência, a ordem de chegada só considera membros oficiais. A data oficial substitui a janela inferida (`substitui`, vínculos copiados). A janela continua `inferido`, com a regra dela, e sai de próximos. Documento oficial mais recente (ocorrido, cancelado, remarcado) continua prevalecendo | `test_confirmacao_oficial_vence_inferencia_e_anexo_exige_dia_e_cancelamento_afirmado` |
| REQ-2: a anexação podia confirmar sem dia expresso (só a precisão declarada era checada) | `fontes.anexar_oficial` exige que o trecho conferido escreva o dia declarado (`modelo.trecho_expressa_dia`). Quando o trecho traz hora com fuso, também aceita o dia correspondente em America/Bahia. Trecho que afirma cancelamento não confirma data | mesmo teste e `test_trecho_expressa_dia_e_cancelamento_negado_com_virada_de_fuso` |
| REQ-2: cancelamento negado podia retirar a data vigente | `anexar_oficial` só cancela se o trecho afirma o cancelamento (`detectar_sinal_revisao`). `registrar_revisao` recusa cancelamento cuja evidência só cita o termo negado (`modelo.cancelamento_negado`). Cancelamento documentado também alcança a inferência sem publicação da mesma chave | mesmo teste (anexo e banco) |
| REQ-2: versão desatualizada da Oficina podia retirar ou reativar a data vigente | `fontes.da_oficina` compara a versão lida com a maior já projetada (`banco.versao_oficina_projetada`). Cópia defasada não retira, não reativa e não cria prazo; só entra no histórico como revisão anterior de chave conhecida (contador `desatualizados`) | `test_oficina_versao_desatualizada_nao_retira_nem_reativa_prazo` |

## Cobertura pedida pelo critério do REQ-2

| Caso | Onde |
| --- | --- |
| Atraso (vencido sem confirmação) | `test_revisoes_remarcacao_cancelamento_fora_de_ordem_duplicatas_e_distintos`, `test_rota_catalisadores_usa_dia_do_painel_na_virada_utc` |
| Republicação e cancelamento documentado | `test_negacao_nao_invalida_e_revisao_antiga_nao_reabre`, `test_confirmacao_oficial_vence_inferencia_e_anexo_exige_dia_e_cancelamento_afirmado` |
| Repetição | mesmo teste novo (anexo repetido devolve o mesmo id), `test_oficina_versao_desatualizada_nao_retira_nem_reativa_prazo` |
| Fora de ordem | mesmo teste novo (versão oficial de 01/09 chega depois da de 20/10), versão defasada da Oficina |
| Virada de fuso | `test_fuso_america_bahia_virada_de_data_civil_vs_instante`, `test_trecho_expressa_dia_e_cancelamento_negado_com_virada_de_fuso`, teste da rota |
| Isolamento entre eventos do mesmo emissor | mesmo teste novo (a AGE da WEG segue confirmada e em próximos após o cancelamento da divulgação) |
| Revisões descartadas fora de próximos | mesmo teste novo (janela inferida e versão anterior ficam no histórico, fora de próximos), `test_web_descartados_fora_de_proximos_e_ticker_compativel` |
| Protocolo entregue segue `ocorrido` | `test_negacao_nao_invalida_e_revisao_antiga_nao_reabre` |
| Coleta e reconciliação pelo comando existente | `test_cli_piloto_completo_http_simulado_rodada_indisponivel_e_estados` |

## Ajuste em teste existente

`test_da_tese_falsificadores_ri_setorial_e_reconciliacao` anexava um trecho inexistente e sem data, esperando a recusa "trecho não conferido". Com a nova regra, esse trecho é recusado antes, por não escrever o dia. O trecho ganhou a data (`- 24/02/2027`), e o teste continua provando a recusa por conferência literal.
