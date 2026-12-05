# M3/t2 · Issue #92 — estado real da memória, leitura concorrente e prontidão

## Escopo e contrato

Branch de integração da missão, base `c9af600` (t1 #91 e t3 #93 já presentes).
Nenhum dado pessoal, conexão com corretora, consulta a provedor, acesso à VPS,
credencial de produção, push, merge ou deploy manual. Todas as bases e
testes aqui são artificiais, em diretórios temporários.

- Selo em cabeçalho **e rodapé**: memória ausente (arquivo não existe), vazia
  (schema presente, nenhum evento), íntegra (cadeia não vazia conferida),
  adulterada (hash ou predecessor diverge), ilegível (não foi possível abrir
  ou interpretar a base). Apenas `integra` recebe o selo verde. A API autenticada
  de resumo mantém o booleano `integra` e os eventos verificados, e acrescenta
  `estado`. Ausência/ilegibilidade não são uma cadeia verificada.
- Hoje usa uma transação de leitura por visão da memória (verificação,
  proposta, decisão, contagens e última rodada válida). Não há cache entre
  requisições. Não usa histórico de cadeia adulterada/ilegível para propor.
  A tela Memória sinaliza indisponibilidade nesses casos, sem declarar
  quantidades desconhecidas como zero. Não modifica ou exclui o histórico.
- O contrato de saúde M1 mantém as seis rotinas, seus estados, datas e
  contagens; agrega `memoria.estado` sem payload, hash ou caminho. A integridade
  inválida sinaliza ritual falho. O resumo de Hoje reutiliza o snapshot,
  sem reler a cadeia. A documentação de contrato está em
  [saude-operacional.md](../../../saude-operacional.md).
- Vida: `GET /saude` público, texto exato `ok` (200), sem leitura de banco.
  Prontidão: `GET /saude/pronto` público, texto exato `pronto` (200) ou
  `não pronto` (503). Requer memória existente, vazia ou íntegra, e abertura
  das tabelas essenciais de mercado, Radar, pesquisa, oficina, terminal e
  fila. Não cria/migra schema, não exige notas/execuções ainda inexistentes
  em bases legadas, não certifica frescor nem lê credencial. Erros fecham em
  503, sem diagnóstico público. Saúde detalhada e demais páginas continuam
  protegidas pelo mesmo JWT. Nenhuma flexibilização de POST ou origem.
- GETs com SQLite usam o pool de threads do Starlette; não bloqueiam o loop
  ASGI enquanto aguardam um escritor. POSTs e regras financeiras não foram
  redesenhados. O rodapé distingue escrita local auditável e mundo financeiro
  somente leitura (nenhuma ordem). A memória permanece só de acréscimo
  pelos serviços, não pelo painel.
- Fechamento explícito nos caminhos alterados, inclusive inicialização
  SQLite falha, retorno antecipado (Radar 404), abertura parcial de fontes,
  erro de consulta e processamento do ritual. O teste conserva referências
  fortes às conexões criadas (não permite que a coleta de lixo mascare falta
  de `close`).

## Journal e timeout por banco (segundos)

Mantidos os modos históricos, inclusive o DELETE padrão da memória usado
por t1; não há conversão WAL ↔ DELETE, mudança de hash, gatilho ou SQL de
`Store.append`. Não há uso do atalho de leitura imutável. Assim não há
migração de journal exigindo novo plano de backup/restore; a suíte inclui
as provas de snapshot e restauração de t3, sem alteração nesses arquivos.

| Banco | Journal | Timeout escritor / leitor | Por quê, em função da prova abaixo |
|---|---|---|---|
| `investir.sqlite` | DELETE (padrão SQLite) | 30 / 5 | Pasta protegida; append de t1 já serializa escritores; leitura ro funciona inclusive sem auxiliares. Espera de commit exercitada com snapshot aberto. 5 é o antigo timeout implícito do leitor, agora explícito. |
| `mercado.sqlite` | DELETE | 30 / 30 (base web/saúde); 5 (RV/pesquisa) | Pasta protegida pelo painel e por leitores trabalhadores. Mantida a espera de coleta/commit; não se exige auxiliar gravável. GET durante lock não impede vida. Os 5 s já eram o default de RV e pesquisa. |
| `radar/radar.sqlite` | WAL | 30 / 30 | Diretório é exceção gravável do painel (triagem). Com escritor e auxiliares presentes, leitura estritamente ro continua mesmo com reserva de escrita e vê o novo commit. Sem auxiliares e sem permissão, indisponibilidade explícita, nunca cópia antiga. |
| `teses/teses.sqlite` | WAL | 30 / 30 | Exceção gravável (rascunhos/pedidos). Mesmo teste de WAL ativo. GET da oficina passou a abrir ro, sem criar/migrar banco persistente. |
| `pesquisa/pesquisa.sqlite` | DELETE | 5 / 30 (evidência/terminal), 1 (saúde M1) | Pasta protegida; leitor vê fatos confirmados. 5 era default do escritor, agora explícito. Preservada espera curta de saúde e a espera maior das fontes de evidência. |
| `terminal/terminal.sqlite` | DELETE | 30 / 30 | Painel não escreve no terminal; trabalhador confirma e o leitor vê o novo nó. |
| `terminal-fila/fila.sqlite` | DELETE | 30 / 30 | Exceção local de escrita, mas leitores ro continuam sem precisar criar auxiliares. Criação/alteração impedida por chmod retorna 503 na tela, não 500 nem sucesso falso. |
| Bases `*.execucoes.sqlite` | DELETE | 5 / 1 | Registros operacionais curtos, protegidos no leitor. Prova com pesquisa/execucoes (mesmo código para ritual/terminal): commit visível, lock de ~150 ms tolerado e lock persistente esgota 1 s. |

Prontidão usa 5 s por abertura/consulta dos bancos essenciais (memória tem o
mesmo timeout do leitor). É uma sonda sem escrita, não um certificado do
conteúdo de todas as páginas SQLite. Os timeouts são limites de espera
`SQLITE_BUSY`, não SLAs de duração da requisição. Preservamos valores
anteriores comprovados na contenção sintética, sem aumentar esperas ou
permissões para mascarar falhas. Duração e contenção da VPS ainda precisam
de conferência pelo operador; o ensaio não extrapola os 150 ms para uma
transação arbitrariamente longa.

## Ensaio concorrente e permissões

`tests/apoio_sqlite_web.py` + `tests/test_web.py`, subprocessos reais:
escritor e leitor UID 1000, Ubuntu/Linux, SQLite 3.45.1, Landlock ABI 4. Cada
base da tabela é aberta pelos próprios abridores do sistema, com tabelas
reais e registros artificiais. O leitor fica aberto entre commits, não lê
um zip/backup/cópia. Os números de journal e busy_timeout são conferidos.

1. O escritor cria as bases e grava; onde há WAL, o `-wal` não vazio e
   `-shm` existem. O leitor é proibido pelo kernel (Landlock) de abrir
   arquivos para escrita, criar/remover arquivos ou diretórios. A tentativa
   independente de abrir O_RDWR e de criar arquivo é realmente negada;
   SQLite também recusa DDL em mode=ro. Landlock separa direitos dos
   processos mesmo quando o serviço/leitor usam o mesmo UID; um chmod
   global impediria também o escritor DELETE de criar seu journal.
2. Com as conexões do leitor ainda abertas, o escritor confirma outro
   registro em cada base. O leitor comprova o novo registro na mesma
   conexão e nos GETs de Hoje/resumo, Mercado, Radar, Teses, Desk,
   Explorador e saúde. A evidência que alimenta as teses também vê os novos
   fatos. Não se preserva um snapshot entre requisições.
3. Reserva EXCLUSIVE real no escritor: DELETE espera ~150 ms e lê após a
   liberação; WAL lê o confirmado mesmo antes de liberar o escritor.
   Registro de execução com lock persistente dá timeout de 1 s. Enquanto
   GET /mercado aguarda lock, /saude responde antes de liberar o escritor.
   O Store real também confirma um terceiro evento enquanto o leitor
   mantém snapshot breve; leitura seguinte e API veem três eventos, cadeia
   íntegra. Sem esperar tempo arbitrário por frescor.
4. Controle de journal: depois de encerrar o último escritor de duas bases
   descartáveis, ambas estão sem arquivos auxiliares. Sob a mesma
   restrição, DELETE abre; WAL não consegue abrir (nenhum dado antigo
   é servido no lugar). Justifica manter DELETE nas pastas protegidas;
   WAL continua nos dois diretórios graváveis existentes.
5. Teste antes pulado como root: diretório chmod 0555 sem fila, e depois fila
   chmod 0444 + diretório 0555. Negação de escrita confirmada pelo SO,
   POST 503 com explicação, GET 200 e zero pedidos inseridos. Quando
   pytest começa como root, a fixture temporária recebe UID/GID não
   privilegiados e o subprocesso desce para nobody (ou UID/GID 65534),
   sem grupos extras; o próprio subprocesso exige UID não zero. Se o SO
   impedir a troca, skip com motivo explícito; se não oferecer Landlock
   para o ensaio concorrente, skip explícito **pendente**, jamais um verde
   simulado. Neste ambiente não houve skip; a execução como root não
   estava disponível para ensaiar o ramo de troca de UID, mas as permissões
   e concorrência foram exercidas de verdade como não root.

Saída da prova: [permissoes-concorrencia.txt](permissoes-concorrencia.txt).

## Medição da Home (dados de volume realista, artificiais)

Script [medir_home.py](medir_home.py): 500 ativos fictícios, 652.000 preços
(5 anos de pregões), 250.000 registros em cada uma de técnico, fundamentos
e notas (500 pregões), 7.824 coletas, 10.000 eventos de ~1 KiB da memória.
Cenário de estresse de legado: notas sem proveniência comprovada
(`coletas: {}`), exercitando a consulta histórica de fallback. Nenhuma
cotação real ou consulta remota. Synchronous OFF é usado **somente na
geração** da fixture descartável, não no leitor ou em código do serviço.

Rodadas no mesmo container, uma requisição de aquecimento e nove GETs
`/` com TestClient, mesmo script e volume. Perfil cProfile da parte
síncrona da Home. Linha de base isolada de código via `git archive c9af600 src`
em diretório temporário; depois, código desta branch. Sem meta arbitrária.

| Medida | Antes | Depois |
|---|---:|---:|
| Mediana GET Home | 15.175,77 ms | 1.330,84 ms |
| Máx. dos 9 GETs | 18.694,98 ms | 2.146,10 ms |
| Perfil cumulativo `ultimas_notas` | 11,418 s | 1,640 s |
| Perfil total | 11,768 s | 2,604 s |
| Chamadas SQLite `Connection.execute` no perfil | 538 | 38 |

A mediana observada caiu cerca de 91%; o número de consultas confirma
a remoção do gargalo, independentemente da variação de CPU do servidor
compartilhado. A nova verificação também interpreta JSON da memória
para não confundir hash correto com payload ilegível.

Antes: 500 buscas de fallback por ticker sobre PK histórica
(data,ticker,metodologia_versao) sem índice por ticker; `ultimas_notas`
domina o perfil. Depois: uma seleção em lote das últimas datas
com proveniência e desempate pela metodologia, sem alterar schema.
Teste comparativo de legado cobre JSON inválido, empate, valores nulos,
ausência de proveniência, nota já comprovada e contagem de duas consultas
(notas recentes + fallback em lote). Não muda os critérios de frescor,
liquidez ou política de RV. Reutilizar a leitura de memória em Hoje também
evita consultas repetidas e divergência entre selo e dados. Nenhum cache
global, índice arriscado em banco somente leitura ou mudança de journal.

Saídas: [home-antes.txt](home-antes.txt), [home-depois.txt](home-depois.txt).

## Suíte e verificações

| Comando | Resultado |
|---|---|
| `uv run pytest --durations=10 -q` (antes) | 435 passed, 315,32 s, 1 warning; [saída](suite-antes.txt) |
| `uv run pytest -q tests/test_store_server.py tests/test_teses.py tests/test_web.py tests/test_saude.py` | 143 passed, 49,86 s, 1 warning; [saída](testes-focados.txt) |
| `uv run pytest --durations=10 -q` (depois, suíte completa, inclui `-q`) | 440 passed, 336,80 s, 1 warning, sem skips; [saída](suite-depois.txt) |
| `git diff --check` (inclui diff contra c9af600) | [saída](diff-check.txt) |

O top 10 da linha de base é integralmente de testes do atualizador/deploy,
caros por construção (sandboxes e subprocessos). Esses arquivos são
reservados à t3 e não foram alterados, portanto não declaramos ganho da
suíte por eliminar cenários de segurança. A nova suíte inclui mais
asserções e processos. O aviso Starlette/TestClient-httpx já existia.
Depois, a suíte teve 5 testes a mais e durou 336,80 s (+21,48 s);
o top 10 continua inteiramente de deploy. Não foi demonstrada redução
do tempo da suíte inteira; variação de tempo do servidor compartilhado
não é ganho nem regressão causal isolada.

## Capturas reais do painel (Chrome headless, dados artificiais)

[Script local da captura](capturar.cjs) com Chromium/Playwright, viewport
1180×780, servidor em porta efêmera de loopback e app em modo dev somente
para esta fixture. Nenhuma conexão externa. As quatro respostas foram
HTTP 200; o script confere o texto do rodapé antes de salvar cada PNG
([log](capturas.txt)).

| Ausente | Vazia |
|---|---|
| ![Memória ausente](memoria-ausente.png) | ![Memória vazia](memoria-vazia.png) |

| Íntegra | Adulterada |
|---|---|
| ![Memória íntegra](memoria-integra.png) | ![Memória adulterada](memoria-adulterada.png) |

## Limites e pendências operacionais

- Leia de novo após commit; um snapshot legitimamente aberto retém sua
  visão até terminar. Não há snapshot/transação distribuída entre os
  diferentes bancos. DELETE pode bloquear até o timeout se houver
  contenção longa ou recuperação de journal quente; não se disfarça isso
  como memória vazia/íntegra. WAL sem auxiliares acessíveis e sem escrita
  no diretório fica indisponível; na unit existente Radar/oficina têm
  exceções de escrita, não concedemos permissões novas. A prova usa
  fixtures; confirmar permissões de auxiliares e tempos no serviço real.
- Cadeia detecta divergência dos hashes observados, não autentica uma
  cadeia inteiramente substituída ou removida da cauda sem âncora externa.
  Prontidão não substitui saúde detalhada, backup consistente ou revisão
  independente; antes da primeira inicialização das bases essenciais pode
  retornar 503 mesmo com vida 200. Operador/orquestrador conferem após
  integração.
- Sem mudança de política de RV, auth, origem de POST, SQL histórico de
  memória, rotinas de snapshot/restore, deploy, arquivos de governança ou
  licença. Não é uma auditoria/reforma de cada ferramenta do projeto;
  foco nos caminhos de leitura/worker afetados pela tarefa.

## Revalidação após avanço da missão (2026-12-05)

A revisão original da t2 (`17f8511`) foi conciliada localmente com a
missão atualizada (`980dadb`, ref recebida `refs/remotes/missao/base`,
que integra t4 #95). O único conflito de conteúdo foi no final de
`tests/test_mercado.py`: ambas as partes acrescentaram testes
independentes. Foram mantidos o teste de consulta em lote do legado
(t2) e os testes de autorização de Fundamentus/Yahoo (t4), inclusive as
asserções de coleta parcial e preservação das notas antigas. A conexão
em memória do teste de Yahoo passou a usar `closing`.
As fusões automáticas preservam a guarda de fontes desligadas por padrão
e o fechamento dos recursos em `mercado/coletor.py` e
`pesquisa/mercado.py`. Nenhum arquivo reservado foi modificado em
relação à nova base da missão.

| Comando | Resultado |
|---|---|
| `uv run pytest -q tests/test_mercado.py tests/test_governanca.py tests/test_store_server.py tests/test_teses.py tests/test_web.py tests/test_saude.py` | 182 passed, 53,03 s; [saída](merge-focados.txt) |
| `uv run pytest -q` | 452 passed, 361,00 s; [saída](merge-suite.txt) |
| `git diff --check` e `python3 scripts/checar_pr.py --base refs/remotes/missao/base` | [checagens da candidata ao merge](merge-check.txt) |

As duas rodadas usaram UID 1000, sem skips, com o aviso de depreciação
anterior do Starlette/TestClient. As medições de desempenho e capturas
acima continuam sendo as da implementação original de t2; esta rodada
revalida a conciliação, não repete o benchmark. As pendências de termos do
Radar, divergências da main e licença registradas na t4 permanecem
em [DECISIONS.md](../../../../DECISIONS.md). A documentação histórica de
governança incorporada foi mantida como recebida da t4; o contrato atualizado
de prontidão e memória está em [saude-operacional.md](../../../saude-operacional.md).
Revisão independente t5 e aceite operacional aguardam orquestrador/operador.
