# Evidências — issue #150 (t4 da missão #147): fatos, premissas, DCF reverso e lacunas na ficha da empresa

Branch de trabalho: `agente/150-exibir-fatos-premissas-dcf-reverso-e-lac` · destino: `mission/147`.

## O que foi entregue

- `src/investir/web/empresa_pesquisa.py` (novo): leitura e apresentação somente-leitura da pesquisa
  da empresa — fatos oficiais por data de publicação com fonte e link público do documento,
  estado da ingestão SEC sob demanda, pacote congelado com `hash_pacote` conferido, linha da
  última triagem (BR) e lacunas unificadas. Nenhum cálculo de mercado/DCF/WACC é refeito no HTTP.
- `src/investir/web/terminal.py`: `/empresas/{ticker}` incorpora os blocos Fatos oficiais e fontes,
  DCF reverso e taxa-base e Premissas do pacote congelado; investigações mostram também os demais
  candidatos (com links) e afirmações ligadas à empresa; lacunas do grafo + investigações + pacote +
  ingestão SEC unificadas nos 4 blocos e no bloco Lacunas; a página abre (sem 404) quando há pacote,
  fatos ou triagem, mesmo fora do grafo/radar; `/empresas` lista esses tickers.
- `src/investir/web/paginas_mercado.py`: link discreto `Ficha de pesquisa: fatos, premissas e DCF
  reverso` no cabeçalho de `/ativo/{ticker}` para ações BR, sem importar a camada de pesquisa.
- `src/investir/web/static/terminal.css`: estilos responsivos (desktop/celular) para os blocos de
  pesquisa, badges de estado SEC e aviso de não aplicabilidade.
- `tests/test_web.py`: 10 testes novos + extensão do teste de fechamento de conexões com as rotas
  `/empresas` e `/empresas/WEGE3`.

## Como testou (sem navegador, sem rede, fixtures artificiais)

```
uv run pytest -q tests/test_web.py        # 92 passed (82 anteriores + 10 novos), ~44 s
uv run pytest -q tests/test_web.py tests/test_mercado.py tests/test_rv.py   # 141 passed
uv run pytest -q                          # suíte completa: 842 passed, 1 skipped (9 min 13 s)
python3 scripts/checar_pr.py --base mission/147   # git diff --check: ok; 0 ocorrências
git diff --check                          # limpo
```

Resultado da suíte completa (`uv run pytest -q`): **842 passed, 1 skipped** — sem navegador,
sem rede real, fixtures artificiais. O skip é pré-existente da suíte. Duas rodadas: a primeira
partiu do commit inicial da entrega (553,77 s); os ajustes posteriores (motivos extras da
investigação, fonte real do preço, caso FII) foram revalidados com `tests/test_web.py` (92 verdes)
e a suíte completa foi repetida no commit final com o mesmo resultado (540,18 s, saída em
`pytest-completo.txt`).

Casos cobertos pelos testes novos:

| Caso | Teste |
| --- | --- |
| BR fora dos pilotos (PETR4): fatos com período/publicação/link CVM, premissas com unidade/fonte/data, DCF reverso com crescimento exigido `0,0% a.a.` (não vira lacuna), taxa-base (percentil/fração/amostra/fonte), lacunas do pacote, point-in-time declarado | `test_empresa_br_mostra_fatos_premissas_dcf_reverso_zero_e_lacunas` |
| EUA fora dos pilotos (FN): fatos SEC com link público EDGAR do 10-K, badge de ingestão disponível, valores em USD | `test_empresa_eua_mostra_fatos_sec_com_link_edgar` |
| Banco (BBAS3) com `aplicabilidade.aplicavel=False`, financeira excluída da triagem (BBDC4) e FII (HGLG11): motivo explícito de o FCFF genérico não se aplica, sem números | `test_empresa_financeira_mostra_por_que_dcf_nao_se_aplica` |
| EUA sem fatos: pedido SEC pendente (fila), bloqueio de configuração sem contato SEC, e precedência do contrato `ingestao_sec.estado_cik` (t2) quando presente | `test_empresa_eua_sem_fatos_mostra_estado_sec_e_lacuna` |
| Pacote adulterado (hash divergente) e ilegível: lacuna clara, nenhum número adulterado exibido, sem 500 | `test_pacote_adulterado_ou_ilegivel_vira_lacuna_sem_numeros` |
| BR sem pacote individual: linha da triagem com `crescimento_exigido_5a == 0.0` exibindo `0,0%`, sem premissas inventadas | `test_triagem_br_com_crescimento_zero_sem_pacote_individual` |
| Link bidirecional `/empresas/PETR4` ↔ `/ativo/PETR4` sem duplicar gráfico/cálculos; listagem `/empresas` inclui tickers da pesquisa | `test_link_bidirecional_empresas_ativo_sem_duplicar_calculos` |
| Candidatos e afirmações das investigações na ficha | `test_investigacoes_mostram_candidatos_e_afirmacoes` |
| Autenticação Access preservada na ficha enriquecida | `test_ficha_pesquisa_exige_autenticacao` |
| GET sem `$INVESTIR_HOME`: não cria diretório, não quebra | `test_ficha_pesquisa_sem_bases_nao_cria_nada_nem_quebra` |

Guardas existentes seguem verdes: `test_painel_do_terminal_nao_grava`,
`test_painel_nao_chama_banco_conectar`, `test_rotas_get_nao_criam_diretorio_investir_home`,
`test_caminhos_web_fecham_conexoes_inclusive_erros` (agora também com `/empresas`),
`test_textos_nao_sugerem_comprar_ou_vender`, `test_rotas_novas_exigem_autenticacao`.
O teste BR novo também confere que os bytes de `pesquisa.sqlite` não mudam após o GET.

## Demonstração offline (sem capturas de tela)

`gerar_demo.py` reutiliza as fixtures artificiais dos testes e salva o HTML servido pelas rotas
reais em `html/` (dados 100% artificiais, sem patrimônio, sem rede, sem navegador):

```
uv run python docs/evidencias/issue-150/gerar_demo.py
```

- `html/empresas-PETR4.html` — BR fora dos pilotos: fatos, premissas, DCF reverso `0,0% a.a.`, taxa-base.
- `html/empresas-FN.html` — EUA fora dos pilotos: fatos SEC com link EDGAR e valores em USD.
- `html/empresas-BBAS3.html` — banco: por que o DCF FCFF genérico não se aplica.
- `html/empresas-FSLR.html` — EUA sem fatos: ingestão SEC na fila + lacuna.
- `html/empresas-FLRY3.html` — triagem sem pacote individual, crescimento exigido zero.
- `html/empresas-lista.html` e `html/ativo-PETR4.html` — listagem e link de volta.

## Conferência visual para o dono (julgamento humano, pelo preview)

Rotas para abrir no preview do painel (ou nos HTML acima, localmente):

1. `/empresas/PETR4` (BR): tabela de fatos legível no celular (rolagem horizontal), datas de
   publicação e link do documento abrindo em nova aba; cartão “Crescimento exigido (5 anos)”
   mostrando `0,0% a.a.` com diagnóstico, sem cara de erro; comparação com a taxa-base;
   premissas com unidade/fonte/data; botão “Cotações, gráfico, nota e notícias” levando a `/ativo/PETR4`.
2. `/empresas/FN` (EUA): badge verde “Fatos SEC disponíveis”, valores em US$, link do 10-K no EDGAR.
3. `/empresas/BBAS3` (banco) e `/empresas/FSLR` (SEC pendente): aviso de não aplicabilidade e
   badge âmbar de ingestão, respectivamente, com lacuna explícita no bloco Lacunas.
4. `/ativo/PETR4`: link discreto “Ficha de pesquisa: fatos, premissas e DCF reverso” no cabeçalho,
   sem competir com o preço/gráfico; navegação de ida e volta coerente.
5. Tela estreita (~390 px): cartões do DCF em 1–2 colunas, tabelas roláveis, nada estourando a largura.

## Suposições, riscos e limitações

- **Contratos de t1/t2 ainda não pousados nesta branch** (`dossie.ler_pacote_ate`,
  `sec.url_documento_edgar`, `ingestao_sec.estado_cik` não existem em `mission/147` no momento
  desta entrega). O módulo os consome defensivamente quando presentes e, enquanto isso, usa
  fallbacks estritamente de leitura: arquivo `pesquisa/dossies/{ticker}/*-pacote.json` com o mesmo
  `hash_pacote`, URL do índice EDGAR montada a partir do accession, e estado SEC derivado de
  fatos/pedidos na fila (tabela com `cik` ou pedido `ingestao_sec`) + motivo tipado de
  `sec_contato` (nunca o valor de `INVESTIR_SEC_UA`). Quando t1/t2 entrarem, os contratos passam
  a ter precedência sem mudar a tela; o teste de `estado_cik` já exercita esse caminho.
- O fallback de estado SEC é heurístico quanto ao nome da tabela de t2; se o esquema final for
  outro, o estado exibido até lá é `nao_solicitado`/`bloqueada_config` (honesto, não inventa
  pedido). Ajuste fino fica para a revisão t5, se necessário.
- Pacotes no formato antigo dos pilotos (premissas sem `unidade`/`fonte`/`data`) são aceitos:
  a formatação cai em heurística por nome da premissa e as colunas ausentes mostram `—`.
- A ficha não recalcula nada: sem pacote congelado nem triagem, o bloco DCF declara a lacuna e
  aponta o caminho (triagem/dossiê no terminal). Histórico não reconstruível nunca é rotulado
  como point-in-time integral; os avisos do pacote são repassados como aviso, não como selo.
- Fora da fronteira (não tocado): rotas POST, permissões, `terminal/agentes.py` (t3),
  `pesquisa/dossie.py` (t1), ingestão SEC (t2), painel.css e demais módulos.
- Observação pré-existente para a revisão t5: a semente `exemplos/cadeias/saude-br.json`
  (issue #24) contém a nota “não caracteriza venda de exames à operadora”, exibida pelo bloco
  Cadeias em `/empresas/FLRY3`. É frase negada e anterior a esta entrega; a guarda
  `test_textos_nao_sugerem_comprar_ou_vender` não visita essa rota e segue verde. As páginas
  geradas pela demonstração foram varridas com a mesma regex: só essa ocorrência pré-existente.
