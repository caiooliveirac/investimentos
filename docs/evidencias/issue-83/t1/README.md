# M3 · t1 (issue #85) — memória e registro recuperável

Evidências locais em bases temporárias e fixtures artificiais, com dois processos Python
independentes (`multiprocessing`, modo `spawn`). Nenhum acesso a banco real, corretora,
modelo pago ou serviço de produção.

## Antes / depois

| Situação | Antes | Depois |
|---|---|---|
| Duas escritas na memória | Ambas podiam ler a mesma ponta da cadeia antes do INSERT. | `BEGIN IMMEDIATE` reserva a escrita antes da leitura do hash anterior; commit ou rollback da operação. Timeout SQLite explícito de 30 s. |
| Interrupção entre memória e oficina | O pedido pendente gerava outra tese e repetia as contestações. | A oficina serializa os registradores; a memória confirma cada acréscimo e a retomada procura o primeiro evento do par `origem.oficina_tese_id` + `versao_hash`. Para cada lado com objeção aceita, reutiliza o primeiro evento do trio `ref` + `hash_pacote` + `papel`. Só completa o que falta e anota o aceite quando necessário. |
| Debate refeito antes da retomada | A duplicata podia carregar objeções de outro debate. | Eventos novos identificam também o resultado exato do debate (`oficina_debate_id`). A retomada não recalcula a verificação nem usa o debate mais recente. |
| Hash explícito inexistente | Caía na última versão. | Recusa a versão pedida, sem escrita na memória; anota a recusa se não ocultar outro pedido válido. Sem hash continua escolhendo a última versão. |
| Conexões | A CLI dependia de fechamento implícito. | `Store.close()` e context manager; CLI fecha memória e oficina, serviço fecha as fontes de dados que ele próprio abriu. |

Não houve alteração do hash histórico, SQL da tabela `events`, índices, gatilhos ou journal da memória;
nenhum evento previamente gravado é atualizado ou apagado. O registro continua sujeito às cinco etapas
para uma nova versão; recuperar um evento já gravado conclui o registro congelado, não autoriza nova tese.

## Provas

- [Testes focados](testes-focados.txt): **44 passaram** em 10,32 s. Incluem 30 acréscimos por processo, exatamente 60 eventos
  (pares autor/contador sem perda), 60 predecessores distintos, cadeia íntegra e UPDATE/DELETE abortados;
  legado criado pelo SQL antigo com todas as colunas dos eventos antigos (inclusive JSON e hashes) preservadas; falha artificial de
  INSERT seguida de rollback e nova escrita; fechamento em sucesso e erro.
- [Controle negativo da concorrência](controle-negativo-concorrencia.txt): substituição temporária apenas
  do corpo de `append` pelo original de `5963ae2`, mantendo o context manager e o teste novos.
  Os processos fizeram os 60 acréscimos, mas só 30 `prev_hash` distintos: o teste falhou (saída 1).
  O código corrigido foi restaurado antes do commit e dos testes verdes.
- Os testes da oficina simulam interrupção depois da tese, depois da primeira contestação e depois de
  ambas, antes do aceite. Cada cenário é retomado tanto via `registrar` quanto via `registrar_pendentes`,
  reabrindo as duas bases. Verificam exatamente uma tese, duas contestações com os argumentos esperados,
  os mesmos IDs já persistidos, cadeia íntegra, pedido encerrado e repetição sem novos eventos. Há também
  registro simultâneo da mesma versão por dois processos, recuperação de formato legado e recusa de hash
  inexistente (inclusive pedido inconsistente artificial).
- [Suíte completa](suite-completa.txt): **404 passaram** em 83,43 s na execução final do checkout,
  como usuário não privilegiado. Ambos os comandos emitiram somente um aviso de depreciação
  do `Starlette TestClient` com `httpx`; não houve falhas nem skips.
- [Checagem do diff](diff-check.txt): sem problemas de espaços em branco, inclusive contra a base.
  Os logs tiveram apenas espaços em fim de linha removidos para manter o diff limpo.

## Limites

- Não há transação distribuída entre os dois bancos: a interrupção pode deixar um prefixo durável na
  memória, mas o pedido na oficina permanece recuperável. A serialização do registro pressupõe uma
  oficina canônica para a memória (os IDs de tese são locais à oficina).
- Em legado que só guardou o hash do pacote, a recuperação usa os resultados históricos e as objeções
  já registradas. Se debates diferentes daquele pacote forem indistinguíveis pela precisão de segundos
  e pelas objeções persistidas, acusa ambiguidade e preserva o pedido; não inventa contestações.
  Não remove bifurcações ou duplicatas históricas já existentes.
- Timeout é finito; contenção prolongada pode exigir nova tentativa. Não muda o regime de journal nem
  redesenha a fila da oficina (último pedido por tese).
- Painel, deploy, escolha do journal e operação em produção pertencem às outras partes da M3.
