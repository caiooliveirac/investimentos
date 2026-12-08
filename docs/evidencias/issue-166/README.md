# Evidências — issue #166 (parte t1 da missão #163 / M6 critério 4)

Implementação dos cinco itens (A–E) do critério 4 da M6 no painel web, preservando as nove áreas do menu,
sem JavaScript novo, sem novas rotas de escrita e sem alterar `src/investir/analise/`, `src/investir/rv/`
ou `deploy/investir-web.service`.

## Resumo das entregas verificadas

1. **Menu móvel em 390 px (A):** `src/investir/web/static/painel.css` removeu `flex-wrap: nowrap`,
   `overflow-x: auto`, `scrollbar-width: none` e `.nav::-webkit-scrollbar { display: none; }` dos media
   queries de `.nav`, passando a quebrar as nove pílulas em linhas compactas com `.topo { position: static; }`
   abaixo de 960 px para não cobrir a leitura. As nove áreas de `AREAS` em `src/investir/web/paginas.py`
   permaneceram na mesma ordem e rotas, sem `<script>` novo.
2. **Subnavegação de Patrimônio com Meus dados (B):** `src/investir/web/paginas.py` adicionou
   `"dados": "patrimonio"` em `AREA_DE` e `("dados", "/dados", "Meus dados")` em `SUBNAV["patrimonio"]`.
   `src/investir/web/meus_dados.py` passou a renderizar com `ativo="dados"`, acendendo `Patrimônio` no topo
   e `Meus dados` (`aria-current=page`) na subnavegação, mantendo o link de `/dados` em `Hoje` e `POST /dados`
   inalterado.
3. **Botão "Aprofundar" e detalhes recolhidos no Desk (C):** `src/investir/web/terminal.py` substituiu a
   instrução CLI em `/desk/descobrir` por um formulário `POST /desk/pedir` com botão **Aprofundar**
   (`pergunta`, `universo`, `profundidade="completa"`), reescreveu os textos cotidianos de `/desk` sem
   expor `terminal-fila/fila.sqlite`, `iniciar_investigacao` ou `investir-terminal investigar`, e moveu
   caminhos de arquivo, hashes e comandos CLI para blocos `<details class="tr-det tr-det-tec">` recolhidos
   por padrão (sem `open`). A compatibilidade do erro 503 em `pedir` com `tests/apoio_sqlite_web.py` foi
   preservada. Estilos adicionados em `src/investir/web/static/terminal.css`.
4. **Rótulos legíveis de setor (D):** `SETOR_ROTULO` e `_rotulo_setor` em `src/investir/web/terminal.py`
   cobrem todos os 12 setores de `src/investir/terminal/vocabulario.toml` com fallback seguro para slugs
   desconhecidos e valor ausente. Aplicados em `_candidatos` (`/desk/descobrir` e `/desk/{id}`) e no
   cabeçalho de `/empresas/{ticker}`, preservando o valor original gravado (e `setor_fonte` na ficha da
   empresa) em `<details>` recolhido.
5. **Linha de referência passiva em `/mercado` (E):** `src/investir/web/mercado.py` adicionou
   `REFERENCIAS_PASSIVAS` e `referencias(c)` somente leitura buscando `BOVA11` (ações) e `XFIX11` (FIIs)
   independentemente da classe em `ativos`, tolerando banco ausente ou vazio (0 bytes). `src/investir/web/app.py`
   passa `referencias` para `paginas_mercado.mercado`, que mantém parâmetro opcional compatível com chamadas
   posicionais legadas (`tests/test_rv.py:249`). `src/investir/web/paginas_mercado.py` exibe `<tr class="ref-passiva">`
   fora da contagem e ordenação com as mesmas métricas técnicas (`preco`, `ret_12m`, `vs_mm200`, `liquidez`),
   `—` nas colunas fundamentalistas/nota (sem misturar nota de ETF), declaração explícita quando sem
   indicadores técnicos ou ausente na base, e sem duplicar linha na aba `etf`. Estilos claro/escuro em
   `src/investir/web/static/painel.css`.

## Comandos executados e resultados

- **Testes focados (novos e regressão direta):**
  ```
  uv run pytest -q tests/test_web.py tests/test_rv.py tests/test_mercado.py
  ```
  Resultado: `146 passed, 1 warning in 37.20s` (exit code `0`).

- **Suíte completa do repositório:**
  ```
  uv run pytest -q
  ```
  Resultado: `941 passed, 1 skipped, 1 warning in 546.75s` (exit code `0`).

- **Checagens de diff e guardas de PR:**
  ```
  git diff --check
  python3 scripts/checar_pr.py --base origin/main
  ```
  Resultado: `git diff --check: ok` e `Segredos/dados locais: 722 arquivos; 0 ocorrências.` (exit code `0`).

## Controles negativos verificados

- `POST /desk/pedir` (usado pelo botão **Aprofundar**) continua recusando requisições sem origem ou
  cross-site com `405` e sem JWT do Cloudflare Access com `403`, sem criar `terminal-fila/fila.sqlite`
  e sem modificar `terminal/terminal.sqlite`.
- Nenhuma regra `.nav` em `painel.css` contém `overflow-x: auto`, `scrollbar-width: none`,
  `::-webkit-scrollbar` ou `flex-wrap: nowrap`; nenhum `<script>` novo foi adicionado nas telas.
- Em `/mercado`, referência passiva ausente ou sem indicadores técnicos não inventa números (`R$`/`%`
  ausentes na linha) nem mistura nota de ETF com nota de ações/FIIs; aba `etf` não duplica linha de referência.
- Conexões SQLite abertas em `/dados` e `/desk/descobrir` são explicitamente fechadas
  (`test_caminhos_web_fecham_conexoes_inclusive_erros`).
- Nenhuma palavra de recomendação de compra/venda foi introduzida nos textos novos.

## Limitações

- Nenhuma captura de tela ou navegador (Playwright/Chromium) foi executado conforme a regra do projeto;
  a validação foi conduzida por testes unitários de HTML, CSS, HTTP e permissões com fixtures artificiais
  em diretórios temporários.
- O aceite operacional em produção (preview/VPS após integração na `main`) **aguarda operador**.

## Checklist para conferência no preview (desktop e 390×844)

1. **Menu com 9 áreas:** abrir `/` em desktop e em 390×844 e confirmar todas as 9 áreas visíveis
   (`Radar`, `Explorador`, `Empresas`, `Teses`, `Gestoras`, `Catalisadores`, `Laboratório`, `Patrimônio`,
   `Research Desk`) quebrando em linhas limpas sem rolagem lateral escondida, com o cabeçalho não fixo no
   celular e `Patrimônio` destacado.
2. **Subnav de Patrimônio:** abrir `/dados` pelo atalho `Meus dados` na subnavegação e confirmar
   `Patrimônio` aceso no topo e `Meus dados` (`aria-current=page`) aceso na subnav (em vez de `Hoje`).
3. **Desk — Aprofundar e detalhes recolhidos:** abrir `/desk`, `/desk/descobrir?q=...` e `/desk/{id}`;
   confirmar textos limpos sem caminhos de arquivo/comandos CLI/hashes inline, o bloco `Detalhes técnicos`
   recolhido por padrão e o botão **Aprofundar** enviando para a fila de investigação completa.
4. **Rótulos de setor:** conferir em `/desk/descobrir`, `/desk/{id}` e `/empresas/{ticker}` a exibição de
   rótulos legíveis (ex.: `Energia elétrica`, `Saúde`) com o código original e `setor_fonte` recolhidos nos
   detalhes.
5. **Referência passiva em `/mercado`:** conferir a linha destacada de `BOVA11` (Ibovespa) em Ações e
   `XFIX11` (IFIX) em FIIs com métricas técnicas iguais às da lista, `—` nas colunas fundamentalistas/nota,
   estado ausente sem números inventados quando não coletado, e ausência de duplicação na aba ETFs (modos
   claro e escuro).
