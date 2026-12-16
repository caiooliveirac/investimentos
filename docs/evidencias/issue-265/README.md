# Issue #265 · Identidade e prova de data dos catalisadores

A ponta local de `origin/mission/201` era `3d9953e9ea81847619719dd6c13936289cb49e6e`, também o HEAD inicial da parte. `origin/main` e o ancestral comum apontavam para `cf13d2714f2544735e6167cff156836cb3a2871c`. O comando `git rev-list --left-right --count origin/main...origin/mission/201` retornou `0 15`. A base continha #248 e #261–#263.

## Reprodução na base

Usamos bancos temporários, datas fixas em abril de 2027 e HTTP simulado. Os testes foram executados como `agente` (UID 1000).

| Controle | Resultado observado na base |
| --- | --- |
| Ata da assembleia A de 20/04, entregue em 24/04, com assembleia B do mesmo emissor e subtipo em 24/04 | O comando `catalisadores reconciliar` encerrava A e B. O resultado ocorreu tanto com o registro do CVM IPE quanto com o protocolo SEC e o documento M7. |
| Ata do IPE sem identidade suficiente | A proximidade do protocolo encerrava as duas assembleias. |
| Confirmação direta de origem de adiamento e de dia/mês com ano divergente | A transição aceitava, entre outros, `adiada de 24 de abril de 2027`, `postponed from April 24, 2027` e `April 24 2028` para a data de 2027. |
| Coleta a partir do cache M7 | A data antiga do adiamento entrava como confirmação. Uma data válida do ano seguinte escrita sem vírgula em inglês ficava sem confirmação. |
| Legado com estado bruto `confirmado` no calendário autenticado e na voz | A lacuna falada repetia `24 abr 2027`. Na fixture mista, o filtro da agenda também suprimia a data válida afirmada na mesma cláusula que negava outra data. |

Na base, `uv run pytest -q --tb=line tests/test_web.py -k data_legada_recusada` registrou duas falhas. Os controles de identidade verificavam diretamente os IDs retornados pela CLI, identificando A e B no lugar de apenas A.

## Controles do candidato

| Requisito | Evidência automatizada |
| --- | --- |
| Identidade na reconciliação | `test_reconciliacao_prova_identidade_da_assembleia` coleta o índice IPE, o documento IPE em cache M7 e o 8-K em cache com submissions simulado. O comando de reconciliação encerra A por dia civil escrito no corpo ou no título da ata, ou por identificador provado no documento da agenda. B continua vencida sem confirmação, com o mesmo histórico. |
| Ambiguidade e repetição | O mesmo teste cobre ata com apenas a data de publicação, identificador conflitante, duas datas concorrentes e duas assembleias no mesmo dia. A reconciliação e a transição direta de estado usam o mesmo controle de identidade. A segunda coleta e reconciliação não acrescentam ocorrências ou transições de estado. Cada execução tem sua própria rodada de auditoria. |
| Prova da data | `test_confirmacao_direta_respeita_ano_e_vigencia_da_data` e `test_coleta_m7_respeita_ano_e_vigencia_da_data` cobrem PT e EN, data negada, data antiga de adiamento, ano divergente e data sem ano. Afirmativas na remarcação e datas explícitas do ano seguinte passam com o SHA-256 do artefato. O teste direto cobre também o ano declarado em calendário oficial. |
| Projeções e registro legado | `test_catalisadores_data_legada_recusada_no_access_cli_e_voz` verifica lista, filtro e detalhe com JWT artificial, HTTP 403 sem Access, ausência da data recusada em escalares, textos e lacunas, e dois cenários de voz. A CLI deixa o legado fora de `listar --estado confirmado` e `proximos`. `ver` mantém estado bruto, status derivado e trilha de auditoria. A comparação do `iterdump` confirma que as consultas não alteram o banco. |
| Comportamentos da missão | Os testes focados existentes cobrem fuso, calendário Copom, prazos regulatórios, falsificadores, cancelamento, reconvocação, links e adoção condicional do menu. |

## Verificações

O candidato de código é `4afe570fa07e119c991dde90deabea8f2663efcd`. As rodadas focadas abaixo usaram `TMPDIR` privado em `/dev/shm` para os bancos e fixtures temporários, por causa da espera de I/O do servidor compartilhado. A primeira tentativa da suíte completa foi interrompida com código 2 após falhas de ambiente. A montagem `noexec` impedia os executáveis simulados em `tests/test_deploy.py` e `tests/test_leitor_cartas.py`. A execução completa usa os temporários padrão.

```text
uv run pytest -q tests/test_catalisadores.py -k reconciliacao_prova_identidade_da_assembleia
30 passed, 68 deselected, 1 warning in 207.29s

uv run pytest -q tests/test_catalisadores.py tests/test_catalisadores_macro.py tests/test_terminal.py tests/test_web.py tests/test_teses.py
314 passed, 1 warning in 230.37s

uv run pytest -q
1210 passed, 1 skipped, 1 warning in 624.21s (0:10:24)

git diff --check
git diff --check origin/mission/201...HEAD
python3 scripts/checar_pr.py --base origin/mission/201
git diff --check: ok
Segredos/dados locais: 835 arquivos; 0 ocorrências.
```

As duas suítes e as checagens Git concluíram com código 0. O aviso das suítes é uma depreciação da integração de Starlette com `httpx` no cliente de teste.

## Limites

A prova de ocorrência exige correspondência literal reconhecível no documento oficial disponível e em contexto de emissor e subtipo. Protocolos desacompanhados dessa prova continuam registrando a entrega. A resolução documental do ano ausente usa um cabeçalho de calendário com ano inequívoco. A validação dos leiautes usa a ordem do HTML, os componentes e as regras CSS existentes. A conferência em 390×844 e 1280×800 fica pendente de inspeção visual. O sandbox não forneceu URL de preview. As rotas para conferência são `/catalisadores` e `/catalisadores/{id}`, com Access e fixture curta.

O teste usa apenas documentos sintéticos e cache temporário. A revisão independente do candidato integrado é a etapa seguinte da missão #201.
