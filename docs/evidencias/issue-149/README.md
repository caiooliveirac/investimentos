# Issue #149: fila e trabalhador isolado de ingestão SEC sob demanda (M5, critério 1)

Parte t2 da missão #147. Tudo é offline: HTTP simulado (`httpx.MockTransport`), homes temporários
e contato SEC de fixture (`operador@invalid.test`). Nenhuma rede real, IA ou fonte paga.

## Comandos e resultados

| Comando | Resultado |
|---|---|
| `uv run pytest -q tests/test_ingestao_sec.py` | 53 passed |
| `uv run pytest -q tests/test_ingestao_sec.py tests/test_deploy.py` | 93 passed (5min24s) |
| `uv run pytest -q` (suíte completa, sem privilégio) | ver [suite-completa.txt](suite-completa.txt) |
| `git diff --check` | limpo |
| `python3 scripts/checar_pr.py --base mission/147` | diff ok; 0 ocorrências de segredos/dados locais |

Obs.: `checar_pr.py --base main` responde "não foi possível concluir" porque neste container
não há branch local `main` (só `origin/main`); com `--base mission/147` a checagem conclui.

## O que os testes provam

- **CIK estrito**: 7 válidos e 22 inválidos (`0`, sinais, espaços, `\n`, 11 dígitos, `bool`, `float`,
  dígitos de largura total, bytes…), sempre com a mesma mensagem fixa `CIK SEC inválido`.
- **Fila `pedidos_sec`**: deduplicação (pendente continua duplicado depois da janela de 24 h; resolvido só
  libera depois da janela), `ja_disponivel` com fatos ou conclusão recente, teto por investigação, teto diário
  no dia civil de `America/Bahia` (02:30 UTC ainda conta para o dia anterior) e `INVESTIR_SEC_FILA_DIA`.
  CHECK de CIK/origem e triggers só-acréscimo (`UPDATE`/`DELETE` → `só acréscimo`).
- **Trabalhador**: com UA → 4 requisições (companyfacts + submissions × 2 CIKs), todas com o UA
  configurado e 4 esperas do ritmo M2 (`sec_contato.INTERVALO`); fila com bytes idênticos depois; a repetição
  não faz requisições, não grava fatos novos e não registra novas execuções. Fatos malformados (sem `filed`,
  data inválida, sem `accn`, valor textual/NaN/booleano) são ignorados.
- **Sem contato válido** (ausente, inválido, exemplo): 0 requisições HTTP, 0 esperas, `bloqueada_config`
  com a mensagem fixa de `sec_contato.MOTIVOS`, rodada interrompida, pedidos seguem pendentes, código de saída 1;
  nem saída nem dump do `pesquisa.sqlite` contêm o UA.
- **HTTP**: 404 → `indisponivel` (CIK inexistente, pedido resolvido) e segue para o próximo; 429/403/503 e falha
  de transporte → `indisponivel`, interrompe, pedido continua pendente. JSON fora do formato → `erro`.
- **`estado_cik`**: `nao_solicitado` (inclusive `cp=None`, `cf=None`, bases legadas), `pendente`,
  `bloqueada_config`, `indisponivel`, `erro`, `disponivel`.
- **Deploy**: a nova unit copia o endurecimento de `investir-terminal-carga.service`, usa
  `EnvironmentFile=-/etc/investir/radar.env`, `ReadOnlyPaths=/var/lib/investir` e
  `ReadWritePaths=/var/lib/investir/pesquisa`; timer `*:0/15`; ambas em `UNITS`. As escritas de
  `investir-terminal`, `investir-pesquisa` e `investir-web` são conferidas sem mudança.
- **Permissões no disco**: `investir-pesquisa ingerir-sec` roda em subprocesso (como `nobody` se o pytest
  for root) com `home`, `terminal-fila/`, `terminal/` e `radar/` em `0o555` e arquivos em `0o444`; a ingestão
  conclui, e todo o home fora de `pesquisa/` fica byte a byte igual. [Controle negativo](controle-negativo.txt):
  um trabalhador que tenta inserir na fila faz o teste falhar.
