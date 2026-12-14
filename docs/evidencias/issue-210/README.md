# Evidências da issue 210: correção dos achados do gate de aceite (tentativa 1/3)

Missão 201 (M8), parte cor1. Todas as saídas abaixo vêm desta branch, gravadas em 2026-12-13.

| Arquivo | Conteúdo |
| --- | --- |
| `req1-pesquisa-descoberta.txt` | `tests/test_pesquisa.py` e `tests/test_terminal_descoberta.py` (REQ-1) |
| `req2-catalisadores.txt` | `tests/test_catalisadores.py` (REQ-2) |
| `req3-terminal-web-teses.txt` | `tests/test_terminal.py`, `tests/test_web.py` e `tests/test_teses.py` (REQ-3 e REQ-4) |
| `testes-novos.txt` | Os 7 testes criados ou reforçados nesta issue, um por achado |
| `pytest-completo.txt` | Suíte inteira (`uv run pytest -q`) |
| `checagens.txt` | `git diff --check` e `scripts/checar_pr.py --base origin/mission/201` |

## Achado, correção e teste

| Achado | Correção | Teste (falha no código anterior) |
| --- | --- | --- |
| KPI do Desk sem validade | `terminal/agentes.py`: o texto do KPI traz fórmula, unidade, período fiscal com comparação, fonte (CVM DFP ou SEC EDGAR), documentos, validade (vigente ou vencida na data da investigação) e limitações. Com validade vencida, vira lacuna com o mesmo contexto | `test_piloto_software_na_investigacao_completa_sem_modelo` |
| Competência virava confirmação (`fontes.py`) | Só data expressa no dia confirma. Mês, trimestre ou competência entra como inferido, com regra, ou como lacuna `ipe_sem_data_evento`. `banco.py` recusa `confirmado` sem precisão dia em `registrar`, `registrar_revisao` e `mudar_estado`, e `anexar_oficial` recusa antes de buscar o documento | `test_competencia_nao_confirma_e_confirmado_exige_dia` |
| Revisão antiga substituía a vigente (`banco.py`) | Uma entrada com publicação ou versão anterior à vigente, ou à mais recente já vista (mesmo ocorrida), é preservada no histórico como `revisao_anterior` e não reabre o evento. Inferência posterior não substitui confirmado | `test_negacao_nao_invalida_e_revisao_antiga_nao_reabre` |
| Negação contava como cancelamento (`modelo.py`) | `detectar_sinal_revisao` ignora termos negados ("não foi cancelada", "was not postponed") | `test_sinal_de_revisao_ignora_negacao` |
| Menu confiava no `evento_id` da Oficina (`estudo.py`) | O menu exige um evento `tese` na memória (`investir.sqlite`) com cadeia de hashes íntegra, mesma tese e mesma versão. Com a memória adulterada, o menu some e o motivo cita a cadeia de hashes | `test_menu_exige_evento_tese_na_memoria_integra` |
| Prazos substituídos ou retirados em Próximos e "O que investigar" (`web/catalisadores.py`) | Saem de Próximos, de "O que investigar" e das contagens. Ficam só no histórico, com selo de substituído ou retirado | `test_web_descartados_fora_de_proximos_e_ticker_compativel` |
| Ticker incompatível com o sujeito ou fora do cadastro (`web/catalisadores.py`) | Só há link se o ticker estiver no cadastro e for do mesmo emissor (CVM/SEC, com ou sem zeros à esquerda). Caso contrário, a linha diz o motivo e fica sem link | idem |
| Corte de 400 caracteres derrubava a lacuna de fonte (`terminal/investigacoes.py`) | A fala é montada por partes. Quando não cabe, caem primeiro o segundo evento e depois o texto narrativo. Lacunas, primeiro evento (estado, data, fonte) e "Não é recomendação." ficam sempre | `test_resumo_para_voz_corte_de_400_preserva_lacuna_de_fonte_e_aviso` |

## Cobertura do REQ-2 por cenário

| Cenário | Teste |
| --- | --- |
| Atraso (vencido sem confirmação) | `test_revisoes_remarcacao_cancelamento_fora_de_ordem_duplicatas_e_distintos`, `test_resumo_para_voz_*` |
| Republicação | `test_negacao_nao_invalida_e_revisao_antiga_nao_reabre`, `test_revisoes_remarcacao_*` |
| Cancelamento | `test_revisoes_remarcacao_*` |
| Repetição (duplicata) | `test_revisoes_remarcacao_*` |
| Chegada fora de ordem | `test_revisoes_remarcacao_*`, `test_negacao_nao_invalida_e_revisao_antiga_nao_reabre` |
| Fuso (America/Bahia) | `test_fuso_america_bahia_virada_de_data_civil_vs_instante` |
| Isolamento entre eventos do mesmo emissor | `test_negacao_nao_invalida_e_revisao_antiga_nao_reabre` (AGO e AGE da mesma companhia) |
| Revisões descartadas fora de próximos | `test_negacao_nao_invalida_e_revisao_antiga_nao_reabre`, `test_web_descartados_fora_de_proximos_e_ticker_compativel` |
| Confirmação exige data expressa e documento com SHA-256 | `test_competencia_nao_confirma_e_confirmado_exige_dia`, `test_ipe_documento_oficial_autorizado_sem_data_e_documento_ausente` |

## O que não foi verificado aqui

- Não há tese real registrada nesta instalação de testes. A evidência de adoção real (REQ-4) continua sendo pré-requisito pendente.
- O aceite depois da integração aguarda o operador no preview: https://investir.mnrs.com.br/catalisadores e `/desk/{id}`.
- Não foram feitas capturas de tela.
