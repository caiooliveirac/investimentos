# Evidências — missão #162 (Oficina M6, recorte sem modelo)

Revisão adversarial da parte t3 (issue #189) sobre o que as partes t1 (#167) e t2 (#183) entregaram na Oficina. A suíte completa rodou na árvore de código `43e6011ce5cd004149fe93e7ad6145c5077cf710`. Este relatório e o da issue #189 só documentam; não mudam comportamento.

Status: **aguarda operador**. Sem deploy manual. O aceite operacional em produção (unidades, saúde, integridade e o preview visual) fica para depois do PR final da missão.

## O que a missão entrega

- No Radar, a ideia com papel cria ou abre um rascunho na Oficina pela rota que já existia, `POST /teses/nova`, com papel, emissor quando conhecido e origem gravada. Reenvio, inclusive depois de editar, abre o mesmo rascunho.
- Na ficha `/empresas/{ticker}`, o mesmo caminho com `origem_tipo=empresa`.
- A ideia sem papel não oferece o botão. O fluxo antigo `POST /radar/{id}/triagem` (`promover` → `promovido`) continua.
- Na citação, o hash livre virou escolha entre documentos já guardados em `teses/artefatos`. O campo avançado nasce recolhido. Trecho que não está no documento fica `nao_encontrada`. Documento inexistente ou adulterado responde 400 e não grava versão.
- A página da tese mostra os temas econômicos da empresa, com link para o Explorador.
- O rascunho nasce incompleto: as cinco etapas continuam valendo. Na demonstração abaixo a etapa 1 fica verde porque o script grava uma citação conferida; as etapas 2 a 5 seguem em aberto.

## Limites que esta revisão não violou

Conferido com `git diff de4b1da` (base da missão) e de novo nesta revisão:

- `src/investir/web/app.py` (`Guarda` e a lista de POSTs) não foi alterado.
- `deploy/investir-web.service` (`ReadWritePaths`) não foi alterado.
- `src/investir/teses/evidencia.py`: `verificar`, `conferir_citacao`, `localizar`, `texto_do_artefato` e `guardar` não foram alterados nem afrouxados. A conferência do trecho literal continua a mesma.
- `src/investir/teses/leitor_cartas.py` e o registro na memória (`src/investir/teses/servico.py`) não foram alterados. Os testes do leitor passaram na suíte focada e na completa.
- O menu em `src/investir/web/paginas.py` mantém Catalisadores e Laboratório. Nenhum modelo novo de tese foi criado.
- O painel não ganhou chamada de modelo, botão de debate, download de URL, upload de arquivo nem escrita em `investir.sqlite`.

## Achados da revisão e correções

Corrigido nesta parte, com teste de regressão:

- Arquivo que não é SQLite levanta `sqlite3.DatabaseError` já na abertura, e esse tipo não é subclasse de `OperationalError`. `GET /empresas`, `GET /empresas/{ticker}` e a leitura de temas e de identidade respondiam 500. `terminal.banco._abrir_ro`, `web.terminal._ro` e `evidencia._ro` / `_q1` tratam o tipo exato `DatabaseError` como fonte ausente e fecham a conexão. `ProgrammingError` continua subindo.
- JSON ilegível em `itens.tickers` ou `itens.payload` derrubava o feed do Radar e `POST /teses/nova`. `radar.base.linha` devolve lista ou objeto vazio.
- JSON ilegível em `nos.tickers`, slug de tema fora de `^[a-z0-9-]{1,80}$` e `saltos` que não é inteiro. A ficha e a tese escapam os campos com `e()` e `html_tema` só cria link quando a URL é `/explorador/tema/{slug}` seguro.
- Citação com URL `javascript:` virava `href`. O link só sai quando a URL é `http` ou `https`. No seletor, esquema que não é http(s) aparece como «Documento guardado (sem endereço)». Tipo de artefato fora de `[a-z0-9]{1,12}` vira `txt`.
- Link de origem também recusa espaço, `:`, `@` e barra invertida, além de `//`.
- Payload ilegível num evento da memória, com a cadeia ainda íntegra, derrubava `GET /radar/ideia/{id}`. `jogo.eventos_memoria` ignora o evento.
- JSON ilegível em fundamentos deixava de ser exceção dentro da leitura da premissa e passa a contar como sem dado. Isso está em `Dados._fundamentos`, fora de `verificar`.
- O bloco da Oficina no Radar ganhou `max-width: 100%`, quebra de linha e botão com `white-space: normal` para caber em 390px (`src/investir/web/static/radar.css`).

Já estava certo em t1/t2 e foi reexecutado: idempotência com `BEGIN IMMEDIATE` (inclusive o teste de dois processos), origem preservada depois de `POST /teses/{id}/salvar`, 403 sem JWT Access, 405 com `Sec-Fetch-Site: cross-site`, 400 sem versão nova para documento inexistente, inválido ou adulterado, `<details>` recolhido, path traversal bloqueado pelo sha de 64 hex, trecho literal conferido, rascunho manual continua podendo repetir (`O.criar` e dois `POST /teses/nova` sem `origem_tipo`), GET fecha as conexões e não cria `$INVESTIR_HOME` nem `teses/artefatos`.

## Controles negativos

Todos passaram em `uv run pytest -q tests/test_teses.py tests/test_radar.py tests/test_web.py tests/test_leitor_cartas.py` (250 passed, 1 warning, 69,22 s), na árvore `43e6011`:

- 403 sem token Access: `test_teses_nova_por_origem_exige_access_e_mesma_origem` e `test_teses_salvar_com_artefato_exige_access_mesma_origem_e_nao_cria_pasta_artefatos`.
- 405 com `Sec-Fetch-Site` ausente ou `cross-site`, e também com `Origin: null` e `Origin: https://evil.example` sem esse cabeçalho: `test_teses_nova_e_salvar_recusam_origin_nulo_e_externo`. `Origin: http://testserver` segue 303.
- 400 para documento inexistente, hash inválido, path traversal e arquivo adulterado, sem versão nova: `test_oficina_salvar_recusa_documento_inexistente_invalido_ou_adulterado`.
- Ideia sem papel não mostra o botão e o POST responde 400: `test_radar_ideia_cria_rascunho_na_oficina_sem_duplicar_e_preserva_triagem`. JSON de tickers quebrado também responde 400, e a página da ideia continua 200 sem HTML cru: `test_json_ilegivel_e_bancos_corrompidos_nao_derrubam_painel`.
- Reenvio sem duplicar, inclusive depois de editar, no Radar e na empresa: os dois testes de rascunho citados acima.
- GET de `/radar/ideia/{id}`, `/empresas/{ticker}`, `/teses/{id}` e `/teses/{id}/editar` com `$INVESTIR_HOME` ausente não cria o diretório: `test_novos_fluxos_oficina_fecham_conexoes_e_get_nao_cria_home`.
- `terminal.sqlite`, `radar.sqlite` e `pesquisa.sqlite` substituídos por `nao e sqlite`, mais `<sha>.json` malformado, não respondem 500 nas rotas da Oficina. O reenvio da ficha continua no mesmo rascunho.

## Comandos

Na raiz do repositório, depois do commit `43e6011ce5cd004149fe93e7ad6145c5077cf710`:

```text
uv run pytest -q tests/test_teses.py tests/test_radar.py tests/test_web.py tests/test_leitor_cartas.py
250 passed, 1 warning in 69.22s

uv run pytest -q
953 passed, 1 skipped, 1 warning in 462.06s (0:07:42)

git diff --check
limpo (exit 0)

python3 scripts/checar_pr.py --base origin/main
git diff --check: ok
Segredos/dados locais: 732 arquivos; 0 ocorrências.

uv run python docs/evidencias/issue-162/gerar_demo.py
/radar/ideia/1 -> html/radar-ideia-com-papel.html
/radar/ideia/2 -> html/radar-ideia-sem-papel.html
/empresas/WEGE3 -> html/empresas-WEGE3.html
/teses/1 -> html/teses-1.html
/teses/1-editar -> html/teses-1-editar.html
demonstração offline gerada sem navegador, sem rede e sem patrimônio real
```

O aviso único da suíte é a depreciação do `httpx` no `TestClient` do Starlette.

### Atualização pós-merge com `main` (`c129b3e`)

No commit de merge `0230d0f`, a branch `mission/162` incorporou os três commits de `origin/main` (`9108a30`, `7cc27d2`, `c129b3e`), resolvendo o conflito em `tests/test_web.py` com preservação integral tanto do teste de regressão `#174` (`test_ficha_pesquisa_compatibilidade_pacotes_2027_fallback_e_legado`) quanto dos 7 testes da Oficina M6. Além disso, `docs/evidencias/issue-162/gerar_demo.py` foi ajustado para carregar `exemplos/painel/demo.py` diretamente via `importlib.util` após `#177` alterar a assinatura da fixture `terminal_demo`, e a demonstração offline foi regenerada e verificada.

Verificação completa pós-merge (usuário sem privilégio `agente`):

```text
uv run --frozen pytest -n auto --maxprocesses=4 -q tests/test_web.py tests/test_teses.py tests/test_radar.py tests/test_leitor_cartas.py
251 passed, 4 warnings in 25.42s

uv run --frozen pytest -n auto --maxprocesses=4 -q
1005 passed, 1 skipped, 4 warnings in 81.34s (0:01:21)

uv run pytest -q
1005 passed, 1 skipped, 1 warning in 189.39s (0:03:09)

uv run python docs/evidencias/issue-162/gerar_demo.py
/radar/ideia/1 -> html/radar-ideia-com-papel.html (4402 bytes)
/radar/ideia/2 -> html/radar-ideia-sem-papel.html (3543 bytes)
/empresas/WEGE3 -> html/empresas-WEGE3.html (6769 bytes)
/teses/1 -> html/teses-1.html (6051 bytes)
/teses/1/editar -> html/teses-1-editar.html (13667 bytes)
demonstração offline gerada sem navegador, sem rede e sem patrimônio real
```

## Demonstração offline

`docs/evidencias/issue-162/gerar_demo.py` segue o padrão de `docs/evidencias/issue-150/gerar_demo.py`. Cria um `$INVESTIR_HOME` temporário, executa `exemplos/painel/demo.py::preparar()` (WEGE3 e o tema `gargalos-ia`), grava duas ideias fictícias e um `.txt` artificial, e pede o HTML às rotas reais com `require_auth=False`. Sem rede, sem `INVESTIR_LLM`, sem navegador.

Arquivos em `docs/evidencias/issue-162/html/`:

- `radar-ideia-com-papel.html` — `/radar/ideia/1`
- `radar-ideia-sem-papel.html` — `/radar/ideia/2`
- `empresas-WEGE3.html` — `/empresas/WEGE3`
- `teses-1.html` — `/teses/1` (origem, trecho conferido, temas)
- `teses-1-editar.html` — `/teses/1/editar` (seletor e campo avançado recolhido)

O endereço `dev@local` é o marcador do painel com autenticação desligada, o mesmo das outras demonstrações. O sha256 que aparece no `<select>` é o hash do texto artificial gerado na hora, não uma credencial. Abrir o arquivo direto no disco não carrega `/static/painel.css` nem `radar.css`; o julgamento visual é pelo preview do PR.

## Conferência visual para o dono (julgamento humano, pelo preview — computador e 390×844)

Nenhuma captura de tela em navegador headless foi executada, conforme a regra operacional de 05/12/2026. Não houve Playwright nem Chromium. A checagem daqui foi estática: o HTML gerado não tem `<script>` inline (só `<script src="/static/pwa.js" defer>`), os formulários e o `<select>` usam `width: 100%` / `max-width: 100%` em `painel.css` (quebra para uma coluna em `max-width: 760px`, que cobre 390px) e o bloco `.rd-oficina` quebra em `radar.css`. Os textos das seções novas estão em português.

No preview do PR, no computador e em 390×844:

- `/radar/ideia/{id}` com papel, HTML `html/radar-ideia-com-papel.html`: bloco «Oficina de teses», botão de criar ou abrir rascunho, link «Ver tese», botão «Virar tese» da triagem ainda no cartão. Em 390px os botões quebram dentro da largura.
- `/radar/ideia/{id}` sem papel, HTML `html/radar-ideia-sem-papel.html`: sem botão de rascunho na Oficina; a triagem continua.
- `/empresas/{ticker}`, HTML `html/empresas-WEGE3.html`: botão «Criar rascunho na Oficina» ou «Abrir rascunho na Oficina» na barra `.acoes-tese`, e o tema com link para o Explorador.
- `/teses/{id}`, HTML `html/teses-1.html`: linha Origem com link de volta (`/radar/ideia/{id}` ou `/empresas/{ticker}`), bloco «Temas econômicos», pilula «Trecho conferido».
- `/teses/{id}/editar`, HTML `html/teses-1-editar.html`: `<select>` «Documento guardado» com endereço, tipo e tamanho, sem estourar o fieldset; `<details class="campo-avancado largo">` fechado até o clique.

## Fora deste recorte

- Botão de debate e qualquer chamada de modelo (M4, à espera de autorização).
- Download de URL digitada ou upload de arquivo pelo painel.
- Registrar decisão ou operação de patrimônio pelo painel.
- Promoção automática de tese para a v2.
- Deploy manual e merge para a `main`. O PR desta parte entra em `mission/162`.

## Riscos

- `mesma_origem` (`src/investir/web/radar.py`) aceita `Sec-Fetch-Site: same-origin` e, nesse caso, não consulta o `Origin`. Um cliente que consiga enviar esse cabeçalho junto com `Origin: null` passa. O navegador não deixa outra página forjar `Sec-Fetch-Site`. O caminho sem esse cabeçalho recusa `Origin: null` e origem externa. `Guarda` e `mesma_origem` ficaram como estão.
- `POST` de salvar ainda passa por `oficina.raiz()`, que cria `teses/artefatos` se a pasta não existir. Os GET da missão não criam. Não mexi em `raiz()` porque a escrita da Oficina já dependia disso.
- A URL digitada na citação continua gravada como texto. Só `http`/`https` vira link. Apertar o modelo `Citacao.url` ficaria fora do recorte e poderia esbarrar em rascunhos já gravados.
- Após o merge `0230d0f`, a branch incorpora `origin/main` (`c129b3e`); o diff contra `origin/main` contém apenas os arquivos da missão #162.
