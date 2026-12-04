# ADR 002 · Persistência do terminal

Estado: proposta (2026-12-04, missão #7, t4).

## Contexto
Evidências, grafo de cadeias, temas e investigações precisam de: consultas por vizinhança e por data, só acréscimo, leitura pelo painel em modo `ro` e escrita do painel limitada a pedidos. Já existem cinco bancos: memória (`store.py`, cadeia de hashes, livro de decisões pessoais), `mercado.sqlite`, `radar.sqlite`, `pesquisa.sqlite` (declarado "cache reconstruível") e `teses.sqlite` (oficina, só acréscimo, WAL).

## Decisão
- `$INVESTIR_HOME/terminal/terminal.sqlite`, journal **DELETE**, com triggers de só acréscimo em tudo, exceto no cache `universo`. Versões no lugar de UPDATE, como na oficina.
- `$INVESTIR_HOME/terminal-fila/fila.sqlite`: única escrita permitida ao painel (pedidos de investigação).
- Bytes continuam em `pesquisa/brutos` (`pesquisa/artefatos.py`) ou `teses/artefatos`. A evidência guarda o sha256 e copia URL, fonte e datas.
- A memória não recebe nada automaticamente. A conclusão que vira decisão passa pela oficina e pelo registro que já existe.

## Por quê
- A memória perderia a função de livro auditável curto; `EVENT_TYPES` mudaria (fase 1).
- `pesquisa.sqlite` deixaria de ser reconstruível.
- WAL exige `-shm` gravável; o painel roda com `ReadOnlyPaths` (problema já visto em `teses/evidencia._ro`).

## Consequências
- Um banco a mais no snapshot de promoção (roteiro da auditoria).
- Consultas cruzadas com `pesquisa.sqlite` por conexão separada (ou `ATTACH` em leitura), sem chave estrangeira entre arquivos; o sha256 é a ligação.
