# Evidências da issue #123 (missão #117 — t2)

Agendamento do leitor automático de cartas no systemd, integração ao atualizador
automático e exposição de estado, descartes e lacunas na saúde operacional e na
oficina de teses (`/teses`).

Todas as provas abaixo foram executadas localmente em container sem privilégio,
com dados e bancos SQLite artificiais em diretórios temporários descartáveis,
sem acesso à VPS, credenciais ou dados reais. Nenhuma captura de tela ou
navegador headless foi utilizado (conforme regra do projeto).

## Comandos executados e resultados

| Verificação | Comando | Resultado |
|---|---|---|
| Testes focados (deploy, saúde, painel) | `uv run pytest -q tests/test_deploy.py tests/test_saude.py tests/test_web.py` | **144 passed**, 1 warning (`StarletteDeprecationWarning`), 302.87s |
| Suíte completa (sem privilégio) | `uv run pytest -q` | **712 passed, 1 skipped**, 1 warning, 470.81s |
| Espaços e guardas de PR | `git diff --check && python3 scripts/checar_pr.py --base origin/mission/117` | `git diff --check: ok`; 0 ocorrências de segredos/dados locais |

## O que foi comprovado nos testes

### 1. Units systemd e atualizador automático (`tests/test_deploy.py`)
- `deploy/investir-teses-leitor.timer`: agenda diária `*-*-* 13:30:00 America/Bahia`
  (fora de `06:40` e `22:15`), `Persistent=true`, `RandomizedDelaySec=300` e
  `WantedBy=timers.target`.
- `deploy/investir-teses-leitor.service`: `Type=oneshot`, `User=investir`,
  `Group=investir`, `UMask=0027`, `Environment=INVESTIR_HOME=/var/lib/investir`,
  `EnvironmentFile=-/etc/investir/leitor-cartas.env`, `WorkingDirectory=/opt/investir`,
  trava `flock --verbose --timeout 300 --conflict-exit-code 75 /var/lib/investir/teses/leitor-cartas.lock`
  invocando `/opt/investir/.venv/bin/investir-teses ler-cartas --resumo`,
  `SuccessExitStatus=75`, `TimeoutStartSec=30min`, `Nice=10`.
- Endurecimento estrito validado: `NoNewPrivileges=true`, `ProtectSystem=strict`,
  `ProtectHome=true`, `PrivateTmp=true`, `PrivateDevices=true`,
  `ProtectKernelTunables=true`, `ProtectKernelModules=true`,
  `ProtectControlGroups=true`, `RestrictNamespaces=true`, `LockPersonality=true`,
  `CapabilityBoundingSet=`, `RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`,
  `ReadOnlyPaths=/var/lib/investir` e `ReadWritePaths=/var/lib/investir/teses`.
  Comentários documentam por que `MemoryDenyWriteExecute` não é ativado (JIT
  Node/V8 das CLIs) e que wrapper/drop-in ficam fora do Git.
- Registro em `UNITS=(...)` de `deploy/investir-atualizar.sh` e passagem completa
  da suíte de sandbox de deploy e rollback sem alterar nenhuma unit
  `investir-gestoras-*.service`.

### 2. Saúde operacional (`tests/test_saude.py` e `tests/test_web.py`)
- Componente `leitor_cartas` em `saude.resumo()` lendo `teses/leitor_cartas.sqlite`
  exclusivamente em `mode=ro`, com cadência `Diária, às 13h30 (America/Bahia)`,
  tolerância de 26h após o último sucesso e limite de 35 min para `em_andamento`.
- Mapeamento completo validado: `base_ausente` (sem criar diretório/arquivo),
  `sem_dados`, `ok`, `atrasado` (>26h), `parcial` (`parcial` e `teto`), `falhou`
  (`falhou`, `erro`, `sem_modelo`, `iniciada` expirada >35 min e banco corrompido),
  `em_andamento` (`iniciada` recente).
- Controle negativo de `ultimo_sucesso`: confirmado que `parcial`, `teto`,
  `falhou`, `sem_modelo` e `iniciada` nunca sobrescrevem o `ultimo_sucesso`
  anterior.
- Controle negativo de escrita: confirmado que `GET /api/saude` e
  `GET /saude/detalhe` funcionam com `INVESTIR_HOME` e `teses/` somente leitura
  (`0555`/`0444`), sem criar arquivos ou alterar bytes.
- Controle negativo de privacidade: sentinelas de ticker, gestora, caminho e
  texto de erro inseridos no SQLite não aparecem em `saude.resumo()`,
  `/api/saude` nem `/saude/detalhe`.
- Exibição de `Leitor de cartas` em `/saude/detalhe` com formatação
  singular/plural de `teses_importadas`, `descartes` e `lacunas_recentes`.

### 3. Visibilidade na oficina (`/teses` em `tests/test_web.py`)
- Bloco compacto `Leitor automático de cartas` exibido quando
  `teses/leitor_cartas.sqlite` existe, com status, horário da última execução,
  contagem da última rodada (teses importadas e candidatos descartados), uso
  diário frente aos tetos e lista curta de lacunas recentes com escape HTML.
- Degradação segura sem erro 500 quando o banco está ausente (bloco omitido, sem
  criar arquivos), vazio (`Sem dados`) ou corrompido (`Falhou` com mensagem fixa).
- Rotas POST e autenticação inalteradas.

## Limitações, suposições e pendências

1. **Execução paralela com `t1` (#122):** no momento desta entrega, a parte `t1`
   (`src/investir/teses/leitor_cartas.py`, `investir-teses ler-cartas` e
   `tests/test_leitor_cartas.py`) ainda estava em andamento em branch paralela e
   não havia sido integrada à `mission/117`. Por isso:
   - `tests/test_leitor_cartas.py` não existia neste checkout para ser executado
     em conjunto; nenhum arquivo pertencente à `t1` foi criado ou alterado aqui
     para evitar conflitos de merge.
   - `saude.ler_leitor_cartas()` usa introspecção somente-leitura (`sqlite_master`
     e `PRAGMA table_info`) aceitando o esquema canônico (`execucoes`, `lacunas`,
     `descartes`, `documentos_lidos`) e apelidos usuais de colunas/tabelas
     (`rodadas`, `resumo` JSON, `rejeicoes`, `importacoes`). Na revisão `t3`
     (após merge de `t1` e `t2` em `mission/117`), validar o alinhamento exato do
     esquema de `teses/leitor_cartas.sqlite` e rodar `tests/test_leitor_cartas.py`
     em conjunto com `test_deploy.py`, `test_saude.py` e `test_web.py`.
2. **Aceite operacional na VPS — aguarda operador:**
   - `systemd-analyze` não está instalado neste container descartável; após o
     deploy pelo atualizador automático, o operador deve confirmar:
     - `systemd-analyze verify /etc/systemd/system/investir-teses-leitor.{service,timer}`
     - timer `investir-teses-leitor.timer` habilitado e agendado para 13:30 Bahia
     - `/etc/investir/leitor-cartas.env` e eventual drop-in do operador (fora do Git)
     - primeira execução real (`investir-teses ler-cartas --resumo`) e conferência
       visual em `/teses` e `/saude/detalhe`.
