# Missão #116 — mais opiniões no Radar

Revisão independente t4 (#137), 06/12/2026. Base inicial da missão: `74fd817`;
comparação `git diff origin/main...HEAD`. Trabalho local sem privilégio
(UID 1000), sem navegador, sem conta, credenciais, dados financeiros reais ou VPS.

## Entregas auditadas

- [t1 #119 — Bluesky, cota, coleta e saúde](../issue-119/README.md)
- [t2 #120 — vozes e pautas](../issue-120/README.md)
- [t3 #121 — fontes e governança](../issue-121/README.md)
- [t4 #137 — revisão e verificações](../issue-137/README.md)

| Achado | Correção e controle offline |
|---|---|
| Data ausente/inválida de post virava hoje (ou data de indexação); autoria ausente virava o autor configurado; posts de terceiros sem motivo e replies poderiam entrar. | Exigir autoria correspondente, URI de post AT, data de criação com fuso e janela válida; descartar replies e reposts mesmo diante de resposta parcial. Teste de payload misto, data ausente/inválida/futura e autoria alheia. |
| Estruturas parciais de autor/citação e contagens inválidas quebravam a coleta; feed só com registros inválidos podia parecer vazio válido. | Tratar tipos JSON explicitamente, contagens não negativas, rejeitar feed não vazio sem registros reconhecíveis; preservar posts válidos, fixados e citações. Testes de resposta parcial e de JSON inválido. |
| Robots era avaliado sem query de autor e o GET público usava outro UA; redirecionamentos de RSS não reaplicavam robots. | Mesma URL completa e UA declarado; não seguir redirect do endpoint público Bluesky; checar cada salto do RSS, preservar política SEC. Testes de veto de query, UA e destino de redirect vetado, sem consulta ao destino. |
| Erro de robots de publicação nas buscas locais era silencioso. | Registrar publicação indisponível como lacuna parcial, em vez de sucesso integral. |
| Duplicatas no lote podiam consumir a cota antes da gravação; fallback RSS aceitava link original não HTTP(S). | Deduplicar lote antes de podar, manter dedupe de chave no banco; ignorar entrada sem link HTTP(S) ou enclosure válido. Testes respectivos. |
| O limite anterior de 3.000 itens podia esconder fontes da quinzena; pautas só ligavam os dois primeiros tickers do item. | Complementar leitura de vozes recentes com IDs únicos, vincular todos os tickers das vozes. Fixture de 3.000 fatos mais newsletter citando três papéis. |
| Teste de integração de t3 ainda tinha xfail condicional dependente da funcionalidade. | Remover condição; agora a ausência de lead ou autor na faixa falha o teste. |
| Dois podcasts falharam na validação real. | Remover entradas e reputação inicial correspondente: Value Investing with Legends e Rational Reminder. Atualizar inventário e governança. |

**Guardas mantidas:** nenhuma alteração em autenticação Access, validação de
origem dos POSTs, escrita do painel, memória, política RV ou serviços. GET
/radar continua leitura; testes de autenticação, origem e base ausente.
Conferidos `base.grupo_fonte` / registros legados e `saude._radar`: prefixo
`bluesky:` é discussão e exportado como categoria numerada, nunca nome
configurável nem detalhe livre. O painel autenticado usa nomes de fontes para
identificação; handle público é metadado do item, não credencial. Erros da
coleta não interpolam query, corpo HTTP ou exceção. Testes de 400, 404, timeout
e JSON inválido isolam autor com falha, e a fonte seguinte ainda coleta.
Timeout de 30s por operação HTTP nas fontes leves, não prazo global da rodada;
o coletor é sequencial. Deduplicação em reexecução e cota semanal testadas.
Sem login, busca por ticker está desabilitada: não chama login nem
`searchPosts`, portanto não provoca o 403 conhecido.

## Sandbox descartável — rechecagem das fontes

Comando executado, com credenciais opcionais removidas do ambiente:

```sh
sandbox=$(mktemp -d)
env -u INVESTIR_BSKY_HANDLE -u INVESTIR_BSKY_APP_PASSWORD \
    -u INVESTIR_X_BEARER -u INVESTIR_SEC_UA INVESTIR_HOME="$sandbox" \
    uv run investir-radar feeds discussoes
```

Exit **0** (o CLI admite resultado parcial). Resultado global **parcial**, 330
itens novos. Contagem sanitizada por diferença de nomes de fontes com
`origin/main`, antes dos dois descartes; sem copiar respostas dos serviços,
textos, URLs com parâmetros, banco ou logs brutos.

| Grupo novo | Consultas válidas com novidades | Válidas sem novidades | Falhas/descartes | Itens novos |
|---|---:|---:|---:|---:|
| RSS/Atom (59) | 51 | 6 | 2 | 184 |
| Bluesky por autor (16) | 14 | 2 | 0 | 68 |
| Total (75 antes da revisão) | 65 | 8 | 2 | 252 |

Sem novidades: Apricitas Economics, Business Breakdowns, Collaborative Fund,
Tag Investimentos, Verdad Research, Vulcan Value Partners, Claudia Sahm e
USP Economia. Sem erro não significa publicação recente; não fabricar itens.

Descartes: **Value Investing with Legends** e **Rational Reminder** — robots
indisponível, portanto nenhum GET de feed. Sem desvio de acesso. Restam **57
RSS/Atom + 16 autores = 73 fontes novas válidas na rodada**, sem duplicatas
de nome/URL/handle e sem as fontes proibidas solicitadas (YouTube legado sem
novas entradas e vetado no coletor). Genial Analisa removida em t3; busca local
Genial (análise) mantida. Podcasts são lead. Grupos completos: feeds parcial,
262 itens (incluindo fontes legadas), discussões sucesso com novidades, 68.
E-Investidor, publicação legada, teve robots indisponível; buscas locais
registradas como parciais. Não tratar exit 0 como prova de sucesso integral.
Os dois descartes e a avaliação da query completa foram feitos após a rodada;
a avaliação por query foi verificada com HTTP simulado, não uma nova chamada.

## Checklist visual (humano, não executado)

Preview após integração/deploy: https://investir.mnrs.com.br/radar

- Faixa “O que gestores, casas e podcasts disseram”: oito destaques,
  expandir para conferir as demais fontes com itens recentes (14 dias).
- Conferir modo claro/escuro, desktop e estreito; contagem do expansor e
  rótulo/ícone de lead; trechos literais na faixa própria.
- Conferir links de tickers na voz e pautas por empresa; sem ticker não cria
  empresa; agregadores por papel não entram na faixa.
- Em Fontes, verificar nomes públicos dos autores e estado de cada fonte;
  na saúde autenticada, categorias anônimas sem detalhes livres.

## Aguarda operador (pós-deploy automático na VPS)

Após o PR final na main e atualização automática, o operador confirma SHA,
alvo do atualizador, units/permissões, vida /saude, prontidão /saude/pronto,
saúde autenticada /saude/detalhe e /api/saude, frescor, rotinas, integridade
da memória e snapshots recuperáveis, conforme contrato de saúde.
Execute no servidor autorizado `investir-radar feeds discussoes` e relate
fontes novas com itens, sem novidades e falhas/vetos por IP da VPS; se houver
bloqueio, remover a fonte por revisão/PR sem contornar acesso. Conferir se
radar.json privado sobrescreve a lista padrão. Fazer verificação visual acima.
Nada foi implantado ou aceito operacionalmente nesta revisão.

## Resultado dos checks do candidato

- `uv run pytest -q`: **741 passed, 1 skipped, 1 warning in 434.40s**,
  exit 0, sem privilégio. Candidato de código `ce73a3395cf32822147806842158396d082f5d9a`.
- `git diff --check`: exit 0.
- `python3 scripts/checar_pr.py --base origin/main` e
  `python3 scripts/checar_pr.py --base origin/mission/116`: exit 0,
  669 arquivos, zero ocorrências após inclusão dos relatórios.
- Resultados focados e limitações em [#137](../issue-137/README.md).

## Resolução de conflito com `main` (PR #142)

Após o merge da PR #140 na `main` (`d61b8dc05f1f4cdc05362e9c50308093970ec944`,
leitor automático de cartas), a mesclagem em `mission/116` (a partir de
`cc31e21d074b85d75dfc5fab9d1f899579499436`) resultou em auto-merge limpo de
`src/investir/saude.py` e conflito no final de `tests/test_saude.py`.

- **Resolução (`22614fc`):** preservadas integralmente as duas intenções —
  asserções de singular/plural e `test_leitor_cartas_estados_cadencia_sucesso_e_privacidade`
  da `main`, juntamente com `test_radar_subfonte_bluesky_autor_anonimizada_em_saude`
  da missão #116 (e `"bluesky": "Autor Bluesky"` ao lado de `leitor_cartas` em
  `src/investir/saude.py`).
- **Testes focados após resolução:**
  `uv run pytest -q tests/test_saude.py tests/test_radar_bluesky.py tests/test_radar_vozes.py tests/test_radar_fontes_padrao.py tests/test_leitor_cartas.py tests/test_deploy.py`
  -> **113 passed, 1 warning in 280.75s**, exit 0.
- **Suíte completa (UID 1000, candidato de código `22614fc`):**
  `uv run pytest -q` -> **763 passed, 1 skipped, 1 warning in 430.97s**, exit 0.
- **Checagens de PR:** `git diff --check` exit 0;
  `python3 scripts/checar_pr.py --base origin/main` e
  `python3 scripts/checar_pr.py --base origin/mission/116` -> exit 0,
  675 arquivos, 0 ocorrências.
