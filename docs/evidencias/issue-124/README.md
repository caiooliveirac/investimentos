# Evidências — Issue #124 (parte t1 da missão #115)

Branch de trabalho: `agente/124-expandir-adaptadores-datas-en-pt-carga-m` (base `b98f4f1`, destino `mission/115`).
Escopo: expansão dos adaptadores de ingestão de fontes de gestoras, suporte a datas EN/PT, carga modular `catalogo/*.json`, ampliação de `apelidos.json` e atualização das assertions de contagem dos testes — 100% offline, sem acesso à rede real ou a produção.

## 1. Resumo das alterações verificadas

- **Modelo, registro modular e trechos (`modelo.py`, `registro.py`, `radar/trechos.py`):**
  - `TipoAdaptador` inclui `"sitemap_xml"`.
  - Validador `Fonte._regras` compila e valida com `re.compile` os parâmetros regex (`excluir_url`, `padrao_link`, `padrao_titulo`, `excluir_titulo`, `padrao_pdf`, `padrao_sitemap` e valores de `filtro`), além de validar `metodo` (`GET`/`POST`) e `corpo_json` (`dict`/`list`), sem afrouxar guardas de permissão ou retenção.
  - `CHAVES_PARAMETROS_BLOQUEADAS_AJUSTE` bloqueia também `"metodo"`, `"corpo_json"` e `"base_url"` em ajustes de overlay.
  - `registro.carregar_versionado()` lê `registro.json` e mescla em ordem alfabética eventuais fragmentos em `src/investir/gestoras/fontes/catalogo/*.json`, validando o `Registro` consolidado (unicidade global de `slug` e `fonte.id`).
  - `radar/trechos.py:nomes_gestoras()` passa a consultar `registro.carregar_versionado()`.
- **Adaptadores e ingestão (`adaptadores.py`, `ingestao.py`):**
  - `_navegar` suporta índices inteiros em listas (ex.: `files.0.url`).
  - Novo adaptador `SitemapXML` (`"sitemap_xml"`, apenas `xml.etree.ElementTree`/`gzip` stdlib) com `<urlset>`, `<sitemapindex>`, `padrao_link`, `excluir_url`, `padrao_sitemap`, `max_sitemaps` (padrão 5), `<lastmod>` como `data_api` e 2ª etapa `extrair_pdf_da_pagina`.
  - `ListaHTML` estendido com `padrao_titulo`, `excluir_titulo`, `base_url` e 2ª etapa `extrair_pdf_da_pagina` (`padrao_pdf`, `fallback_html`, `max_itens_detalhe` com teto seguro `TETO_MAX_ITENS_DETALHE = 50`), usando o mesmo `obter` com `_host_publico`, `robots.txt` e `LimitadorHost`.
  - `JsonIndice` (`formato="generico"`) estendido com `script_id` (ex.: `"__NEXT_DATA__"`), `paginacao` (`pagina`/`offset`), `sublista`, `filtro` (`dict[str, str]` via `_navegar`), `padrao_link`, `excluir_url`, `padrao_titulo`, `excluir_titulo` e `campo_texto_inline`.
  - `ingestao.indexar:_obter` suporta `metodo="POST"` + `corpo_json` para `json_indice` via `_baixar_com_retries`, preservando `_host_publico`, `robots.txt`, `LimitadorHost` e bloqueio de POST redirecionado entre hosts.
  - `WPPosts` estendido com `padrao_titulo`, `excluir_titulo` e `campo_pdf`; `WPMedia` com `padrao_titulo` e `excluir_titulo`; `RSS` com `excluir_url`, `excluir_titulo` e `extrair_pdf` (enclosure ou HTML com `fallback_html`).
- **Datas EN/PT (`datas.py`):**
  - Novos formatos suportados: `Q[1-4] AAAA/AA`, `1st/2nd/3rd/4th Quarter AAAA`, `First/Second/Third/Fourth Quarter AAAA`, `AAAA <ord> Quarter`, `H[12] AAAA` com espaço ou separador, `First/Second Half AAAA`, `Mid-Year AAAA` (30/06), `Year-End AAAA` (31/12), `Month DD, AAAA`, `DD Month AAAA`, `Annual/Shareholder/Investor Letter AAAA` e `AAAA Annual/Shareholder/Investor Letter` (31/12), além de `SINCE INCEPTION`/`INCEPTION DATE` em `_INICIO_FUNDO_RE`.
  - Preservadas integralmente as regras PT-BR, a proibição de `/wp-content/uploads/AAAA/MM/` e `/media/AAAA/MM/` e a rejeição de datas futuras.
- **Apelidos (`apelidos.json`, `entidades.py`):**
  - Mantidas integralmente todas as 85 entradas originais e adicionadas 126 novas empresas (66 B3 + 60 internacionais), totalizando 211 entidades.
  - 0 colisões com `STOPWORDS_NOME`, 0 IDs/tickers/apelidos duplicados entre entidades distintas; proteção de maiúscula adicionada em `_PALAVRAS_COMUNS_MAIUSCULA` (`TENDA`, `MOVIDA`, `MILLS`, `VALID`, `MOTIVA`, `FICO`, `INTEL`, `ADOBE`, `HERMES`) para evitar falsos positivos em minúsculas.

## 2. Comandos executados e resultados

1. **Testes focados (offline, com `httpx.MockTransport` e fixtures artificiais):**
   ```bash
   uv run pytest -q tests/test_adaptadores_expandidos.py tests/test_gestoras_fontes.py tests/test_gestoras_cobertura.py tests/test_gestoras_teses.py tests/test_radar_trechos.py
   ```
   Resultado: `129 passed, 1 warning in 29.69s`.

2. **Suíte completa (offline):**
   ```bash
   uv run pytest -q
   ```
   Resultado: `759 passed, 1 skipped, 1 warning in 460.39s (0:07:40)` (o único skip é o smoke de rede opt-in `tests/test_gestoras_smoke.py`).

3. **Validação do registro versionado via CLI:**
   ```bash
   uv run investir-gestoras fontes validar
   ```
   Resultado:
   ```json
   {
     "ok": true,
     "gestoras": 32,
     "fontes": 28,
     "ativas": 26,
     "sem_arquivo": 4,
     "registro_sha": "65235894d9f52ae651776910c03117b98619462375238418dbd4027937a97053",
     "versionado_sha": "65235894d9f52ae651776910c03117b98619462375238418dbd4027937a97053",
     "overlay_erros": []
   }
   ```

4. **Auditoria de integridade de `apelidos.json`:**
   - 85 entradas originais preservadas sem alteração de ID ou ticker.
   - 211 entidades totais carregadas em `entidades.dicionario`.
   - 0 ocorrências em `STOPWORDS_NOME`, 0 tickers duplicados, 0 apelidos normalizados duplicados, 0 falsos positivos em texto minúsculo de controle negativo.

5. **Guardas de PR e higiene de diff:**
   ```bash
   git diff --check
   python3 scripts/checar_pr.py --base origin/main
   python3 scripts/checar_pr.py --base origin/mission/115
   ```
   Resultado: `git diff --check: ok` e `Segredos/dados locais: 0 ocorrências`.

## 3. Controles negativos comprovados

- `SitemapXML` e `ListaHTML` na 2ª etapa (`extrair_pdf_da_pagina=True`) bloqueiam caminhos vetados em `robots.txt` (`bloqueado_robots`) sem disparar GET à URL vetada, e bloqueiam host loopback `127.0.0.1` (`bloqueado_acesso`).
- `JsonIndice` com `metodo="POST"` não envia POST quando `robots.txt` veta o caminho (`bloqueado_robots`) e bloqueia redirecionamento de POST para outro host (`bloqueado_acesso`).
- `ListaHTML` respeita teto seguro `TETO_MAX_ITENS_DETALHE = 50` mesmo com `max_itens_detalhe=999`.
- Overlay em `radar.json` rejeita ajustes em `metodo`, `corpo_json` e `base_url`.
- `registro.carregar_versionado()` rejeita com `ValidationError` fragmentos em `catalogo/*.json` com `slug` ou `fonte.id` duplicados.
- `datas.py` continua ignorando `/wp-content/uploads/AAAA/MM/`, `/media/AAAA/MM/`, datas futuras, `"Q1 25%"`, `"February 30, 2025"`, e datas `since inception`.
- `entidades.mencoes` não gera falsos positivos para palavras comuns em minúsculas (`motiva`, `fico`, `tenda`, `movida`, `mills`, `valid`, `intel`, `adobe`).

## 4. Limitações e pendências

- Todos os testes desta etapa são offline com fixtures artificiais e `httpx.MockTransport`; nenhuma coleta real de sites de gestoras nem alteração em produção foi executada aqui.
- Os fragmentos reais de novas gestoras em `catalogo/*.json`, a consolidação final em `registro.json`, a atualização de `veiculos.json` e `docs/radar-fontes.md`, e a validação ao vivo ficam sob responsabilidade das etapas t2–t6 da missão #115.
- Operação/deploy em produção permanece **aguarda operador** após revisão e integração do PR final da missão.
