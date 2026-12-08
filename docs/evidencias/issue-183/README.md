# Evidências — Issue #183 (M6 / #162 · parte t2)

Escopo: frente B do recorte sem modelo da M6 na Oficina de teses — substituir o campo livre de `sha256 do documento` no formulário de citação (`/teses/{id}/editar`) por um seletor (`<select>`) dos documentos já guardados em `$INVESTIR_HOME/teses/artefatos`, exibindo endereço, tipo e tamanho com o hash no atributo `value`, mantendo um bloco avançado recolhido (`<details>`) para colar o hash manualmente e recusando documento inexistente, inválido ou adulterado no `POST /teses/{id}/salvar`, sem alterar `teses/evidencia.py::verificar`, `conferir_citacao`, `localizar`, `texto_do_artefato` ou `guardar`.

## Ambiente de teste

- Container Linux descartável sem privilégio (`agente`), sem acesso à rede real nem a bases/serviços de produção.
- Todos os documentos guardados (`pdf`/`html`/`txt`), bancos SQLite e tokens Access nos testes são 100% artificiais em diretórios temporários (`tmp_path`).
- Nenhum navegador (Playwright/Chromium) foi aberto nem captura de tela gerada (julgamento visual reservado ao preview do mantenedor).

## Comandos executados e resultados

1. Suíte focada:
   ```bash
   uv run pytest -q tests/test_teses.py tests/test_web.py tests/test_radar.py tests/test_leitor_cartas.py
   ```
   Resultado: `244 passed, 1 warning in 81.50s`.

2. Suíte completa:
   ```bash
   uv run pytest -q
   ```
   Resultado: `947 passed, 1 skipped, 1 warning in 638.05s`.

3. Verificações de diff e segredos/dados locais:
   ```bash
   git diff --check
   python3 scripts/checar_pr.py --base origin/main
   python3 scripts/checar_pr.py --base origin/mission/162
   ```
   Resultado: `git diff --check: ok` e `0 ocorrências` em ambos os alvos (reexecutado após gravar este arquivo).

## Cobertura funcional e controles negativos verificados

- **Leitura segura de artefatos (`src/investir/teses/evidencia.py`)**:
  - `listar_artefatos(raiz=None)` lê apenas `<sha>.json` com nome exatamente de 64 hexadecimais minúsculos cujo `meta["sha256"] == sha` e com `<sha>.txt.extraido` presente, ignorando JSON corrompido, nomes inválidos e metadados órfãos sem levantar exceção, devolvendo lista ordenada dos mais recentes primeiro com desempate determinístico por `url`/`sha256`.
  - `verificar_artefato_guardado(sha, raiz=None)` valida `^[a-f0-9]{64}$` antes de tocar o disco (bloqueando path traversal e hashes inválidos), retorna `None` quando o diretório ou artefato não existe, valida integridade via `texto_do_artefato(sha, pasta)` (propagando `ValueError` em caso de adulteração) e retorna os metadados do `<sha>.json` quando presentes.
  - Nenhum dos helpers cria `$INVESTIR_HOME` ou `teses/artefatos` (`tests/test_teses.py::test_listar_e_verificar_artefatos_guardados_somente_leitura`).
- **Seletor, campo avançado recolhido e conferência de trecho (`src/investir/web/teses.py`, `src/investir/web/static/painel.css`)**:
  - `GET /teses/{id}/editar` exibe `<select name="c{i}_artefato_sha256">` com endereço (ou rótulo legível `"Documento guardado (sem endereço)"` quando `url` é `None`), tipo (`PDF`/`HTML`/`TXT`) e tamanho (`B`/`KB`/`MB`), mantendo o `sha256` apenas no `value`; preserva opção selecionada marcada como ausente quando uma citação já salva aponta para artefato fora da lista atual; renderiza `<details class="campo-avancado largo">` recolhido por padrão (sem `open`).
  - `dados_do_form()` combina `c{i}_artefato_sha256_manual` e `c{i}_artefato_sha256` (normalizando `.strip().lower()`, com precedência do campo manual quando preenchido), inclui ambos os campos nos critérios de linha não vazia e preenche `url` automaticamente a partir do `<sha>.json` quando `c{i}_url` fica em branco e a URL é `http://`/`https://` válida (rejeitando esquemas inseguros como `javascript:`).
  - Citações criadas pelo `<select>` ou pelo campo avançado são conferidas em `GET /teses/{id}` como `Trecho conferido` quando o trecho literal bate e `Trecho não encontrado` quando diverge (`tests/test_teses.py::test_oficina_seletor_documento_guardado_e_conferencia_trecho`).
- **Controles negativos no salvamento e segurança (`POST /teses/{id}/salvar`)**:
  - Recusa com HTTP `400` sem gravar nova versão em `teses.sqlite` para: `sha256` de 64 hex inexistente no disco (via `<select>` ou campo manual), hash inválido / path traversal, artefato adulterado no disco e linha preenchida apenas com hash; reexibe o formulário preenchido mantendo `<details open>` somente quando houve entrada no campo manual (`tests/test_teses.py::test_oficina_salvar_recusa_documento_inexistente_invalido_ou_adulterado`).
  - Citação sem documento (`artefato_sha256` vazio) segue permitida como rascunho incompleto (`Documento não baixado`).
  - `POST /teses/{id}/salvar` continua exigindo token Access (`403`) e mesma origem (`405`), e `GET /teses/{id}/editar` não cria `$INVESTIR_HOME` nem `teses/artefatos` quando ausentes (`tests/test_web.py::test_teses_salvar_com_artefato_exige_access_mesma_origem_e_nao_cria_pasta_artefatos`, `tests/test_web.py::test_novos_fluxos_oficina_fecham_conexoes_e_get_nao_cria_home`).
- **Fronteiras preservadas**:
  - Permanecem intocados: `teses/evidencia.py::verificar`, `conferir_citacao`, `localizar`, `texto_do_artefato`, `guardar`, `src/investir/web/app.py`, `deploy/investir-web.service` e `src/investir/teses/leitor_cartas.py`.

## Limitações e aceite operacional

- Aceite local com fixtures artificiais não substitui aceite operacional na VPS (aguarda revisão independente da parte t3 da missão #162, preview visual pelo mantenedor em desktop e 390px e deploy pelo atualizador automático).
