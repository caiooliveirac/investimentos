# Issue 72 — verificação com dados artificiais

Ambiente descartável, SQLite em diretórios temporários. Nenhum patrimônio, ordem, credencial ou
requisição a fonte real foi utilizado nos cenários novos.

## Fluxo versionado

`tests/test_deploy.py::test_investir_mercado_coleta_e_pontua_no_mesmo_servico` verifica
`Type=oneshot` e os dois comandos sequenciais (primeiro coleta, depois pontua). Falha total na
primeira etapa retorna saída diferente de zero, portanto o systemd não inicia a segunda. Parciais
retornam 0 para permitir que a etapa seguinte valide e pontue somente os ativos não afetados.
A unit mantém usuário, caminhos, proteções e timer. O verificador `systemd-analyze` não está
disponível no container; a verificação das units instaladas fica para o operador após a integração.

## Rodadas simuladas, sem rede

`tests/test_mercado.py::test_coleta_pontuacao_e_saude_em_rodadas_offline` usa ZIP artificial de
COTAHIST, fundamentos falsos e cálculo técnico real com histórico sintético. Roda as duas CLIs,
consulta o SQLite e a função de saúde.

| Dia de execução | Cenário | Coleta | Pontuação | Notas |
| --- | --- | --- | --- | --- |
| 04/12/2026 (sexta) | Insumos válidos | ok (0) | parcial (0) | 4 frescas do pregão 04/12; SEM3 sem cotações |
| 05/12/2026 (sábado) | Sem novo pregão | ok (0), COTAHIST vazio | parcial (0) | Mesmas 4 notas com data 04/12, nenhuma linha datada de sábado |
| 07/12/2026 (segunda) | Falha dos fundamentos das ações | parcial (0) | parcial (0) | 2 notas intactas de 04/12 (antigas), FII e ETF frescos de 07/12 |
| 08/12/2026 (terça) | Falha total das fontes exigidas | erro (1) | erro (1), se chamada manualmente | Nenhuma nova linha; 4 notas antigas, última coleta íntegra preservada |

Testes adicionais cobrem fonte vazia, retrato que omite ticker no mesmo dia, técnico em cache que
não foi recalculado na rodada, histórico insuficiente, cotações e fundamentos vencidos,
migração do histórico de coletas, filtro de liquidez e ausência total de banco. Uma tese já
contestada, com nota 0,85 e reflexão cumprida, candidata-se apenas enquanto fresca; expiração
por tempo ou nova tentativa incompleta bloqueia o satélite, preservando limites e gatilhos existentes.

## Tela com a fixture do adaptador

No segundo pregão artificial (04/12/2026), BOA3 não renovou cotações/técnico; SEM3 não tem base.
A tela de mercado mostra as outras notas atuais, BOA3 antiga com data 03/12/2026 em cor neutra e
as ausências com seus motivos. Renderização do HTML real da tela, CSS local, Chromium headless
sem GPU, em 1600 × 1050. Não é produção nem um teste de desempenho.

![Tabela de mercado com nota antiga e ativos sem nota](mercado-fixture.png)

## Testes

- `uv run pytest -q tests/test_deploy.py tests/test_mercado.py tests/test_adaptador.py tests/test_rv.py`: [log focado](pytest-focados.txt).
- `uv run pytest -q`: [log completo](pytest.txt).

O aceite operacional de cinco pregões consecutivos após a instalação, com fontes válidas em
produção, permanece pendente.
