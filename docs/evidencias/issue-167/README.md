# Evidências — Issue #167 (M6 / #162 · parte t1)

Escopo: frentes A e C do recorte sem modelo da M6 na Oficina de teses — criar ou abrir rascunho de tese a partir da ideia do Radar (com papel) e da ficha `/empresas/{ticker}` via `POST /teses/nova` com idempotência atômica na Oficina, gravando `emissor` (quando conhecido e válido) e `origem` exibida com link seguro de volta, além de exibir os **Temas econômicos** ligados à empresa na página `/teses/{id}`.

## Ambiente de teste

- Container Linux descartável sem privilégio (`agente`), sem acesso à rede real nem a bases/serviços de produção.
- Todos os dados, bancos SQLite e tokens Access nos testes são 100% artificiais em diretórios temporários (`tmp_path`).
- Nenhum navegador (Playwright/Chromium) foi aberto nem captura de tela gerada (julgamento visual reservado ao preview do mantenedor).

## Comandos executados e resultados

1. Suíte focada (após implementação e adição dos novos testes):
   ```bash
   uv run pytest -q tests/test_radar.py tests/test_teses.py tests/test_web.py tests/test_leitor_cartas.py
   ```
   Resultado: `240 passed, 1 warning in 74.27s`.

2. Suíte completa:
   ```bash
   uv run pytest -q
   ```
   Resultado: `943 passed, 1 skipped, 1 warning in 552.88s`.

3. Verificações de diff e segredos/dados locais:
   ```bash
   git diff --check
   python3 scripts/checar_pr.py --base origin/main
   python3 scripts/checar_pr.py --base origin/mission/162
   ```
   Resultado: `git diff --check: ok` e `0 ocorrências` em ambos os alvos (reexecutado após gravar este arquivo).

## Cobertura funcional e controles negativos verificados

- **Idempotência atômica na Oficina (`src/investir/teses/oficina.py`)**:
  - `buscar_por_origem` e `obter_ou_criar_por_origem` com `BEGIN IMMEDIATE` preservam os triggers só de acréscimo e não alteram `O.criar`.
  - Testado reenvio sequencial (radar com `ideia_id` e legado `radar_id`, empresa por ticker), preservação após novas versões em `O.salvar` e concorrência real com dois processos (`multiprocessing` `spawn`) criando o mesmo rascunho sem duplicar (`tests/test_teses.py::test_oficina_obter_ou_criar_por_origem_idempotente_e_concorrente`).
- **Radar -> Oficina (`src/investir/web/radar.py`, `src/investir/web/teses.py`)**:
  - Ideia com papel exibe ação real `POST /teses/nova` (sem o bloco antigo `rd-prompt` / "Peça ao Claude") e sinaliza rascunho já existente; ideias com múltiplos tickers oferecem ação por ticker.
  - Ideia sem papel (`tickers=[]`) não exibe botão de criar rascunho e devolve `400` no POST.
  - Papel que não pertence à ideia devolve `400`; ideia inexistente devolve `404`; `radar.sqlite` não é modificado em `POST /teses/nova`.
  - Fluxo `POST /radar/{id}/triagem` (`acao=promover` -> `estado='promovido'`) permanece intacto (`tests/test_radar.py::test_radar_ideia_cria_rascunho_na_oficina_sem_duplicar_e_preserva_triagem`).
- **Ficha `/empresas/{ticker}` -> Oficina (`src/investir/web/terminal.py`, `src/investir/web/teses.py`)**:
  - Helpers somente leitura `temas_da_empresa_na_conexao`, `temas_da_empresa` e `identidade_empresa` extraídos e compartilhados.
  - Emissor validado estritamente contra `^(cvm:\d+|sec:\d{10})$` (testado com BR `cvm:5410`, EUA `sec:0000723125` e emissores incompatíveis `ext:`/`b3:` que viram `None`).
  - Botão na ficha alterna de "Criar rascunho na Oficina" para "Abrir rascunho na Oficina" após criação, sem duplicar em reenvio (`tests/test_web.py::test_rascunho_da_ficha_empresa_br_eua_origem_preservada_e_temas_na_tese`).
- **Origem segura e Temas econômicos em `/teses/{id}` (`src/investir/web/teses.py`)**:
  - `t.origem` preservado após `POST /teses/{id}/salvar` e exibido em `/teses/{id}` e `/teses` para `radar`, `empresa`, `leitor_cartas` e `tema` do Explorador.
  - URLs inseguras (`//evil.invalid/...`, `javascript:...`) são rejeitadas e textos são escapados (`tests/test_teses.py::test_teses_exibe_origens_seguras_temas_vazios_e_valida_nova`).
  - Bloco **Temas econômicos** exibe links `/explorador/tema/{slug}` quando há relação sustentada em `terminal.sqlite` e estado vazio honesto quando ausente (sem criar `$INVESTIR_HOME`).
- **Segurança, conexões e fronteiras intocadas**:
  - `POST /teses/nova` com `origem_tipo` exige token Access (`403` sem token) e mesma origem (`405` sem origem ou `cross-site`) (`tests/test_web.py::test_teses_nova_por_origem_exige_access_e_mesma_origem`).
  - Todas as conexões SQLite nos novos caminhos são fechadas explicitamente e rotas GET não criam `$INVESTIR_HOME` (`tests/test_web.py::test_novos_fluxos_oficina_fecham_conexoes_e_get_nao_cria_home`).
  - Permanecem intocados: `src/investir/web/app.py`, `deploy/investir-web.service`, `src/investir/teses/evidencia.py`, `src/investir/teses/modelo.py`, `src/investir/teses/leitor_cartas.py`, `src/investir/teses/servico.py`, `src/investir/web/paginas.py` e o formulário de sha256 das citações (parte t2).

## Limitações e aceite operacional

- Aceite local com fixtures artificiais não substitui aceite operacional na VPS (aguarda integração das demais partes da missão #162, revisão independente, preview visual pelo mantenedor e deploy pelo atualizador automático).
