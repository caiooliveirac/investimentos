# Evidências da issue #120 (missão #116 / t2 — faixa de vozes e pautas do Radar)

Registro das verificações executadas em ambiente local descartável, com dados
artificiais (sem navegador, sem rede real, sem acesso à VPS ou credenciais).

## Arquivos alterados

- `src/investir/radar/dossie.py` — inclusão de `lead` em `PESO_TIPO`, `leituras()` e
  `vozes()`, inclusão de `discussao` de vozes individuais (`fonte not in {"Notícias", "Bluesky", "X"}`),
  exclusão de trechos literais (`payload["origem"] == "gestoras.trechos"`) em `vozes()`
  para evitar duplicação com a faixa de cartas.
- `src/investir/web/radar.py` — exibição das 8 primeiras vozes em destaque na grade
  principal de `.rd-vozes` e renderização das demais em `<details class="rd-vozes-mais">`;
  inclusão de `lead` na exibição de `resumo` em `_cartao()`; formatação segura de
  subfontes `bluesky:<nome>` como `Bluesky · <nome>` em `_fontes()`.
- `src/investir/web/static/radar.css` — token `--cor-lead` (modos claro e escuro),
  regras `.t-lead`, `.rd-fatos .t-lead`, `.rd-voz.t-lead`, estilo de `.rd-vozes-mais`
  e ajuste responsivo para telas estreitas.
- `tests/test_radar_vozes.py` — suíte dedicada cobrindo todos os critérios de aceite
  e controles negativos.

## Comandos e resultados

| Comando | Resultado |
| --- | --- |
| `uv run pytest -q tests/test_radar_vozes.py` | `6 passed` (0.76s) |
| `uv run pytest -q` | `713 passed, 1 skipped` (suíte completa) |
| `git diff --check` | `ok` (código 0) |
| `python3 scripts/checar_pr.py --base origin/main` | `git diff --check: ok`; `0 ocorrências` |
| `python3 scripts/checar_pr.py --base origin/mission/116` | `git diff --check: ok`; `0 ocorrências` |

## Controles negativos verificados

- Agregadores automáticos por ticker (`Notícias`, `Bluesky`, `X`), itens com
  `estado="descartado"`, itens com mais de 14 dias e trechos literais
  (`payload["origem"] == "gestoras.trechos"`) não aparecem na faixa `.rd-vozes`.
- Itens sem ticker não geram pauta fantasma em `dossie.pautas()` nem `.rd-pauta`
  em `GET /radar`.
- `GET /radar` e `GET /radar?vista=lista` não criam `radar.sqlite` quando ausente
  e não alteram o arquivo quando existente.
- Autenticação (`require_auth=True` -> 403 sem JWT) e proteção CSRF
  (`POST /radar/1/triagem` sem cabeçalho de origem -> 405) permanecem intactas.
- Subfontes `bluesky:` com URL ou query string acidental não expõem a URL no HTML
  de `_fontes()`.

## Limitações e pendências

- Sem verificação em navegador real (conforme regra do projeto); conferência visual
  em `/radar` (cores `.t-lead` em modo claro/escuro, grade de 8 vozes em destaque e
  abertura do `<details class="rd-vozes-mais">`) fica a cargo do mantenedor.
- Integração com as novas fontes curadas (`t3`) e o coletor Bluesky público por autor
  (`t1`) ocorre na branch de missão `mission/116`; aceite em produção **aguarda operador**
  após integração e deploy pelo atualizador automático.
