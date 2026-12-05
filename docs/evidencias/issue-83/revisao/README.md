# Revisão adversarial M3 (#83 · parte t5 · issue #99)

Revisão independente do código entregue pelas partes t1 (`94e8bd4`), t3 (`c9af600`),
t4 (`980dadb`) e t2 (`ab1f7d2`) na branch de integração `mission/83`. Todas as
provas abaixo foram executadas em ambiente descartável com dados artificiais e
UID não privilegiado (`uid=1000`), sem acesso à VPS, credenciais ou patrimônio real.

> **Aviso de escopo:** aceite em fixture/sandbox **não é aceite operacional em
> produção**. Os itens que dependem de humano (licença, ramos, autorização de
> fontes, `systemd-analyze verify`, primeiro deploy e conferência da VPS) estão
> listados explicitamente ao final.

## 1. Defeitos encontrados e corrigidos (com teste de regressão)

Todos os testes de regressão abaixo foram executados **antes** da correção
(confirmando a falha) e **depois** da correção (confirmando a aprovação).

| # | Parte / arquivo | Defeito encontrado | Correção cirúrgica | Teste de regressão |
|---|---|---|---|---|
| 1 | t1 · `src/investir/teses/servico.py` | Em `_registrar`, recusar uma versão por `faltas` (ex.: tentar registrar a versão mais recente ainda sem debate) gravava `recusado` incondicionalmente em `registros`, ocultando um pedido pendente válido de outra versão em `O.pedidos_pendentes(c)` (diferente da guarda já existente para hash inexistente). | Extraído `_anotar_recusa_sem_ocultar_pedido` e aplicado também à recusa por `faltas`. | `tests/test_teses.py::test_registro_recusado_por_faltas_nao_consome_pedido_valido_de_outra_versao` (falhou antes com `assert [] == [vhash]`). |
| 2 | t2 · `src/investir/web/dados.py`, `meus_dados.py`, `radar.py`, `terminal.py`, `teses/evidencia.py`, `terminal/fila.py`, `web/app.py` | (a) Com memória `ilegivel`, `GET /dados` e `GET /radar` devolviam HTTP 500 (`sqlite3.DatabaseError`); com memória `adulterada`, `GET /dados` (sem `estado.json`), `GET /politica`, `GET /ativo/{ticker}` e `GET /radar` continuavam lendo/exibindo dados da memória adulterada. (b) `GET /politica`, `/empresas`, `/teses/1` e `/desk` criavam `$INVESTIR_HOME` via `criar=True` (inclusive `fila.abrir_leitura()`). (c) `web/radar.py:mesma_origem` aceitava `Origin` com esquema não-HTTP(S) como `javascript://testserver` (retornando 200/303 em vez de 405). | Adicionado `dados.abrir_se_integra()` e usado em `web/meus_dados.py` e `web/radar.py`; verificação de integridade em `dados.rv()` e `dados.acompanhamento()`; `criar=False` nos leitores GET; validação de esquema `http`/`https` e `Host` não vazio em `mesma_origem`; ajuste da docstring de `web/app.py`. | `tests/test_web.py::test_memoria_ilegivel_e_adulterada_nao_geram_500_nem_exibem_dados_adulterados`, `test_rotas_get_nao_criam_diretorio_investir_home` e `test_post_recusa_origin_null_ou_esquema_invalido` (os 3 falharam antes). |
| 3 | t3 · `src/investir/copia.py` | Ao rodar `snapshot`, `verificar_dados` ou `restaurar` como `root` (como ocorre em `investir-atualizar.service`) sobre bancos `WAL` (`radar/radar.sqlite`, `teses/teses.sqlite`) sem auxiliares prévios, `_abrir_ro` criava `-wal` e `-shm` pertencendo a `root:root` e não os removia ao fechar — o que bloquearia escrita (e leitura em `0600`/`0640`) pelos serviços rodando como `investir:investir` após o primeiro deploy ou rollback. | Criados `_abrir_ro_seguro` e `_alinhar_auxiliares`, realinhando `uid:gid` e modo dos auxiliares `-wal`/`-shm` criados para os do banco principal quando `os.geteuid() == 0`. | `tests/test_copia.py::test_root_nao_deixa_auxiliares_wal_com_dono_root` (falhou antes com `snapshot deixou radar.sqlite-wal sem chown para dono do banco`). |
| 4 | t4 · `src/investir/radar/coletor.py` | `rodar_historico` ainda consultava `historico.IBOV_URL` (Yahoo Finance) por padrão sem autorização expressa. | Exigida flag específica `INVESTIR_RADAR_YAHOO_AUTORIZADO == "1"` (separada da flag da pesquisa); sem ela, nenhuma requisição ao Yahoo é enviada, o Ibovespa fica como lacuna explícita (`Yahoo desativado`) com status `parcial`, preservando CDA, cotas CVM e CDI. | `tests/test_radar.py::test_rodar_historico_desativa_yahoo_por_padrao_preservando_cotas_e_cdi` (falhou antes com chamada efetiva ao endpoint do Yahoo). |
| 5 | t4 · `scripts/checar_pr.py` | Falsos negativos no detector de segredos: atribuições camelCase (`accessToken`, `clientSecret`, `dbPassword`), literais com aspas triplas Python, credenciais em URLs de banco/serviço não-HTTP (`postgres://`, `redis://`, `mysql://`, etc.), atribuições inline (`run: API_KEY=<valor> cmd`) e arquivos de chave/certificado privado (`.pem`, `.key`, `.p12`, `.pfx`, `id_rsa`, `id_ed25519`, inclusive binários). Pré-checagem na `origin/main` (513 arquivos) também revelou falso positivo em `INVESTIR_X_BEARER=unset`. | Ampliados padrões `CHAVE`/`CAMEL`, `LITERAL_TRIPLO`, `INLINE_ENV`, `credencial em URL` e `tipo_caminho`, sem imprimir valores; incluídos `"set"` e `"unset"` em `EXEMPLOS`, mantendo 0 falsos positivos na árvore da M3 e nos 513 arquivos de `origin/main`. | `tests/test_governanca.py::test_detecta_camelcase_aspas_triplas_url_banco_inline_e_chaves_sem_vazar_valores` (falhou antes com `0 ocorrências`). |
| 6 | Conciliação t1–t4 · `README.md`, `SPEC.md`, `AGENTS.md`, `DECISIONS.md`, `docs/governanca/termos-de-fontes.md` | Documentos não citavam `/saude/pronto`, os cinco estados exatos da memória (`ausente`, `vazia`, `integra`, `adulterada`, `ilegivel`) nem a CLI `investir-copia`; `DECISIONS.md` ainda dizia que a t2 estava "em implementação". | Conciliados os quatro documentos principais e `termos-de-fontes.md` exatamente com o código entregue por t2/t3/t4 e reforçado pela t5. | `tests/test_governanca.py::test_documentos_coerentes_com_rotas_estados_memoria_copia_licenca_e_workflow` (falhou antes em `README.md não cita a rota /saude/pronto`). |

## 2. O que foi conferido sem defeito

- **Memória (t1):** `Store.append` com `BEGIN IMMEDIATE` e `timeout=30`; testado adicionalmente com **4 processos concorrentes** (80 eventos) e **escritor morto com `SIGKILL` no meio da transação** (`tests/test_store_server.py::test_store_quatro_processos_e_escritor_morto_no_meio_da_transacao`), comprovando rollback automático do hot journal, `verify_chain() == True`, banco legado sem migração ou perda e gatilhos `UPDATE`/`DELETE` intactos.
- **Teses (t1):** retomada idempotente após interrupção em cada ponto (após tese, após 1ª contestação, antes do aceite), congelamento do debate original (`oficina_debate_id` e desambiguação legada), reprocessamento repetido sem duplicar eventos ou aceite, hash inexistente/vazio recusado e versão antiga pedida explicitamente preservada sem reativar nem duplicar aceite.
- **Painel (t2):** cinco estados da memória (`ausente`, `vazia`, `integra`, `adulterada`, `ilegivel`) visualmente distintos na tela; zero ocorrências de `immutable` em `src/`, `tests/`, `deploy/` e `scripts/`; fechamento explícito de conexões (`test_caminhos_web_fecham_conexoes_inclusive_erros`); leitor sem privilégio sob Landlock com escritor concorrente (UID 1000, sem skips); `/saude` (`ok`, 200) e `/saude/pronto` (`pronto`, 200 / `não pronto`, 503) sem dados sensíveis; autenticação JWT fail-closed e POST restrito às rotas explícitas.
- **Deploy (t3):** todos os 13 pontos de falha pós-instalação e 3 pré-instalação no sandbox, diretórios `pesquisa` e `radar` em instalação limpa e atualização, invocação da suíte como `runuser -u nobody -- env -i ...` com UID efetivo != 0 e negação real de escrita, token Git somente via credential helper sem aparecer em argumentos ou logs, idempotência após recuperação, restauração seletiva que preserva eventos mais novos que o snapshot, recusa de perda sem autorização e snapshot com WAL pendente sob escritor/leitor abertos.
- **Guardas root em `tests/test_deploy.py` e `tests/test_web.py`:** nenhum pulo silencioso remanescente. Em `test_deploy.py` (33 testes, 0 skips) e `test_web.py` (79 testes, 0 skips), os testes rodam efetivamente sem privilégio (UID 1000); se o runner iniciar como root, descem para `nobody` (`65534`), só emitindo skip explícito (`PENDENTE: ...`) se o kernel não oferecer Landlock ou impedir a troca de UID.
- **Governança (t4):** `.github/workflows/pr.yml` restrito a `pull_request` em `main` com `permissions: contents: read`, `persist-credentials: false`, `enable-cache: false`; `DECISIONS.md` conferido contra `origin/main` (ADR 004) e ADRs locais sem conteúdo inventado; nenhum arquivo `LICENSE` criado e nenhum campo `license` em `pyproject.toml`; refs remotas de ramos inalteradas; Fundamentus, Yahoo (pesquisa e Radar) desligados por padrão e brapi sem coletor.

## 3. Demonstração integrada em ambiente descartável

Executada com [demonstrar.cjs](demonstrar.cjs) em `/tmp` sob UID 1000 (dados
artificiais, loopback em porta efêmera, sem rede externa). Saída completa em
[demonstracao.txt](demonstracao.txt):

1. **Ausente e vazia:** `/saude` = `200 ok`, `/saude/pronto` = `503 não pronto` (ausente) → `200 pronto` (vazia + bases essenciais), selos distintos `Memória ausente` e `Memória vazia` (sem selo verde).
2. **Dois escritores concorrentes + painel lendo:** dois processos (`escritor-a`, `escritor-b`) gravaram 30 eventos cada (= 60 eventos, 60 `prev_hash` distintos, `verify_chain() == True`, triggers intactos) enquanto o painel atendeu 32 leituras HTTP 200 concorrentes.
3. **Snapshot com WAL pendente:** `investir-copia snapshot` e `verificar` aprovados com escrita WAL pendente em `radar/radar.sqlite`.
4. **Adulteração detectada na tela:** alteração direta em `investir.sqlite` detectada imediatamente (`/saude/pronto` = 503, `/api/saude` = `adulterada`/`ritual=falhou`, `/memoria` e `/` bloqueiam histórico/proposta com selo `Memória adulterada`, e `/dados`, `/politica` e `/radar` degradam com HTTP 200 sem exibir dados adulterados).
5. **Recuperação offline preservando contagem e cadeia:** após corromper também `radar/radar.sqlite`, `investir-copia restaurar --offline --somente-invalidos` restaurou ambos os bancos, mantendo exatamente os 60 eventos, último hash `31619fbc01f7`, `verify_chain() == True`, triggers restaurados e `/saude/pronto` = `200 pronto`.
6. **Evento #61 mais novo que o snapshot:** restauração seletiva recuperou o Radar corrompido preservando os 61 eventos da memória; tentativa de restauração total sem `--permitir-perda-eventos` foi recusada (`memória mais nova ou divergente`).
7. **Estado ilegível:** banco substituído por bytes inválidos → `/saude/pronto` = 503, selo `Memória ilegível`, `/dados`, `/politica` e `/radar` sem HTTP 500.

| Estado | Captura |
|---|---|
| Ausente | ![Memória ausente](memoria-ausente.png) |
| Vazia | ![Memória vazia](memoria-vazia.png) |
| Íntegra (60 eventos concorrentes) | ![Memória íntegra](memoria-integra.png) |
| Adulterada (`/memoria`) | ![Memória adulterada](memoria-adulterada.png) |
| Adulterada (`/` — Hoje) | ![Hoje com memória adulterada](hoje-adulterada.png) |
| Recuperada (60 eventos e cadeia íntegra) | ![Memória recuperada](memoria-recuperada.png) |
| Ilegível | ![Memória ilegível](memoria-ilegivel.png) |

## 4. Verificações executadas (UID 1000)

| Comando | Resultado | Evidência |
|---|---|---|
| `uv run pytest -q tests/test_store_server.py tests/test_teses.py tests/test_web.py` | **125 passed**, 0 skipped, 1 warning (60,53 s) | [testes-focados.txt](testes-focados.txt) |
| `uv run pytest -q tests/test_deploy.py tests/test_web.py` | **112 passed**, 0 skipped, 1 warning (298,70 s) | [testes-focados.txt](testes-focados.txt) |
| `uv run pytest --durations=10 -q` (suíte completa, UID 1000) | **461 passed**, 0 skipped, 1 warning (274,12 s) | [suite-completa.txt](suite-completa.txt) |
| `NODE_PATH="$(npm root -g)" node docs/evidencias/issue-83/revisao/demonstrar.cjs` | Demonstração integrada aprovada + 7 PNGs (< 110 KB) | [demonstracao.txt](demonstracao.txt) |
| `git diff --check` e `python3 scripts/checar_pr.py --base origin/mission/83` | Limpo; **0 ocorrências** sem expor valores | [checagens.txt](checagens.txt) |
| Pré-checagem de `scripts/checar_pr.py` sobre `origin/main` | **513 arquivos**, **0 ocorrências** | [checagens.txt](checagens.txt) |
| `bash -n deploy/investir-atualizar.sh` | exit 0 | [checagens.txt](checagens.txt) |

O único warning emitido pela suíte é a depreciação já existente do Starlette `TestClient` com `httpx`.
O top 10 de durações em `suite-completa.txt` continua integralmente composto por cenários de sandbox de `tests/test_deploy.py` (9,04 s a 17,37 s cada).

## 5. Pendências humanas (fora do alcance de sandbox/agentes)

- **Escolha de licença (Caio):** decidir licença própria antes de criar `LICENSE` e campo `license` em `pyproject.toml` (não foi criada licença por padrão).
- **Destino dos ramos divergentes (mantenedor):** aprovar a destinação da [matriz de ramos](../../governanca/ramos.md) e reconciliar o PR final da M3 com `origin/main` (#58 / ADR 004) e `origin/mission/82` (M2), sem apagar ou mover refs automaticamente.
- **Autorização formal de fontes (mantenedor/operador):** manter Fundamentus (`INVESTIR_FUNDAMENTUS_AUTORIZADO`), Yahoo da pesquisa (`INVESTIR_YAHOO_AUTORIZADO`) e Yahoo do Radar (`INVESTIR_RADAR_YAHOO_AUTORIZADO`) desativados até autorização expressa (ou migração do benchmark do Radar para a solução da ADR 004 na conciliação com `origin/main`); validar termos/cota antes de implementar brapi.
- **Conferência operacional e primeiro deploy na VPS (operador):**
  - Rodar `systemd-analyze verify /etc/systemd/system/investir-*.service /etc/systemd/system/investir-*.timer /etc/systemd/system/investir-*.path` (não disponível neste container).
  - Acompanhar a transição do atualizador legado para o novo `deploy/investir-atualizar.sh` e confirmar o primeiro ciclo automático (sem induzir falhas/rollback na VPS real).
  - Conferir SHA instalado, Python 3.12 independente do venv, `runuser`/`nobody`, helper `gh`, espaço e retenção em `/var/backups/investir`, permissões de bancos e auxiliares WAL sob `investir:investir`, vida (`/saude`), prontidão (`/saude/pronto`), saúde autenticada (`/saude/detalhe`, `/api/saude`), contagem e cadeia da memória real.
- **Check hospedado do PR final para `main`:** `.github/workflows/pr.yml` roda apenas em PRs destinados à `main` no GitHub Actions e ainda precisa ser verificado na abertura do PR final da M3.
