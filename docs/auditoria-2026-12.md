# Auditoria do Investir · 4 de dezembro de 2026 · issue #8

## Conclusão

Use `origin/claude/teses-guiadas` (`9b2ceac`) como base imediata das novas PRs. Ela está 55 commits à frente de `main`, contém os demais cinco ramos funcionais e passou em 174 testes. Consolide a linhagem numa única PR de reconciliação para `main`, com revisão humana e preservação do histórico. A PR #11 tem dois documentos da t2 em uma linhagem própria a partir de `main`. Preserve essa pesquisa na reconciliação.

**O commit em produção é desconhecido.** O Cloudflare Access respondeu antes do aplicativo, sem expor a versão, e o ambiente não dispõe de acesso SSH ao VPS. A consulta Git ao remoto confirmou a ausência de `refs/heads/producao`. A ausência da ref não identifica o checkout no Magalu, o alvo configurado nem o código em execução.

## Evidências de produção

- GET sem login em `/saude`, `/health`, `/version` e `/` retornou HTTP/2 302, `server: cloudflare` e desafio `Cloudflare-Access`. Os cabeçalhos selecionados omitem cookies e parâmetros do redirecionamento. [Saúde pública](https://investir.mnrs.com.br/saude) · [Saída HTTP](evidencias/issue-8/http.txt)
- No código auditado, `web/app.py:saude` responde apenas `ok`; o middleware isenta essa rota do JWT da aplicação, independentemente da política na borda. O restante do painel usa JWT do Access com configuração externa e tem rotas POST para triagem e oficina, apesar da descrição antiga de GET no README. [Painel no commit auditado](https://github.com/caiooliveirac/investimentos/blob/9b2ceac/src/investir/web/app.py)
- O ambiente informa ausência de acesso ao VPS e não havia diretório SSH do usuário. Os comandos de leitura `git -C /opt/investir rev-parse HEAD`, `git -C /opt/investir log -1` e `systemctl list-timers 'investir*'` ficaram pendentes para quem já tem acesso. O HEAD obtido assim identifica o checkout; por si só, ele ainda não prova que o processo em execução foi reiniciado após a última troca.
- `git ls-remote --exit-code --heads origin refs/heads/producao` retornou 2, sem linha de ref. O script usa `${INVESTIR_BRANCH:-producao}`, faz fetch, testa o candidato em worktree, troca o checkout para o SHA destacado e reinstala units. A unit versionada de atualização agenda a primeira checagem após dois minutos do boot e usa intervalo de cinco minutos. Se o script estiver ativo com esse padrão, o fetch falha antes da troca. A configuração instalada e os timers efetivamente ativos seguem desconhecidos. Criar a ref pode disparar atualização automática caso esse timer esteja ativo. [Script](https://github.com/caiooliveirac/investimentos/blob/9b2ceac/deploy/investir-atualizar.sh) · [Evidência Git](evidencias/issue-8/git.txt)

## Matriz de branches remotas

Contagens em relação a `origin/main`, na ordem **à frente / atrás**. A coluna de ancestralidade diz se o HEAD do ramo é alcançável a partir de `origin/claude/teses-guiadas`. Todos os ramos da tabela descendem de `origin/main`. `origin/HEAD` é o alias simbólico de `origin/main`.

| Ramo remoto | SHA | Frente / atrás | Ancestral | PR | Módulos, telas, CLIs e units | `uv run pytest -q` |
| --- | --- | ---: | --- | --- | --- | --- |
| `main` | `f95063a` | 0 / 0 | Sim | — | Fase 1, cascata, memória, BCB e MCP. CLIs `mcp`, `ritual`; par service/timer do ritual. Sem web. | 18 passaram |
| `claude/analise-renda-variavel` | `06eb38c` | 5 / 0 | Sim | [#2](https://github.com/caiooliveirac/investimentos/pull/2) | `analise` e `rv`, política do satélite, metodologia, pontuação, posições, revisões e registro de operações realizadas; CLI `pontuar`. Sem telas ou units adicionais. | 49 passaram |
| `claude/project-thread-3l6wso` | `f8095c9` | 17 / 0 | Sim | [#1](https://github.com/caiooliveirac/investimentos/pull/1) | Inclui a #2; `mercado` e `web`, Hoje, Mercado, Ativo, Memória e Política com RV; CLIs `web`, `mercado`; service web, pares mercado e atualizar, script de atualização. | 89 passaram |
| `research/evidence-based-stock-picking` | `18fdbd0` | 39 / 0 | Sim | [#4](https://github.com/caiooliveirac/investimentos/pull/4) | Sobre o painel e radar existentes, acrescenta `research.py` e `pesquisa` com evidência CVM/SEC, DCF, taxa-base e debate; CLI `pesquisa`; inclui CLI e par de units do radar, com feed, detalhe e triagem no painel. | 141 passaram, 1 aviso |
| `radar/qualidade-conviccao` | `8ce94eb` | 44 / 0 | Sim | [#5](https://github.com/caiooliveirac/investimentos/pull/5) | Incorpora #4; `pesquisa/triagem.py` e `conviccao.py`, triagem qualidade × retorno implícito e CDA de 24 meses; subcomandos `triagem` e `conviccao`; herda as telas e CLI do radar, atualiza o script de deploy e mantém o par de units do radar. | 150 passaram, 1 aviso |
| `claude/project-thread-9cuvz9` | `6eedb9d` | 50 / 0 | Sim | [#3](https://github.com/caiooliveirac/investimentos/pull/3) | Incorpora #5; cartões por empresa, placar e peso por fonte, recompras/participações relevantes e fontes automáticas; mantém CLIs do painel, mercado, radar e pesquisa; acrescenta par de units da pesquisa em relação à #5. | 163 passaram, 1 aviso |
| `claude/teses-guiadas` | `9b2ceac` | 55 / 0 | Próprio HEAD | [#6](https://github.com/caiooliveirac/investimentos/pull/6) | Sobre #3, `teses`, oficina em `/teses`, CLI e par de units `teses`. O repo contém oito CLIs e sete services, seis com timer. | 174 passaram, 1 aviso |
| `agente/9-estudar-referencias-de-equity-research-e` | `ea559e9` | 1 / 0 | Não | [#11](https://github.com/caiooliveirac/investimentos/pull/11) | Dois documentos da t2 em relação a `main`. Mesmos módulos, CLIs, units e testes de `main`; divergência de 55 / 1 em relação à base recomendada. | 18 passaram |

Os nomes de CLI da tabela têm prefixo `investir-`.

### Reprodução

```bash
git ls-remote --heads origin
git ls-remote origin 'refs/pull/*/head' 'refs/pull/*/merge'
git symbolic-ref refs/remotes/origin/HEAD
git ls-tree -r --name-only origin/main -- src deploy tests
for b in $(git for-each-ref --format='%(refname)' refs/remotes/origin); do
  [ "$b" = refs/remotes/origin/HEAD ] && continue
  git rev-parse "$b"
  git rev-list --left-right --count "origin/main...$b"  # atrás, à frente
  git merge-base --is-ancestor "$b" origin/claude/teses-guiadas
  printf 'ancestralidade: %s\n' "$?"
  git diff --name-status "origin/main...$b" -- src deploy tests docs
  git show "$b:pyproject.toml"
  git grep -n 'Route(' "$b" -- src/investir/web/app.py
done
git show -s --format='%h %p %s' 55c5c42 6506988 f8783c0
git diff --name-status 18fdbd0..8ce94eb -- deploy
git diff --name-status 8ce94eb..6eedb9d -- deploy
git log --oneline origin/radar/qualidade-conviccao..origin/claude/project-thread-9cuvz9
git log --oneline origin/claude/project-thread-9cuvz9..origin/claude/teses-guiadas
git rev-list --left-right --count origin/claude/teses-guiadas...origin/agente/9-estudar-referencias-de-equity-research-e
git diff --name-status origin/main...origin/agente/9-estudar-referencias-de-equity-research-e
```

O SHA de cada `refs/pull/N/head` coincide com o do ramo associado. #4 e #5 já aparecem em merges no histórico de `teses-guiadas` (`6506988` e `f8783c0`), fora de `main`. Os metadados das páginas públicas identificam #4 e #5 como mescladas e #1, #3, #6 e #11 como abertas. Para #2, a página exibiu o selo de aberta. A API REST pública atingiu o limite de requisições. [Refs de PR](evidencias/issue-8/pr-refs.txt) · [Evidência das páginas](evidencias/issue-8/pr-web.txt) · [Árvores e histórico](evidencias/issue-8/arvores.txt)

Os nomes dos testes adicionados e alterados por ramo constam no [diff Git capturado](evidencias/issue-8/git.txt). Eles cobrem cascata e integridade, análise e política RV, coletores e painel, pesquisa point-in-time e valuation, radar e triagem, e versões, registro e conflitos da oficina. Rodei `uv run pytest -q` no checkout de `teses-guiadas` e em worktrees destacadas dos demais ramos. O aviso de teste é a depreciação de `httpx` pelo `starlette.testclient`. [Saída resumida por SHA](evidencias/issue-8/pytest.txt)

## Inventário funcional para reaproveitar

Os caminhos nesta tabela são relativos a `src/investir/` em `9b2ceac`. As ferramentas MCP da pesquisa, radar e oficina são registradas pelas importações em `server.py`. As rotas são as registradas em `web/app.py:create_app`.

| Capacidade | Arquivo e ponto de entrada | MCP existente | Web |
| --- | --- | --- | --- |
| Radar, cartões por empresa, placar e triagem | `radar/coletor.py:rodar`, CLI `investir-radar`; `web/radar.py:tela, ideia, triagem`; `pesquisa/triagem.py:rodar` e `conviccao.py:medir` alimentam o radar | `radar_feed`, `radar_ideia`, `radar_triar`, `radar_promover`, `radar_vincular`, `radar_registrar`, `pesquisa_triagem` | GET `/radar`, `/radar/ideia/{id}`; POST `/radar/{id}/triagem` |
| Oficina de teses e evidência | `teses/oficina.py:criar, salvar, comentar, pedir_registro`, `teses/evidencia.py:verificar`, `teses/servico.py:visao, registrar_pendentes`; CLI `investir-teses` | `teses_guiadas`, `tese_guiada`, `tese_guiada_salvar`, `tese_guiada_comentar`, `tese_metricas`, `tese_trechos` | GET `/teses`, `/teses/{id}`, `/teses/{id}/editar`; POST `/teses/nova`, `/teses/{id}/salvar`, `/teses/{id}/comentar`, `/teses/{id}/registrar`. O POST de registro enfileira um pedido para a CLI. |
| DCF e reverso | `pesquisa/valuation.py:dcf, reverso, sensibilidade`, `pesquisa/dossie.py:montar`; CLI `investir-pesquisa dossie` | `pesquisa_dcf`, `pesquisa_reverso`, `pesquisa_dossie` usam o último pacote congelado | Sem rota dedicada. Resultados da triagem podem aparecer em `/radar`. |
| Ingestão CVM/SEC point-in-time | `pesquisa/cvm.py:ingerir, ingerir_todas` (DFP/ITR), `pesquisa/sec.py:ingerir` (Company Facts), `pesquisa/fatos.py:conhecidos, saldo, ttm, anuais`; CLI `investir-pesquisa ingerir` para pilotos ou `triagem --ingerir` para a cobertura CVM da triagem. CDA e 13F têm entradas próprias em `radar/coletor.py:rodar_cda, rodar_13f`. | `pesquisa_fatos` consulta fatos por data para pilotos. Sem ferramenta dedicada a disparar ingestão. | Sem rota de ingestão ou consulta genérica de fatos. `/teses/{id}` mostra verificações da oficina. |
| Taxa-base | `pesquisa/taxa_base.py:series_br, series_us, cagrs, margens_sustentadas, resumo` e `pesquisa/dossie.py:montar`; `investir-pesquisa taxa-base` prepara o corte CVM | `pesquisa_dossie` retorna `implicito`; `pesquisa_triagem` inclui comparação do crescimento implícito com taxa-base. Sem ferramenta exclusiva. | Sem rota dedicada. `/radar` consome a triagem. |
| Debate de pesquisa com árbitro mecânico | `pesquisa/debate.py:rodar, arbitrar, revisar`; `investir-pesquisa debate` valida hash do pacote e registra resultado. Para a oficina, `teses/servico.py:debater` e `teses/debate.py:rodar, julgar`, via `investir-teses debate`. | `pesquisa_debate` lê o último resultado. `tese_guiada` expõe a visão da oficina. `server.py:debate` lê a conversa histórica da memória. | `/teses/{id}` mostra o debate da oficina. Sem rota para executar modelos ou mostrar o debate do dossiê. |
| Memória auditável e cascata | `store.py:Store.append, verify_chain`, `cascade.py:propose`, `server.py:ritual_diario`; CLI `investir-ritual` | `ritual_diario`, `historico`, `verificar_integridade`, `registrar_tese`, `registrar_tese_empresa`, `contestar`, `revisar_tese`, `registrar_decisao` | GET `/memoria`, `/` e `/api/resumo`. O painel abre a memória somente para leitura. |
| Painel Starlette e renda variável | `web/app.py:main, create_app, Guarda.dispatch`, `web/auth.py:Verifier`, `rv/servico.py:RendaVariavel`; CLI `investir-web` | Sem ferramenta para servir o painel. Operações de domínio incluem `macro_atual`, `ver_politica`, `carteira_rv`, `estado_tese`, `acompanhamento` e `verificar_politica_rv`. | GET `/`, `/politica`, `/mercado`, `/ativo/{ticker}`, `/api/serie/{ticker}`, `/api/resumo`, `/saude`, mais Memória, Radar e Teses acima. |

Fontes de código e contratos. [Servidor MCP](https://github.com/caiooliveirac/investimentos/blob/9b2ceac/src/investir/server.py) · [Rotas](https://github.com/caiooliveirac/investimentos/blob/9b2ceac/src/investir/web/app.py) · [Pesquisa](STOCK_PICKING.md) · [Oficina](teses-guiadas.md) · [Radar](radar-fontes.md) · [Política RV](politica-renda-variavel.md)

## Dados persistidos e migração

Caminhos abaixo relativos a `$INVESTIR_HOME`, padrão `~/.investir` local. As units versionadas definem `/var/lib/investir`. A tabela descreve os contratos do código; conteúdo, volume, proprietários, esquema instalado e estado dos arquivos no VPS não foram verificados.

| Caminho | Esquema e conteúdo | Acesso e dependências |
| --- | --- | --- |
| `investir.sqlite` | `events(id, ts, type, author, ref, payload, prev_hash, hash)`, índice de tipo e triggers que bloqueiam UPDATE e DELETE. Guarda estado, macro, propostas, teses, contestações, decisões, políticas, resultados, revisões, operações, gatilhos e dossiês. | `store.py`; ritual, MCP e registrador de teses escrevem. Painel lê. IDs e bytes de payload estão ligados à cadeia de hashes. |
| `mercado.sqlite` | `ativos`, `precos`, `eventos_preco`, `fundamentos`, `tecnico`, `noticias`, `emissores`, `coletas` e `pontuacao` quando calculada. Journal DELETE. | `mercado/base.py`, `analise/adaptador.py`; mercado e pontuação escrevem. Painel, RV, radar, triagem e oficina leem. |
| `radar/radar.sqlite`, `radar/cache/` | WAL. `itens` com chave estável, estado e `tese_id`; `acoes`, `carteiras`, `coletas`; tabelas criadas pelas rotinas `ajustes`, `historico`, `reputacao` e, se usado X, `x_consumo`. Cache de coletas. | `radar/base.py`, `coletor.py`, `historico.py`, `discussoes.py`. Coletores, pesquisa, MCP e painel podem escrever. O vínculo de tese aponta para ID de evento de outro banco. |
| `pesquisa/pesquisa.sqlite` | Journal DELETE. `artefatos` por SHA-256, `emissores`, `fatos` com emissor, conceito, período, publicação, documento, artefato e localizador, `series` com proveniência; `carteiras_gestoras`, `sigilo_gestoras`, `cda_meses` quando a convicção é preparada. | `pesquisa/banco.py`, `conviccao.py`. A oficina lê os fatos. |
| `pesquisa/brutos/<prefixo>/<sha>`, `pesquisa/dossies/<ticker>/`, `pesquisa/triagem/` | Brutos indexados por hash, pacotes congelados e resultados de debate em JSON, resultados datados da triagem em JSON. A CDA de convicção pode guardar apenas hash e extrato. | `pesquisa/artefatos.py`, `cli.py`. Recoleta pode não reproduzir a versão original da fonte. |
| `teses/teses.sqlite`, `teses/artefatos/` | WAL. `teses`, `versoes`, `comentarios`, `debates`, `registros` com triggers de só acréscimo. Artefatos por hash, texto extraído e metadados JSON. | `teses/oficina.py`, `evidencia.py`, `servico.py`. Painel e MCP escrevem na oficina. O registrador escreve na memória e grava o ID de evento na oficina. |
| `estado.json`, `politica.json`, `universo.json`, `radar.json` | Estado financeiro pessoal, configuração de política, universo de mercado e configuração de fontes do radar. | `config.py`, `mercado/coletor.py`, `radar/coletor.py`. Em deploy, credenciais/configuração externa podem estar em `/etc/investir/web.env` e `/etc/investir/radar.env`. |

### Riscos e verificações antes de migrar

1. Criar snapshot privado e restaurável de todos os bancos, diretórios de evidência e JSONs, com uma fronteira coerente entre os bancos. Usar backup consistente SQLite ou snapshot com escritores coordenados. Copiar apenas o arquivo principal de um banco WAL ativo pode perder commits. Restaurar a cópia em ambiente isolado antes de qualquer mudança.
2. Preservar IDs, hashes, vínculos radar → memória e oficina → memória, registros pendentes, datas de publicação, arquivos de evidência e paths relativos. Conferir `PRAGMA integrity_check`, tabelas e índices reais, contagens por tipo, referências entre bancos e `Store.verify_chain()`. Comparar hashes dos dossiês e artefatos. `CREATE TABLE IF NOT EXISTS` não ajusta uma tabela preexistente com colunas incompatíveis.
3. Testar com as identidades e permissões das units. Em `teses/evidencia.py:_ro`, o fallback imutável só é tentado sem arquivo `-wal`; se a leitura falhar e um WAL existir, o banco fica indisponível para a evidência. O painel tem escrita nos subdiretórios radar e teses. A oficina registra tese e contestações antes de anotar a conclusão no próprio banco, em commits separados. Interrupção nessa janela exige conferir memória e fila juntas antes de repetir um pedido.
4. Confirmar a configuração de fontes antes de retomar timers. O README descreve X fora da operação padrão, mas `radar/coletor.py:rodar_discussoes` tem caminho pago condicionado a `INVESTIR_X_BEARER` e teto. Preservar custo zero sem aprovação e manter credenciais e dados pessoais fora do Git. Os debates via CLI também dependem dos executores Claude/Codex e foram inspecionados apenas no código e na suíte.
5. Validar a volta ao snapshot e testar a leitura do esquema restaurado antes da promoção. O script de atualização testa o checkout candidato antes de trocar o código. Essa etapa não inclui cópia dos dados reais nem rollback automático após a troca. [Units e atualização](https://github.com/caiooliveirac/investimentos/tree/9b2ceac/deploy) · [Backup SQLite](https://sqlite.org/backup.html) · [SQLite WAL](https://sqlite.org/wal.html)

## Reconciliação proposta

- **Pesquisa e implementação podem seguir empilhadas em `9b2ceac`.** Uma PR de reconciliação para `main` deve preservar a linhagem e demonstrar que o conteúdo final inclui os cinco ramos funcionais e a oficina. Após revisão, retargetar as PRs empilhadas para a base consolidada. A pesquisa t2 entra como documentação, pelo próprio PR ou na reconciliação caso ainda esteja pendente.
- **Antes de qualquer promoção**, a pessoa com acesso ao VPS deve identificar o HEAD e os timers com os comandos de leitura da auditoria. Compare o SHA observado com a candidata usando `git merge-base --is-ancestor "$sha_producao" "$sha_candidato"` e `git diff "$sha_producao" "$sha_candidato" -- src deploy` quando ambos os objetos estiverem disponíveis. Caso haja commits exclusivos do servidor, preserve e revise essas mudanças antes de aprovar a candidata. Se o checkout seguir divergente ou o SHA continuar desconhecido, mantenha a reconciliação como base de desenvolvimento.
- **Definir o significado de `producao` antes de recriar a ref.** Se a equipe mantiver o deploy por pull, reservar essa ref para o SHA explicitamente aprovado e verificar o alvo efetivo do atualizador antes da promoção. Se escolher outra ref, alinhar `INVESTIR_BRANCH` e o runbook numa mudança autorizada. Em ambos os casos, o SHA auditável da promoção e o plano de restauração devem acompanhar a aprovação.

### Alternativas descartadas

- Partir de `main` agora exigiria reintegrar o painel, o radar, a pesquisa e a oficina antes de trabalhar nas extensões.
- Integrar #1–#6 separadamente duplicaria deltas que já compartilham ancestrais. Uma reconciliação que preserve os merges existentes mantém a origem das mudanças verificável.
- Recriar `producao` apontando para `main` ou `teses-guiadas` por inferência pode acionar o atualizador e trocar uma versão cujo código e dados ainda não foram comparados.

Os limites de produto continuam sendo somente leitura financeira, credenciais fora do código, custo zero sem aprovação, rastreabilidade de entradas e opção de aguardar. [SPEC.md](../SPEC.md)
