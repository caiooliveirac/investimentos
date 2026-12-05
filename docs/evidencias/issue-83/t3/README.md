# M3 — t3 (#86): deploy recuperável e cópias SQLite

**Aceite em sandbox, não em produção.** Base de trabalho: `5963ae2` (M1),
branch `agente/86-dar-ao-atualizador-snapshot-consistente`. Não houve acesso a
credenciais, à VPS, ao patrimônio real ou a serviços do systemd real. Nenhuma
publicação, merge ou alteração de unit. A revisão independente da M3 (t5) e as
conferências do operador continuam separadas.

## Contrato implementado

- Uma tabela de diretórios/modos (`DIRS`) serve à checagem e à criação, inclusive
  quando o SHA do checkout já é o SHA remoto. `investir:investir`: raiz e
  terminal, terminal-fila, teses, teses/artefatos e entrada em 0750; pesquisa e
  radar em 0700. A criação precede o reload e a ativação das units. Timers e
  path são derivados da lista única de units.
- Fetch por pull da branch (main por padrão). A credencial é tratada pelo
  helper do Git executado como ubuntu, não armazenada em variável/comando
  contendo o token. O fetch não emite seu stderr/stdout no journal.
- Worktree temporária, suíte com `runuser -u nobody -- env -i …`, HOME, dados
  fictícios, TMPDIR, cache e Python do uv separados. O UID efetivo deve ser
  diferente de zero. O usuário que serve as bases (investir) **não** é o
  usuário da suíte. Testes/sync da worktree e preparação da recuperação
  precedem qualquer pausa dos serviços. A worktree e a trava são limpas/liberadas.
- Guarda o SHA anterior, cópia das units *efetivamente instaladas* (inclusive
  ausência), script anterior e estado de ativação/habilitação dos agendamentos
  e do web. Pausa os gatilhos de escrita, adia se houver rotina longa ativa ou
  job pendente, para o web e cria o snapshot. Não mata uma coleta antiga para
  impor uma atualização.
- Troca checkout, guarda o venv anterior por rename no mesmo filesystem e
  sincroniza o novo venv. Ao recuperar não depende de rede ou de nova
  sincronização. O helper de cópia é executado por Python 3.12 fora do venv
  mutável; seus módulos são extraídos do commit testado, não da worktree
  gravável pelo usuário de teste.
- Instala units/script e recarrega o systemd, verifica bancos antes de subir
  serviços, espera o web ativo e `GET /saude` com resposta `ok` (tentativas
  limitadas, sem imprimir resposta), ativa e confirma timers/path e verifica
  os bancos novamente. `/saude` continua sendo sinal de vida, não certificado
  de frescor nem substituto da saúde autenticada.
- Falha depois de tocar serviços: código de saída não zero e fase; rollback
  do checkout, venv, units/script e estado dos serviços. Novas units ausentes
  na versão anterior são removidas. O web anterior ativo é reiniciado e tem
  sua vida conferida. Bancos válidos não são revertidos. Se a verificação dos
  bancos falha, a restauração é seletiva, após parar os serviços conhecidos,
  sem jamais autorizar perda de eventos. Falha da própria recuperação é
  reportada como **incompleta** (preserva metadados e temporário para inspeção),
  não mascarada como sucesso.
- Lock exclusivo `flock` em inode estável. Nenhuma worktree/venv temporário ou
  lock ativo remanescente após recuperação bem-sucedida; arquivo de lock
  fica propositalmente no lugar. Diretórios da raiz de dados corrigidos
  permanecem, inclusive depois de rollback.

## Cópias e restauração

A CLI instalada é `investir-copia` (também `python -m investir.copia`).
Exemplos **somente** com diretórios artificiais já preparados em uma sandbox:

```sh
export INVESTIR_HOME=/tmp/sandbox-investir/dados
SNAP=$(investir-copia snapshot --destino /tmp/sandbox-investir/copias --reter 5)
# SNAP é o caminho publicado pelo comando, fora de INVESTIR_HOME.
investir-copia verificar --snapshot "$SNAP"
investir-copia verificar --origem "$INVESTIR_HOME" --referencia "$SNAP"
# Destino explícito, existente, sem leitores nem escritores:
investir-copia restaurar --snapshot "$SNAP" --destino /tmp/sandbox-investir/restaurado --offline
```

Descobre bancos por extensão SQLite ou cabeçalho, inclusive subdiretórios e
bases de execução. Usa `sqlite3.Connection.backup`, não `cp` de banco vivo.
Assim, cada banco é uma visão consistente, inclusive transações confirmadas
ainda presentes no WAL. O conjunto **não** é uma transação distribuída — a
pausa dos escritores gerenciados no deploy fornece o corte comum. A CLI
isolada admite escritor concorrente, com consistência por banco.

A cópia armazenada é autocontida em DELETE, sem dependência de WAL/SHM. No
manifesto: caminho relativo, tamanho, SHA-256, dono/grupo/modo de origem,
journal persistente (WAL ou DELETE); para `investir.sqlite`, quantidade de
eventos e último hash ('genesis' se vazia). Publica apenas após verificar
hashes, `PRAGMA integrity_check` e `Store.verify_chain()`; usa a API pública
de Store em uma segunda cópia descartável porque seu construtor inicializa
schema. Não inicializa bancos ausentes. O manifesto detecta adulteração
acidental; não é assinatura contra quem consiga reescrever também o manifesto.

A restauração exige destino explícito e confirmação de acesso exclusivo
(`--offline`); verifica primeiro a cópia completa e as guardas de memória,
prepara arquivos e substitui somente após as guardas. Descarta auxiliares
antigos e restaura o modo persistente do journal e as permissões de origem.
A memória atual pode ser mais antiga com o mesmo prefixo, mas não mais nova
nem divergente. Se a contagem/prefixo não puder ser provado (p.ex., memória
ilegível), a operação recusa alterar a memória sem autorização. Há uma
opção explícita de perda de eventos para restauração manual de fixture ou
decisão extraordinária do operador: **não usada pelo atualizador**.
Na recuperação automática (`--somente-invalidos`), uma memória íntegra com
eventos acrescentados após o corte é conservada. Bases não listadas não são
apagadas. A substituição é atômica por arquivo, não entre vários bancos;
exige exclusividade durante toda a operação.

Snapshots do deploy: **`/var/backups/investir/snapshot-…/`**, fora de
`/var/lib/investir`, raiz privado ao root (0700), manifesto e bases
privados; subdiretório `deploy-anterior/` com SHA, units, script e estados
anteriores. Retenção padrão 5 (configurável por `INVESTIR_COPIAS_RETER` no
ambiente do atualizador; na CLI, `--reter N`, N >= 1). Só elimina snapshots
publicados no padrão da ferramenta, não outros diretórios. Não remover
snapshots ativos e não rodar outra retenção simultaneamente ao deploy.

## Roteiro reproduzível das falhas

`uv run pytest -q tests/test_deploy.py tests/test_copia.py` em checkout local.
Cada teste de deploy cria origem Git **local** com commits A/B reais,
checkout independente, diretórios descartáveis, units A instaladas (ou
ausentes na instalação limpa), venv marcado, bancos SQLite de fixture
com 3 eventos. Stubs de systemctl, install, uv, curl, stat, git (wrapper de
git local) e runuser não executam atualização do SO; os comandos de saúde,
habilitação, atividade, reload e restart mantêm estado simulado e são
assertados. SQLite e o CLI de cópia/recuperação rodam de verdade.

| Cenário (teste/parâmetro) | Injeção e resultado conferido |
|---|---|
| Instalação limpa, mesmo SHA | Sem units, venv ou bases: testa primeiro; todos os caminhos/modes, web e agendamentos convergem; manifesto vazio válido. |
| Convergência sem SHA novo | Units e dirs faltantes (incluindo pesquisa/radar): convergência; próxima execução não testa, sincroniza ou reinicia de novo. |
| Atualização A→B | Pesquisa ausente, radar com modo incorreto: corrige, snapshot de A, troca só após prova de suíte, units B e web B. |
| `fetch` | Erro artificial imprime marcador de segredo no stderr do fetch; não aparece no log do script; A intacto. |
| `sync-teste`, `teste` | Falha de dependências ou pytest da worktree: não toca serviços, units, checkout, dados nem venv A. |
| `diretorios` | Falha ao preparar um diretório: volta a ativar os agendamentos e web de A, sem troca. |
| Snapshot anterior reprovado | Banco de radar inválido antes da atualização: não publica cópia ruim nem troca checkout; reativa serviço anterior. |
| `checkout` | Checkout B realizado, retorna erro: reverte A. |
| `sync` | Sync instalado cria venv parcial B, retorna erro: restaura venv A por rename, sem sync de A. |
| `install`, `script` | Erro após copiar primeira unit ou script B: restaura bytes/ausência das units e do script A. |
| `daemon-reload` | Systemd simulado carrega B e retorna erro: recarrega A. |
| `restart` | Web B iniciado, comando retorna erro: para B e reinicia A. |
| `saude` | Todas as tentativas de B devolvem resposta inválida, A devolve ok após recuperação. |
| `enable`, `timer-verify` | Falha após ativação parcial ou após enable na conferência de agendamentos: restaura enable/atividade antigos, incluindo timer ausente e desabilitado. |
| `banco`, `memoria` | Corrupção sintética do radar ou de payload da memória (sem mudar os hashes/contagem); verificação reprova, restauração real recupera dados e 3 eventos íntegros. |
| `banco-eventos-novos` | Após ativação, apenda evento legítimo e danifica radar: restaura apenas radar; 4 eventos íntegros, prefixo A intacto. |
| `memoria-mais-nova` | Após ativação, 4 eventos e cadeia danificada: restauração da memória recusada; A e serviços recuperados, contagem 4 preservada; recuperação explicitamente incompleta. |
| Fail em instalação limpa | Não havia serviços/units/venv; erro de enable remove criações e não inventa serviços anteriores. |
| Rotina ativa | Adia sem matar trabalhador em andamento e sem trocar versão. |
| Lock | Uma segunda tentativa não entra enquanto outra detém a trava; após liberar, lock reaproveitável. |

Em cada recuperação completa, assert do SHA, das units carregadas e
instaladas, venv anterior, estados prévios de timers/path e web e cadeia de
memória; verificação real do radar. Nova tentativa após erro de sync e
após recuperação de radar com evento novo termina em B, sem resíduos.
A prova do UID usa processo real, e verifica escrita negada em fixture
somente leitura. Neste container o pytest roda como agente não root;
quando iniciado por root em ambiente capaz de trocar usuário, a sandbox
encaminha runuser real a nobody e o teste de permissões troca o UID no
subprocesso. Não foram trocadas identidades privilegiadas aqui.

`tests/test_copia.py`: escritor em processo spawn independente e leitor
em transação aberta com WAL não vazio; restaura o prefixo confirmado,
contagem e último hash iguais aos do manifesto, cadeia íntegra. Outros
testes conferem todos os caminhos de banco, hash/tamanho/retenção,
adulteração (inclusive com hash de arquivo recalculado), recusa da
memória mais nova antes de tocar qualquer banco, restauração seletiva e
auxiliares obsoletos. Tudo com dados sintéticos.

## Limites e conferências PENDENTES do operador

- [ ] **Revisão/integração da M3**: confirmar checks da branch de integração.
  O código aqui não publica nem implanta diretamente.
- [ ] **Primeiro deploy automático real**: o script que controla uma
  atualização é o que já estava instalado. A passagem inicial do atualizador
  legado para este código não pode ser retroativamente protegida por ele.
  Verificar o primeiro ciclo e a convergência do atualizador novo; **não
  induzir falha/rollback na VPS**. Confirmar SHA, vida do painel, tela
  autenticada, estados das rotinas e contagem/cadeia antes/depois sem expor
  dados. Conferir compatibilidade do helper de credenciais gh e runuser,
  disponibilidade do Python 3.12 independente do venv e ausência de skipping
  dos testes de permissão. Nenhum token deve ser registrado.
- [ ] **Units**: nesta integração, `systemd-analyze verify deploy/*.service
  deploy/*.timer deploy/*.path` foi executado localmente; os avisos foram de
  binários `ExecStart` ausentes nos caminhos da instalação (`/opt/investir`
  e `/usr/local/sbin`), que não existem neste checkout. Nenhum erro de sintaxe
  foi reportado, mas isso não valida os executáveis, ambiente, dependências ou
  permissões reais. Conferência do operador no host instalado, comando exato:
  ```sh
  systemd-analyze verify /etc/systemd/system/investir-*.service /etc/systemd/system/investir-*.timer /etc/systemd/system/investir-*.path
  ```
  Conferir serviços/agenda habilitados/ativos e `curl -fsS http://127.0.0.1:8410/saude`
  (apenas ok). Não foram acionados systemctl nem curl reais neste teste.
- [ ] **Snapshots**: conferir localização `/var/backups/investir`,
  propriedade root:root, 0700, espaço para até cinco cópias + uma em
  preparação e para dois venvs temporariamente; confirmar que /opt e o
  checkout estão no mesmo filesystem (hipótese para o rename do venv);
  verificar manifesto,
  integridade, contagem/hash e retenção. Conferir donos/modos de bases e
  auxiliares WAL/SHM, e que o usuário investir lê/escreve nos caminhos
  autorizados sem acessar o diretório privado de snapshots. Cópia local
  não substitui backup independente do disco/servidor.
- [ ] **Exclusividade**: confirmar que não há MCP/CLI/escritor externo às
  units gerenciadas durante a pausa, especialmente na restauração. O
  parâmetro offline é compromisso de exclusividade, não detector universal
  de processos. Se não puder garantir isso, não restaurar. O mecanismo não
  sobrescreve memória ilegível/mais nova, nem autoriza apagar eventos.
- [ ] **Tempo e falhas persistentes**: medir a duração do teste, cópia,
  verificação e reinício com volume real dentro do timeout da unit; há uma
  janela planejada de indisponibilidade em torno da troca (não é deploy
  zero-downtime). Se houver falha irrecuperável de disco/SO, SIGKILL,
  desligamento, falha persistente de systemd ou corrupção não recuperável
  sem perder eventos, o operador precisa inspecionar o snapshot e os
  metadados do estado anterior. O trap cobre erros dos comandos e sinais
  TERM/INT normais, não promete recuperação atômica após pane da máquina.
  Não apagar o temporário preservado por recuperação incompleta antes da
  investigação. Não executar simulação de falha em produção (somente
  repetir em cópia descartável).
- [ ] **Escopo dos backups**: bancos SQLite, não arquivos JSON de entrada,
  políticas, artefatos externos ou demais arquivos da máquina. Cópias
  externas/duráveis destes exigem plano operacional separado. Uma base
  auxiliar corrompida restaurada ao corte pode perder suas próprias
  alterações posteriores; a guarda da memória de decisões é mandatória.
  Não supor que integridade SQLite assegure compatibilidade de schema com
  futuras migrações destrutivas; estas exigem plano específico.

Veja [saídas dos testes](testes.txt) e [índice da issue #86](../../issue-86/README.md).
