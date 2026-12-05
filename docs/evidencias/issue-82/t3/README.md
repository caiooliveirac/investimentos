# M2 / t3 — bootstrap do terminal (#90)

**Evidência em ambiente descartável, dados artificiais. Aceite em produção
(critério 4 da #82): PENDENTE do operador.** Não há dados da carteira, contato
SEC real, provedor pago ou chamada externa nos cenários. O procedimento usa
os parsers, SQLite, CLI e rota do painel reais; HTTP de fontes é
`httpx.MockTransport`. O relógio/cadência de espera da fixture é acelerado;
a política compartilhada da SEC continua a mesma no código de produção.

## Reprodução

Da raiz do repositório:

```bash
uv run pytest -q tests/test_deploy.py tests/test_terminal.py tests/test_terminal_descoberta.py
uv run pytest -q
uv run python docs/evidencias/issue-82/t3/demonstrar.py
uv run python docs/evidencias/issue-90/capturar.py
```

A demonstração cria e descarta um `INVESTIR_HOME` temporário. A função
`create_app(require_auth=False)` é usada só no cliente ASGI de teste, sem
abrir servidor ou alterar autenticação. A captura usa os HTMLs reais, CSS
local e Chromium headless sem GPU, sem resolução DNS. Falsificadores são
verificados com os argumentos extraídos do ExecStart da nova unit (não
executa systemd neste container).

## Resultados observados — fixture, não contagem esperada em produção

| Cenário | BR: ativos / setor | EUA: ativos / setor / SIC / porte descritivo | Consultas SIC (HTTP simulado) | Cadeias |
|---|---|---|---:|---|
| Rodada 1 — OK | 3 / 3 (1 incerto) | 5 / 5 / 5 / 5 | 5 | 1 aresta criada |
| Rodada 2 — OK | 3 / 3 (1 incerto) | 5 / 5 / 5 / 5 | 0 | 1 preservada, 0 novas |
| Sem contato — parcial | 3 / 3 (1 incerto) | 5 / 5 / 5 / 5 (base anterior) | 0 | 1 preservada, 0 novas |

A segunda rodada recebe um novo índice SEC (nome de um emissor mudou,
mesmos CIKs), sem SIC na listagem. Não é apenas uma leitura repetida do banco.
As demais fontes ainda estão no cache. Total de acessos HTTP simulados:
10 → 1 → 0 (todos os endpoints são fixtures). A checagem agendada registra
uma condição cumprida com o preço artificial 22, zero requisições.
A terceira rodada remove a variável de contato, mesmo com o cache íntegro;
as etapas EUA e SIC ficam bloqueadas e não há nenhuma consulta SEC.

## Testes

| Comando | Resultado |
|---|---|
| `uv run pytest -q tests/test_deploy.py tests/test_terminal.py tests/test_terminal_descoberta.py` | **125 passed**, 1 aviso, 72,02 s |
| `uv run pytest -q` | **449 passed**, 1 aviso, 123,13 s |

O aviso é a depreciação de `httpx` no Starlette TestClient já usado pela suíte.

## Arquivos

- [Rodada 1](rodada-1.json), [rodada 2](rodada-2.json),
  [rodada sem contato](rodada-sem-contato.json)
- [Contagem depois da segunda rodada e da checagem](contagem.json)
- [Checagem de falsificadores](falsificadores.json)
- [Métricas simuladas](metricas.json), [saída da demonstração](demonstracao.txt)
- [HTML do Research Desk](desk.html), [HTML bloqueado](desk-bloqueado.html)
- [Capturas visuais (#90)](../../issue-90/README.md)
- [Testes focados](testes-focados.txt), [suíte completa](testes-completos.txt)

Os testes de sementes também exercitam os três arquivos existentes do
repositório, com os documentos públicos já gravados em seus manifestos,
sem rede. Verificam conservação das revisões humanas e do cache integral
mesmo quando há recortes antigos. O cenário acima usa uma semente artificial
mínima para que a evidência de contagens não seja confundida com dados vivos.

## Operação e limites

A política de carga, migração, critérios de sanidade, origem/tempo dos
artefatos, cadência e permissões estão em
[Investigações — Carga automática](../../../terminal-research/investigacoes.md#carga-automática-do-universo-e-das-cadeias-90).
Não houve deploy manual, teste em produção, push, PR ou merge.
