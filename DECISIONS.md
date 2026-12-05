# Registro versionado de decisões do Investir

Este é o registro de decisões vigente no Git. As regras únicas para trabalhar
no repositório estão em [AGENTS.md](AGENTS.md). Cada entrada remete ao detalhe,
sem substituir os documentos históricos. Datas são as do registro ou da decisão
documentada; estados de propostas e esperas são intencionais.

O [artefato externo](https://claude.ai/artifact/VDrV3aB673QWXUAxYzLijC)
originalmente citado em [SPEC.md](SPEC.md) **não é acessível aos agentes**.
Seu conteúdo **não foi reconstruído nem inventado**. O que consta aqui vem
apenas dos documentos, Git e evidências verificáveis, incluindo as partes da M3
já integradas na base de trabalho. Não é a memória financeira pessoal.

## Histórico verificável

| Data | Decisão / estado | Por quê | Detalhe |
|---|---|---|---|
| 2026-12-04 (registro histórico) | Manter cascata determinística: dívida cara, reserva, satélite elegível, núcleo e aguardar; leitura financeira sem execução. | Decisões reproduzíveis, proteção patrimonial e trilha de auditoria. | [SPEC v0.1](SPEC.md), [política de RV](docs/politica-renda-variavel.md), [metodologia](docs/metodologia-renda-variavel.md). |
| 2026-12-04 (registro histórico) | Memória de decisões em SQLite de só acréscimo e cadeia de hashes; oficinas e propostas não executam operações. | Preservar decisões e impedir reescrita silenciosa. | [SPEC](SPEC.md#memória-storestore), [oficina](docs/teses-guiadas.md). |
| 2026-12-04 | ADR 001: aproveitar a linhagem existente das teses em vez de reaplicar ramos funcionais separadamente; comparar conteúdo e dados antes de promover. Estado histórico: proposta; reconciliação atualizada na M3. | Evitar deltas duplicados e perda de autoria ou de dados. | [ADR 001](docs/terminal-research/adr/001-base-e-reconciliacao.md), [auditoria #8](docs/auditoria-2026-12.md), [matriz atual](docs/governanca/ramos.md). |
| 2026-12-04 | ADR 002: separar persistência do terminal, fila gravável e memória; artefatos ligados por hash, sem escrever automaticamente na memória. | Isolamento, evidência consultável e preservação do livro de decisões pessoais. | [ADR 002](docs/terminal-research/adr/002-persistencia-do-terminal.md). |
| 2026-12-04 | ADR 003: modelos desligados por padrão; isolamento do leitor de fonte externa, validação mecânica e registro de chamadas; confirmar autorização de assinaturas. | Custo previsível, conteúdo externo não confiável, resultado determinístico com lacunas. | [ADR 003](docs/terminal-research/adr/003-modelos-e-isolamento.md). |
| 2026-12-04 | Priorizar saúde e uso cotidiano antes de expandir IA; versões e metas verificáveis em ciclos pequenos. | Mais confiabilidade e evidência, não apenas mais agentes ou telas. | [diagnóstico](docs/roadmap/diagnostico.md), [debate](docs/roadmap/debate.md), [visão e metas](docs/roadmap/visao-e-metas.md), [roadmap](docs/roadmap.md), [missões](docs/missoes-propostas.md). |
| 2026-12-05 | M1: distinguir última tentativa de último sucesso; falhas, parciais e dados antigos não renovam frescor. | Vida do processo não garante dado válido; nota antiga não autoriza RV. | [saúde operacional](docs/saude-operacional.md), [evidências M1](docs/evidencias/issue-70/README.md). |

## M3 (#83)

| Data | Decisão / estado | Por quê | Detalhe |
|---|---|---|---|
| 2026-12-05 | Acréscimo da memória atômico: reservar escrita com BEGIN IMMEDIATE antes de ler último hash, em uma transação; timeout explícito, journal e SQL histórico preservados. Implementado na t1. | Dois processos não podem encadear novos eventos ao mesmo predecessor; sem migração ou perda dos legados. | [provas t1](docs/evidencias/issue-83/t1/README.md), `src/investir/store.py`. |
| 2026-12-05 | Registro de tese idempotente por origem/versão, contestações por referência/pacote/papel e aceite recuperável; versão explícita inexistente recusada. Implementado na t1. | Retomar após interrupção entre bancos sem repetir tese/objeções ou trocar o debate original. | [provas t1](docs/evidencias/issue-83/t1/README.md), `src/investir/teses/servico.py`. |
| 2026-12-05 | Estado da memória distingue cinco estados exatos (`ausente`, `vazia`, `integra`, `adulterada`, `ilegivel`); apenas `integra` recebe selo positivo. `GET /saude` (200 `ok`) é vida; `GET /saude/pronto` (200 `pronto` ou 503 `não pronto`) é prontidão local pública sem dados nem criação de bases; `/saude/detalhe` e `/api/saude` seguem autenticadas. Removido `immutable`, mantidos journals históricos com timeouts explícitos e fechamento de conexões. Implementado na t2 e validado/reforçado na t5. | Ausência não é integridade comprovada; leitores precisam dos commits atuais sem vazar dados em sondas públicas nem exibir dados adulterados. | [provas t2](docs/evidencias/issue-83/t2/README.md), [saúde operacional](docs/saude-operacional.md), `src/investir/web/dados.py`, `src/investir/saude.py`. |
| 2026-12-05 | Atualizador testa candidato sem privilégio e usa a CLI `investir-copia` (`snapshot`, `verificar`, `restaurar --offline --somente-invalidos`, nunca `--permitir-perda-eventos`) para snapshot SQLite consistente, manifesto verificável, restauração offline e recuperação seletiva de versão, serviços e bases. Memória mais nova não é descartada automaticamente. Implementado na t3 e validado/reforçado na t5 (preservação de dono nos auxiliares WAL sob root), aceito em sandbox. | Teste prévio só não basta; falha pós-instalação não pode apagar novos eventos nem deixar versão quebrada ativa ou auxiliares WAL pertencentes a root. | [provas t3](docs/evidencias/issue-83/t3/README.md), `src/investir/copia.py`, `deploy/investir-atualizar.sh`. |
| 2026-12-05 | Regras únicas versionadas; check de espaços/segredos e suíte no PR para main (cota Free; PRs de partes têm checagem local/orquestrada); revisão independente. | Regras auditáveis por máquina e Git com custo controlado. | [AGENTS.md](AGENTS.md), [workflow](.github/workflows/pr.yml), [provas t4](docs/evidencias/issue-83/t4/README.md). |
| 2026-12-05 | Sem autorização clara, desativar Fundamentus (`INVESTIR_FUNDAMENTUS_AUTORIZADO=1`), preço Yahoo da pesquisa (`INVESTIR_YAHOO_AUTORIZADO=1`) e benchmark Yahoo do histórico do Radar (`INVESTIR_RADAR_YAHOO_AUTORIZADO=1`, adicionado na t5 preservando CDA/CVM/CDI); brapi ainda não integrado, condicionado aos termos e cota. | Acesso público não implica licença de coleta; não converter lacuna em dado válido. | [termos e fronteiras](docs/governanca/termos-de-fontes.md). |

### Divergência conhecida da main

A [ADR 004 de inteligência de gestoras](https://github.com/caiooliveirac/investimentos/blob/a0f47ea/docs/terminal-research/adr/004-inteligencia-de-gestoras.md)
(2026-12-04) está em `origin/main` no commit `a0f47ea`, mas não no checkout
da M3/t4 (`c9af600`). Define registro de permissões e retenção, rankings por mandato
e teses/catalisadores apoiados no terminal e em evidência. Motivo: não misturar
triagem mutável com documento versionado nem atribuir tese/evento sem prova.
O registro preserva essa decisão histórica **sem copiar a ADR de outra ref nem
declarar suas implementações presentes na M3**. Conferir na conciliação:
`git show origin/main:docs/terminal-research/adr/004-inteligencia-de-gestoras.md`.
O [mapa de ramos](docs/governanca/ramos.md) detalha a divergência.

## Esperas explícitas (2026-12-05)

- **Licença — aguarda escolha do Caio.** Não criar `LICENSE` nem inserir campo
  de licença em `pyproject.toml`; não escolher MIT por omissão. Preservar
  as licenças de componentes existentes (ex.: biblioteca de gráficos).
  [Levantamento anterior](docs/missoes/issue-7/t2.md).
- **Destino dos ramos — aguarda mantenedor.** Não eliminar, mover ou reaplicar
  ramos por nome; analisar sobreposições e precedência das missões paralelas
  com a main atual. [Matriz e destinos propostos](docs/governanca/ramos.md).
- **Termos — aguarda mantenedor/operador.** Autorização expressa de Fundamentus
  e Yahoo antes de qualquer liberação de coleta (inclusive o histórico do Radar,
  agora protegido por padrão via `INVESTIR_RADAR_YAHOO_AUTORIZADO`). Cota e
  condições da brapi antes de implementar. [Avaliação](docs/governanca/termos-de-fontes.md).
- **VPS — aguarda operador.** Confirmar SHA efetivo, alvo da atualização,
  `systemd-analyze verify`, timers, caminhos/modos, runuser e Python, saúde
  autenticada, vida/prontidão, contagem e cadeia de eventos, compatibilidade de
  bancos/auxiliares, disponibilidade/espaço/retenção de snapshots, primeiro
  ciclo automático e exclusividade de escritores em eventual restauração.
  Não induzir falhas na VPS; não confundir prova em sandbox com aceite real.
  [Checklist de t3](docs/evidencias/issue-83/t3/README.md#limites-e-conferências-pendentes-do-operador),
  [diagnóstico](docs/roadmap/diagnostico.md#conferência-na-produção--não-verificado-daqui).
- **Check do PR final para main e aceite operacional — pendentes.** A revisão
  independente t5 está registrada em [revisão M3](docs/evidencias/issue-83/revisao/README.md);
  a promoção à `main` ainda depende do PR final reconciliado com `origin/main`
  (checks hospedados verdes) e posterior conferência operacional na VPS.
