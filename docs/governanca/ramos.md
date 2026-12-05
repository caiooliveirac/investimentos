# Ramos: inventário e destinação proposta (M3 / #87)

**Matriz histórica consultada em 2026-12-05 (UTC)**, apenas refs do checkout,
sem alterar refs. O trecho da primeira consulta foi feito antes da conciliação
de M2. Verificação posterior, nesta integração, consultou a lista de branches
do GitHub e o checkout local:

- `origin/main` e base do PR atual: `18dd70abb99c4bfc44c27447c7b3504d5c3c7a49`.
- `mission/83`: `046aac19e8097e1f5088866513b6f4104bebc0fa`; a missão segue em PR,
  sem alterar a ref. `mission/82` e `mission/38` não aparecem na lista viva
  consultada; não se presume seu destino nem se apagam referências.
- A base atual contém `src/investir/laboratorio/`, `src/investir/gestoras/catalisadores/`,
  as units de carga/falsificadores do terminal e de gestoras. Não contém o pacote
  separado `src/investir/catalisadores/`; portanto, não equiparar esse componente
  ao calendário de `gestoras/catalisadores/`.
- A tabela abaixo registra os deltas e propósitos da consulta histórica. Seus
  contadores/SHAs não são uma comparação atualizada de todos os ramos; revisar
  os deltas com o mantenedor antes de destino, arquivamento ou reaplicação.

Atualiza a
[auditoria da issue #8](../auditoria-2026-12.md) e as
[conclusões da issue #7](../missoes/issue-7/t1.md), não refaz seu levantamento.

Contagens **à frente/atrás** são da história, não do número de funcionalidades.
O tamanho vem do resumo de `git diff --stat origin/main...<ramo>`
(arquivos, inserções e remoções desde a base comum). Comparação de conteúdo
é de pontas (`git diff origin/main <ramo> -- <paths>`), não de nomes de ramos.
`git cherry` é auxiliar: squash e evolução posterior podem deixar commits
marcados `+` mesmo quando o conteúdo já entrou.

| Ref (origin/) e SHA | Frente / atrás | Diff (arqs, +, −) | Finalidade (auditoria + delta atual) | O que já entrou / prova de conteúdo | Sobreposição terminal e catalisadores | Destino PROPOSTO |
|---|---:|---:|---|---|---|---|
| `claude/analise-renda-variavel` `06eb38c` | 0 / 65 | 0, 0, 0 | Política e ranking RV, gatilhos, posições e registro de operações humanas (#2). | Ancestral de main; `analise/fundamentos.py`, `rv/servico.py`, política RV presentes e evoluídos (frescor M1). | Notas já alimentam terminal, teses e pesquisa; não duplicar pontuação. Catalisadores são outro domínio. | Arquivar após confirmação do mantenedor; **aguarda mantenedor**. |
| `claude/project-thread-3l6wso` `b94ef6d` | 0 / 14 | 0, 0, 0 | Coleta de mercado, painel, PWA e Meus dados (#1). | Ancestral; o merge de #1 (`fc27eac`) incorporou entrada/PWA; `web/meus_dados.py`, `web/app.py`, `mercado/coletor.py` já existem e foram evoluídos. | Base compartilhada de navegação e dados do terminal e catalisadores; não reverter rotas ou guardas atuais. | Arquivar após conferir PR; **aguarda mantenedor**. |
| `claude/project-thread-9cuvz9` `ce5e583` | 0 / 2 | 0, 0, 0 | Radar, cartões, placar, casas de análise e nomes de pregão (#3). | Ancestral; `a9023c6` é merge recente na main. `radar/padrao.json`, `coletor.py`, `historico.py` presentes e alterados pela inteligência de gestoras. | Radar deve alimentar o terminal sem confundir lead e tese; ranking e catalisadores novos já estão em #58. | Arquivar depois de confirmar integração e PR; **aguarda mantenedor**. |
| `claude/project-thread-nmz7su` `d1c1592` | 6 / 65 | 33, 2313, 20 | Estudo/catalisadores, calendário Copom/IBGE/CVM, laboratório de backtest, teses da memória e Radar "Vem aí". | Cinco commits exclusivos não-merge (`git cherry +`), mais merge `395daa5`. `src/investir/catalisadores/`, `laboratorio/`, `estudo.py`, units respectivas e testes de laboratório **ausentes** em main. Já há `web/catalisadores.py` e `tests/test_catalisadores.py` diferentes, e `gestoras/catalisadores/` em #58. | Sobreposição direta de rotas, Teses, Radar, calendários e telas. Terminal já guarda evidências; não implantar banco/calendário paralelo nem copiar backtest sem rever qualidade/escopo. | Preservar ref; revisar só deltas úteis ainda ausentes (especialmente laboratório e fontes oficiais) contra ADR 004/roadmap. PR específica se aprovada; **aguarda mantenedor**. |
| `claude/teses-guiadas` `9b2ceac` | 5 / 20 | 22, 2308, 8 | Oficina de versões, evidência, debate, pedidos e registro na memória (#6). | Cinco `git cherry +`, mas `git diff origin/main <ramo> -- src/investir/teses tests/test_teses.py deploy/investir-teses.service deploy/investir-teses.timer docs/teses-guiadas.md` só difere em `teses/evidencia.py` e `teses/modelo.py`. `servico.py`, `oficina.py`, testes, units e doc iguais; squash #24 explica história não ancestral. | Oficina já integrada ao terminal; M3/t1 modifica registro. #58 acrescenta teses atribuídas, não deve substituir a oficina humana. | Tratar como conteúdo conciliado com evolução; conferir os dois deltas e fechar/arquivar sem reaplicar o ramo; **aguarda mantenedor**. |
| `radar/qualidade-conviccao` `8ce94eb` | 0 / 26 | 0, 0, 0 | Triagem qualidade × retorno implícito e convicção CDA de 24 meses (#5). | Ancestral; `pesquisa/conviccao.py` e `triagem.py` idênticos em main. | Triagem já reutilizada no terminal; ranking gestoras #58 é por mandato, não substituição da triagem. | Arquivar; **aguarda mantenedor**. |
| `research/evidence-based-stock-picking` `18fdbd0` | 0 / 31 | 0, 0, 0 | Pesquisa CVM/SEC point-in-time, DCF/reverso, taxa-base e debate (#4). | Ancestral; `pesquisa/fatos.py`, `valuation.py`, `debate.py` idênticos, `taxa_base.py` evoluído. | Reuso de fatos e dossiê pelo terminal; catalisadores não devem duplicar evidência nem usar dado futuro. | Arquivar; **aguarda mantenedor**. |
| `mission/38` | — | — | Inteligência de gestoras/teses/catalisadores (listada no enunciado anterior). | Ref **não presente** no checkout; impossível calcular delta dessa ponta. Main contém `a0f47ea` (#58), [ADR 004](https://github.com/caiooliveirac/investimentos/blob/a0f47ea/docs/terminal-research/adr/004-inteligencia-de-gestoras.md), `src/investir/gestoras/{fontes,ranking,teses,catalisadores,cobertura}/`, e evidências da issue-38. Não se afirma identidade do SHA desaparecido. | Reuso do terminal/artefatos; conflito funcional com nmz7su. | Conferir no orquestrador qual foi o destino e preservar histórico; **aguarda mantenedor**. |
| `mission/82` `98504c6` | 2 / 61 | 71, 4657, 318 | M2: contato SEC/13F, carga universo, cadeias e falsificadores (#88, #94), ativa. | Dois `git cherry +`; Radar/terminal anteriores presentes, mas `sec_contato.py`, `terminal/carga.py`, `terminal/sementes.py` e units de carga/falsificadores ausentes em main. | Altera radar/terminal/evidências, units e README; reconciliar com gestoras/catalisadores e M3 (deploy) sem regressão. | Continuar missão, PR final revisado; **aguarda mantenedor**. |
| `mission/83` `c9af600` | 2 / 61 | 20, 2688, 319 | M3: memória atômica/idempotência e recuperação do atualizador (#91, #93), ativa. | Dois `git cherry +`; `src/investir/copia.py` e testes específicos ausentes em main; `store.py`, `teses/servico.py`, atualizador diferem. | Preservar esquemas/guardas do terminal e do #58, combinar deploy com M2 e units de gestoras. Não sobrescrever mudanças da main por checkout desta ponta. | Continuar t2/t4 e t5 antes de PR final, alinhar ordem com M2 e #58; **aguarda mantenedor**. |

Nenhum ramo foi apagado, arquivado, recriado, movido, mesclado ou enviado.
A comparação não determina status de PR no GitHub, produção nem direito de
eliminar trabalho alheio. `origin/mission/38` não foi substituída por um
SHA inferido. A lista de refs antes/depois está nas
[evidências t4](../evidencias/issue-83/t4/refs.txt).

## Reprodução (somente leitura, refs disponíveis naquela data)

```sh
git branch -r
git rev-parse origin/main origin/mission/83
for b in $(git for-each-ref --format='%(refname)' refs/remotes/origin); do
  case "$b" in */HEAD|*/main) continue;; esac
  git rev-parse --short "$b"
  git rev-list --left-right --count "origin/main...$b" # atrás, à frente
  git diff --stat "origin/main...$b"
  git cherry origin/main "$b"
done
git diff --name-status origin/main origin/claude/teses-guiadas -- \
  src/investir/teses tests/test_teses.py deploy/investir-teses.service \
  deploy/investir-teses.timer docs/teses-guiadas.md
git ls-tree -r --name-only origin/main -- src/investir/gestoras/catalisadores \
  src/investir/catalisadores src/investir/laboratorio src/investir/web/catalisadores.py
```

A decisão final cabe ao mantenedor, incluindo o alinhamento do SHA instalado,
a revisão da M3 integrada à main atual e a confirmação da ordem dos PRs de
missões concorrentes. O roteiro anterior de [promoção](../auditoria-2026-12.md#reconciliação-proposta)
e os [limites de restauração](../evidencias/issue-83/t3/README.md) continuam úteis.
