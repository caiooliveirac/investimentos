# Missão #82 (M2) — Evidências da revisão independente e pendências de produção

**Status em ambiente descartável (dados artificiais, HTTP simulado):** aprovado após revisão adversarial independente (issue #97).

**Status em produção (critério 4):** **PENDENTE em produção** — nenhuma evidência artificial abaixo comprova aceite operacional na VPS.

## 1. O que foi verificado (critérios 1–3)

- **Contato SEC e 13F (`t1`, #84):** varredura de todos os clientes `httpx` e URLs `sec.gov` em `src/`. Somente `INVESTIR_SEC_UA` é aceito (`sec_user_agent` de `radar.json` é ignorado); redirecionamentos para e a partir de `sec.gov` são checados a cada salto sem enviar contato a terceiros; cadência mínima de 0,25 s com `flock` em `INVESTIR_HOME` (aberto só para leitura). Os cinco casos do 13F (contato inválido não vazio, erro HTTP, menos de dois relatórios, item novo e dois relatórios válidos sem movimento) têm estados distintos em `coletas`, `/radar` e `/saude/detalhe`; CUSIP não vira ticker nem CIK; limitação de emendas (`13F-HR/A` fora da comparação) visível na seção de gestores, em `Fontes` e na saúde.
- **Revalidação e versionamento CDA (`t2`, #89):** verificado sobre PRs #59/#60 (`0829c5e`, `463bd61`) sem duplicar consertos. Cobertura de parcial→completa, republicação após sigilo sem troca de gestoras, alteração de conteúdo com o mesmo tamanho (via validadores HTTP e GET incondicional periódico por SHA-256), repetição idempotente sem duplicação, sigilo ≠ venda, datas/versão do extrato em Radar/convicção/triagem/MCP, rótulo explícito de extrato reconstruído (não point-in-time), placar CDA sem crédito anterior à coleta e migração segura em bases antigas.
- **Carga automática do terminal e deploy (`t3`, #90):** segunda carga preserva SIC, setor e porte sem regressão e não reconsulta SIC válido; resposta vazia/anômala e SEC indisponível preservam a última base válida; EUA sem contato é bloqueio (`bloqueada`), não sucesso; sementes versionadas (`autor=semente:<arquivo>.json`) não sobrescrevem revisões humanas nem contaminam o cache vivo (`recorte/%`); setor BR prioriza `mercado.sqlite` (Fundamentus) e explicita incerteza no fallback CVM; porte EUA por frames marcado descritivo (não point-in-time); falsificadores agendados sem rede; units novas (`investir-terminal-carga`, `investir-terminal-falsificadores`) endurecidas, listadas e habilitadas em `deploy/investir-atualizar.sh`; `investir-terminal.service` e `investir-web.service` sem permissão nova; `bash -n deploy/investir-atualizar.sh` aprovado.

## 2. Defeitos encontrados e corrigidos na revisão (#97)

Todos os defeitos abaixo foram reproduzidos antes da correção por testes de regressão que falhavam e passaram após correção cirúrgica:

1. **Itens vinculados a tese (`radar_vincular`) apagados/sobrescritos na revalidação CDA ou triagem** (`src/investir/radar/base.py`, `src/investir/radar/coletor.py`, `src/investir/web/radar.py`): `radar_vincular` mantém `estado='novo'` e `triado_em=NULL` gravando `tese_id` e linha em `acoes`; `refazer_novos` e `rodar_cda` agora protegem também `tese_id IS NOT NULL` e qualquer item referenciado em `acoes`, e a tela exibe o aviso de sinal preservado.
2. **Carga BR recusava o cadastro inteiro da CVM se houvesse registro sem CNPJ** (`src/investir/terminal/universo.py`): `linhas_br` exigia `CNPJ_CIA` não vazio em todas as linhas de `cad_cia_aberta.csv` (inclusive `CANCELADA` e estrangeiras/BDR) e não bloqueava chave vazia em `por_cnpj`. Agora tolera registros sem CNPJ no cadastro mantendo rejeição de cadastro vazio/malformado ou sem ativos com CNPJ, e nunca casa `CNPJ_Companhia` vazio no FCA.
3. **Checagem agendada de falsificadores falhava com `ValueError` em `gestora:peso`** (`src/investir/terminal/falsificadores.py`): `Dados.ler` devolve competência `AAAAMM` (CDA) ou `AAAA-MM`, que quebrava `date.fromisoformat()` e abortava a transação inteira. Adicionado `_data_leitura()` aceitando `AAAA-MM-DD`, `AAAA-MM` e `AAAAMM` e tratando datas inválidas como ausência de dado.
4. **Consolidação 13F tratava erro + sem comparáveis (zero sucessos) como `parcial` com saída 0** (`src/investir/radar/coletor.py`): `_consolidar` agora marca `erro` (e `investir-radar 13f` sai com código `1`) quando nenhum gestor teve comparação válida e ao menos um teve erro.
5. **Detecção de reflexo do contato SEC sensível a caixa/escape** (`src/investir/sec_contato.py`): `_reflete_contato` e a verificação de URL agora comparam em minúsculas e após `unquote`, bloqueando reflexo em caixa alterada ou URL-encoded.
6. **Detalhe de item legado de qualidade exibia `vNone · extração None`** (`src/investir/web/radar.py`): `_dados_cda` agora exibe `versão legada` e `não registrada` quando `versao`/`extraido_em` são nulos.

Adicionalmente, foi incluído teste de permissões no disco (`tests/test_deploy.py`) confirmando na prática que `carga` escreve apenas em `pesquisa/` e `terminal/` e `falsificadores` apenas em `terminal/`, com `INVESTIR_HOME` e demais diretórios somente leitura.

## 3. Testes executados

| Verificação | Comando | Resultado | Log |
| --- | --- | --- | --- |
| Sintaxe deploy | `bash -n deploy/investir-atualizar.sh` | **OK** (saída 0) | — |
| Suíte focada M2 | `uv run pytest -q tests/test_radar.py tests/test_triagem.py tests/test_pesquisa.py tests/test_terminal_descoberta.py tests/test_deploy.py tests/test_terminal.py` | **271 passed**, 1 warning (86,59 s) | [`../issue-97/testes-focados.txt`](../issue-97/testes-focados.txt) |
| Suíte completa | `uv run pytest -q` | **482 passed**, 1 warning (163,37 s) | [`../issue-97/testes-completos.txt`](../issue-97/testes-completos.txt) |

O único aviso é a depreciação preexistente de `httpx` no `TestClient` da Starlette.

## 4. Demonstração em ambiente descartável (dados artificiais)

Executada em `INVESTIR_HOME` temporário com HTTP simulado e painel local (`127.0.0.1`), capturas em Chromium headless sem GPU (renderização por software). Script reproduzível: [`../issue-97/demonstrar_m2.py`](../issue-97/demonstrar_m2.py) e resumo em [`../issue-97/resumo-demo.json`](../issue-97/resumo-demo.json).

- **Radar padrão — seção de gestores com 13F (item novo, sem novidades e sem comparáveis) e pauta CDA reconstruída:**
  ![Radar padrão com 13F e CDA reconstruída](../issue-97/radar-13f-com-novidades.png)
- **Radar padrão — caso sem contato SEC válido (contato inválido não vazio, 0 requisições, valor não vazado):**
  ![Radar padrão sem contato SEC](../issue-97/radar-13f-sem-contato.png)
- **Radar padrão — caso sem novidades (dois 13F-HR válidos comparados sem movimento novo):**
  ![Radar padrão 13F sem novidades](../issue-97/radar-13f-sem-novidades.png)
- **Saúde operacional por fonte (`/saude/detalhe` e [`saude.json`](../issue-97/saude.json)):**
  ![Saúde operacional por fonte](../issue-97/saude-por-fonte.png)
- **Research Desk — contagem e cobertura do universo após duas rodadas de carga e checagem de falsificadores:**
  ![Contagem e cobertura do universo no Research Desk](../issue-97/desk-universo.png)
- **Saídas das duas rodadas da carga do terminal (dados artificiais):**
  - Rodada 1 ([`carga-rodada-1.json`](../issue-97/carga-rodada-1.json)): `status=ok`, BR 3/3 (1 setor incerto CVM), EUA 5/5 (SIC 5/5, setor 5/5, porte descritivo 5/5), 10 chamadas HTTP simuladas (5 `/submissions/`), 1 aresta semente inserida.
  - Rodada 2 ([`carga-rodada-2.json`](../issue-97/carga-rodada-2.json)): `status=ok`, índices SEC/FCA renovados, **0 chamadas `/submissions/`** (SIC não reconsultado), cobertura preservada sem regressão, aresta semente preservada (`preservadas=1`).
  - Contagem final ([`contagem.json`](../issue-97/contagem.json)) e checagem agendada de falsificadores ([`falsificadores.json`](../issue-97/falsificadores.json)): `checados=1`, `cumpriram=1`, zero rede.

Evidências individuais das partes anteriores permanecem em [`t1/`](t1/), [`t2/`](t2/) e [`t3/`](t3/).

## 5. Lista de conferência do operador — Critério 4 (**PENDENTE em produção**)

Todos os itens abaixo estão **PENDENTE em produção** e devem ser conferidos pelo operador na VPS após integração na `main` e atualização automática por `deploy/investir-atualizar.sh` (sem registrar segredos, e-mail real ou dados pessoais em evidências):

- [ ] **PENDENTE em produção — Contato SEC presente e em formato aceito:** confirmar presença de `INVESTIR_SEC_UA` em `/etc/investir/radar.env` (`root:investir 640`) em formato válido (`identificação + e-mail`), **sem revelar o valor** em logs, telas ou evidências.
- [ ] **PENDENTE em produção — Acesso autorizado à SEC:** confirmar êxito das requisições autenticadas pelo contato privado (sem HTTP 403/bloqueio de User-Agent) nas rotinas que consultam EDGAR.
- [ ] **PENDENTE em produção — Coleta de X desligada e status por fonte:** confirmar fonte `X` em estado `Desabilitado`/`Desabilitada` (salvo autorização explícita própria) e conferir tentativa × último sucesso de cada fonte em `/saude/detalhe` e `/radar`.
- [ ] **PENDENTE em produção — 13F real (dois relatórios comparáveis e tela):** confirmar ao menos duas divulgações `13F-HR` originais comparáveis de um gestor real e a respectiva renderização na seção `Gestores · SEC 13F` de `/radar` (ou ausência explícita de movimentos novos após comprovar os dois relatórios).
- [ ] **PENDENTE em produção — CDA do último mês elegível e cobertura por gestora:** confirmar competência elegível mais recente, versão/datas/SHA-256 do extrato em `coletas`/`cda_extratos` e cobertura por gestora (posições abertas e fundos em sigilo), sem rotular extrato reconstruído como point-in-time.
- [ ] **PENDENTE em produção — Universo BR e EUA em duas rodadas programadas:** confirmar universo não vazio nos dois países em duas execuções agendadas de `investir-terminal-carga.timer`, com contagem e cobertura SIC/setor/porte datadas (sem exigir contagem fixa; ausência de EUA por falta de contato é bloqueio, não sucesso; segunda rodada sem regressão de SIC/setor).
- [ ] **PENDENTE em produção — Amostra conferida com origem publicada:** conferir amostra de emissores BR e EUA contra a origem publicada (URL + SHA-256 dos artefatos CVM/FCA e SEC, setor Fundamentus/CVM e SIC).
- [ ] **PENDENTE em produção — Evidência da checagem agendada de falsificadores:** confirmar execução de `investir-terminal-falsificadores.timer` (registro datado em `carga_rodadas`/`falsificadores_checagens` e resumo no Research Desk, sem rede).
- [ ] **PENDENTE em produção — Deploy automático e units na VPS:** confirmar convergência de `deploy/investir-atualizar.sh`, `systemd-analyze verify` nas units `investir-*.{service,timer,path}` e preservação das permissões de `investir-terminal.service` e `investir-web.service`.

## 6. Integração com a `main` (`a0f47ea`, gestoras/teses/catalisadores #58 e casas de análise #3)

O PR de publicação conflitou com a `main`. O merge foi resolvido preservando as duas linhas
(saída da suíte completa em [`testes-apos-merge-main.txt`](testes-apos-merge-main.txt): 588 aprovados, 1 pulado):

| Arquivo | Resolução |
|---|---|
| `deploy/investir-atualizar.sh` | `UNITS`, `DIRS` e `enable` com as units da carga/falsificadores do terminal (M2) **e** as seis units de gestoras (`main`). |
| `src/investir/radar/coletor.py` (feeds) | Hosts fora da SEC: robots.txt e User-Agent de coleta da `main`. Hosts SEC: política única de contato da M2 (sem contato válido, zero requisição, nem ao robots.txt). Toda requisição passa por `sec_contato.get`. |
| `src/investir/radar/coletor.py` (histórico) | Janela de meses da `main` (o penúltimo mês pode estar incompleto), cada ZIP baixado pela revalidação da M2 e só publicado no cache depois de validado. |
| `src/investir/radar/dossie.py`, `web/radar.py`, `radar.css` | Seção **Gestores · SEC 13F** e texto de defasagem (M2) junto da faixa de vozes, casas de análise e link do ranking (`main`). |
| `src/investir/terminal/evidencia.py` | `registrar` aceita `gravacoes` (sementes offline, M2) e `cache_oficina` (triagem de teses, `main`). |
| `docs/radar-fontes.md` | Seção de republicações da CDA mantida antes da seção 5 renumerada pela `main`. |

Cruzamento sem conflito textual corrigido: `investir-gestoras catalisadores coletar --sec` (vindo da `main`) lia
`INVESTIR_SEC_UA` cru e só checava se era não vazio. Agora usa `sec_contato.contato()`: ausência, formato inválido ou
valor de exemplo retornam bloqueio com motivo fixo, sem abrir cliente HTTP (teste
`test_cli_coletar_sec_sem_contato_valido_nao_requisita`).

Pendências adicionais para o operador, **PENDENTE em produção**:

- [ ] `investir-gestoras-catalisadores.service` lê `/etc/investir/gestoras.env`, não `/etc/investir/radar.env`. Enquanto o
  contato SEC não estiver disponível para essa unit, a etapa SEC dos catalisadores fica bloqueada por configuração
  (não é sucesso). A unit não foi alterada neste merge.
- [ ] Conferir que as units de gestoras e as do terminal convivem após a atualização automática (`UNITS` contém as duas famílias).
