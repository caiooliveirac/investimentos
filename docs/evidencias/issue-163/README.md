# #163 — M6, critério 4: revisão independente (t2, #181)

## Base e escopo

Revisão de código e testes, independente de t1 ([entrega #166](../issue-166/README.md)).
Branch local `agente/181-revisar-mudancas-corrigir-falhas-e-regis`, destino
`mission/163`. t1: `19c0154`; candidato de código revisado: `1b905db`.
Base comum com main: `de4b1da`; `origin/main` no momento da revisão: `7cc27d2`.

Foram examinados tanto `git diff origin/main` quanto
`git diff origin/main...HEAD`. A comparação direta retornou 38 arquivos
na entrega t1, incluindo mudanças inversas de outras missões já incorporadas
à main (ranking de gestoras, CI/deploy, testes e evidências).
A comparação a partir da base comum isolou os dez arquivos de t1:
`web/app.py`, `web/mercado.py`, `web/meus_dados.py`, `web/paginas.py`,
`web/paginas_mercado.py`, `web/static/painel.css`, `web/static/terminal.css`,
`web/terminal.py` (sob `src/investir/`), `tests/test_web.py` e
`docs/evidencias/issue-166/README.md`.
O delta t2 de código se restringe a `paginas_mercado.py`, `terminal.py` e
`tests/test_web.py`. Não reconciliamos refs nem desfizemos trabalho paralelo;
o PR final da missão deve preservar as mudanças da main e retestar o candidato
integrado, inclusive após resolver eventuais conflitos em testes compartilhados.

## Achados e correções de t2

| Achado | Correção / verificação |
| --- | --- |
| A referência com indicadores desaparecia se não houvesse candidatos após filtros (também quando só havia o ETF na base). | A tabela continua apresentando sua linha de referência, com legenda de zero candidatos e o estado vazio da lista. Sem números inventados. |
| Referência cadastrada na classe correspondente podia duplicar-se na lista e ser contada/ordenada como candidato. | Excluída somente da lista candidata da sua classe de referência; segue fixa no topo e não participa da ordenação/contagem de candidatos. Aba ETF mantém a listagem ordinária. |
| Hashes das etapas da investigação continuavam inline, além do hash de resultado já recolhido em t1. | Cada etapa recolhe hashes de entrada/saída em detalhes, com valor integral escapado, sem retirar a trilha técnica. |
| O valor bruto do setor e a fonte eram normalizados com strip antes de exibir nos detalhes. | Preservados os valores originais; normalização somente para rótulo legível. |
| Lacunas nos testes de t1: ordem real do menu e todos os estados de subnav, caracteres especiais no formulário, origem externa, fila já existente sem alteração, todos os setores/fallbacks renderizados, referência com métricas parciais e lista vazia, fechamento sob falha de leitura de referência. | Regressões acrescentadas em `tests/test_web.py`, conforme controles abaixo. |

## Controles e fronteiras

- **Menu:** conferidos todos os seletores .nav e cascata nos breakpoints 960 e 760 px.
  A largura disponível a 390 px é 358 px (padding lateral de 16 px); flex-wrap wrap,
  itens sem largura fixa, espaçamento reduzido e destaque de aria-current preservado.
  Cabeçalho estático em <=960 px. Teste verifica as nove áreas na ordem esperada e
  Patrimônio ativo em /, /dados, /memoria e /politica, com um único item ativo da subnav.
  Isso é inspeção de regras CSS e HTML, não medição de layout renderizado.
- **Desk:** formulário Aprofundar reutiliza POST /desk/pedir; pergunta com aspas e
  marcação HTML inerte é escapada em atributo e texto; universo inválido normaliza
  para br_eua. GET de descoberta não altera os bytes de terminal.sqlite nem
  terminal-fila/fila.sqlite na fixture. POST sem informação de origem, cross-site
  ou Origin externo recebe 405; mesma origem sem JWT recebe 403, e os bancos
  permanecem iguais. POST válido recebe 303 e persiste pergunta, universo e
  profundidade completa na fila, sem alteração do banco de resultados.
  Teste preexistente cobre fila inexistente, indisponível e recusa sem criar base;
  diagnóstico 503 mantém a informação técnica recolhida.
- **Setores:** os doze slugs de vocabulario.toml conferidos, cada rótulo renderizado
  em _candidatos (comum a descoberta e investigação) e GET /empresas/{ticker}.
  Casos de ausência, slug desconhecido com espaços e caracteres HTML/aspas;
  valor/fonte escapados nos detalhes. Integração real de triagem e investigação
  com energia elétrica/saúde mantida. Textos livres de justificativas e do filtro
  determinístico não foram reescritos: continuam dados de proveniência do motor.
- **Mercado:** ambas as referências testadas, ausentes, presentes sem técnico,
  com técnico completo e métricas parciais (NULL em retorno, média e liquidez),
  em classes ETF/outra e na própria classe; base inexistente e arquivo de zero
  bytes retornam 200 sem criar/modificar banco. Linha fixa fora da contagem
  de candidatos; filtros que zeram lista e ordem ascendente não a removem.
  Valores ausentes em travessões, sem nota/fundamentos fictícios. Cotações,
  12m, MM200 e liquidez utilizam formatadores da lista; data do técnico indicada.
  A aba ETF não ganha segunda linha. Testes de RV preservam chamada legada.
  Leitura SQLite usa mode=ro; conexões fechadas em sucesso e exceção injetada
  na consulta de referências, mantendo referências fortes no teste para não
  depender do coletor de lixo.
- **Fronteira:** diff da missão não toca analise/, rv/, store.py, deploy/,
  autenticação/JWT, CSP nem validação de mesma origem. A única mudança em app.py
  é a leitura adicional no GET /mercado sob closing(c); nenhuma declaração
  Route modificada, nenhum POST novo, nenhum script novo (pwa.js e grafico.js
  preexistentes). Nenhuma fonte, modelo, permissão ou caminho gravável ampliado.
  Somente leitura financeira e escritas locais explicitamente autorizadas.

## Verificação executada

Usuário sem privilégio (UID 1000). Fixtures artificiais em temporários, HTTP
simulado. UV_OFFLINE=1 para a execução final (não atualizar dependências pela rede).
Sem navegador, Playwright, imagens, dados reais ou acesso à VPS.

- Primeira iteração focada: 146 passed, 1 warning.
- Iteração de regressões: 19 passed, 1 failed, 94 deselected, 1 warning.
  O teste novo equivocadamente esperava fila ausente, mas a fixture demo já a
  cria. Corrigido para verificar os bytes antes e depois; não alterada a guarda.
- Versão final de código, `UV_OFFLINE=1 uv run pytest -q tests/test_web.py tests/test_rv.py tests/test_mercado.py`:
  **163 passed, 1 warning em 50.69s**, exit 0.
- Suíte completa uma vez após versão final de código, `UV_OFFLINE=1 uv run pytest -q`:
  **958 passed, 1 skipped, 1 warning em 501.44s (8min21s)**, exit 0.
  Warning: depreciação Starlette/httpx já existente; nenhum erro.
- `git diff --check`, `git diff --check origin/main...HEAD` e
  `git diff --check origin/mission/163...HEAD`: sem ocorrências, exit 0.
  Diagnóstico adicional da comparação direta `git diff --check origin/main`
  (não é o diff de PR): exit 2, linha em branco final em
  `tests/test_gestoras_ranking.py:976`, decorrente da divergência de refs,
  fora do delta da missão. Nenhuma alteração nessa trilha paralela.
- `python3 scripts/checar_pr.py --base origin/main`: 725 arquivos,
  0 ocorrências, exit 0 (incluindo estes dois relatórios).
  Guarda heurística local, não auditoria de todo histórico ou dados pessoais.

## Checklist humano de preview (desktop e 390×844)

Endereço documentado do painel autenticado:
[Investir](https://investir.mnrs.com.br/) (conferir no preview da versão
candidata; endereço não acessado nesta revisão). Usar dados artificiais para
a inspeção pré-integração.

1. Em /, contar nove áreas na ordem Radar, Explorador, Empresas, Teses,
   Gestoras, Catalisadores, Laboratório, Patrimônio, Research Desk.
   Em 390×844, confirmar quebra em linhas, nenhum link cortado ou rolagem
   horizontal escondida no menu, e cabeçalho saindo da tela ao rolar.
   Em desktop e mobile, comparar contraste/destaque da área atual e foco teclado.
2. Em /, /dados, /memoria, /politica, conferir Patrimônio ativo no topo mais
   o item correto na subnav: Hoje, Meus dados, Memória, Política.
3. Em /desk e /desk/descobrir com pergunta artificial, confirmar botão
   Aprofundar bem visível e a descrição do universo/profundidade.
   Em /desk/{id}, conferir detalhes recolhidos, abrir e fechar para verificar
   hashes, caminhos e comandos. Confirmar no sandbox que a ação gera um
   pedido apenas na fila, sem operação financeira.
4. Nos candidatos e em /empresas/{ticker}, conferir setores com acento e
   rótulo composto, setor ausente, e detalhes com slug original/fonte.
5. Em /mercado?classe=acao e /mercado?classe=fii, confirmar linha passiva
   visualmente distinta no topo (claro/escuro), alinhamento das colunas,
   data e unidade, travessões nas lacunas, nenhum número na referência ausente.
   Aplicar busca sem resultados, trocar ordenação e verificar legenda zero
   candidatos com referência ainda disponível. Na aba ETF confirmar
   ausência da linha extra.

## Limitações e aceite

Sem motor de renderização, não há prova de dimensão real, contraste percebido
ou quebra final por fonte do dispositivo; o checklist acima substitui a captura
solicitada no roadmap histórico pela instrução mais recente do mantenedor.
Não foram realizadas publicação, integração à main, deploy manual, nem testes
contra produção. Aceite operacional em produção e confirmação visual
**aguarda operador**; após integração, conferir SHA/alvo do atualizador,
units/permissões, vida/prontidão/saúde autenticada, frescor/rotinas,
integridade da memória e snapshots recuperáveis, segundo o contrato de saúde.

## Reconciliações posteriores com a `main`

- [Integração #186 (`c129b3e`)](../issue-186/README.md): merge da `main` com #172, #177 e #179.
- [Reconciliação com `4cf7d5c` (PR #191 / missão #162)](reconciliacao-4cf7d5c.md): merge `4e100bb` resolvendo o conflito em `tests/test_web.py` com preservação das duas entregas — [suíte completa](suite-completa.txt) e [checagem de PR](checar-pr.txt).
