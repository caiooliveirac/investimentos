# Roadmap de fronteira — Investir

Data da decisão: 05/12/2026 · missão #43, issue #65; conferência de fatos e critérios na issue #67 ([revisão independente](roadmap/debate.md#revisão-independente)).

## História

Este é o primeiro mapa único de prioridades, não uma substituição dos documentos históricos. Eis onde o plano vivia até aqui:

| Origem | O que guardar da história |
|---|---|
| [SPEC.md](../SPEC.md) v0.1 | Fase 1: cascata, memória, MCP, princípios invioláveis e critérios originais (alguns ainda abertos). Não é uma especificação completa do sistema atual. |
| [Auditoria de dezembro de 2026](auditoria-2026-12.md) | Retrato de branches e da produção anterior à reconciliação. Recomendou a linhagem de teses guiadas como base. Os bloqueios históricos de integração não devem ser repetidos como se ainda fossem atuais. |
| [Matriz de 15 capacidades](referencias-e-gaps.md#5-matriz-de-gaps-15-capacidades--investir-atual--referências), §5 | Referências e comparação do momento pré-terminal; abriu caminho para grafo, descoberta, análise setorial, diff, catalisadores, insiders, forense, dados alternativos, revisões de expectativas, replay, backtest, simulação, calibração, atribuição e voz. Não significa que as 15 capacidades foram entregues. |
| [Arquitetura do terminal](terminal-research/arquitetura.md), especialmente §8 | A #7 desenhou o terminal em entregas sequenciais. Preservar contratos de evidência, grafo, separação de fato/inferência, CLI/MCP, isolamento e custo. Entregas 1 e 2 são base do próximo ciclo; entregas 3–6 e fase 2 são backlog sujeito às prioridades abaixo. |
| [Missão #7, t1–t4](missoes/issue-7/) | [Auditoria](missoes/issue-7/t1.md), [referências](missoes/issue-7/t2.md), [fontes](missoes/issue-7/t3.md), [especificação](missoes/issue-7/t4.md). Pesquisas e decisões anteriores continuam acessíveis. |
| [Revisão do terminal](terminal-research/revisao.md), §7 a §9 | Concilia pendências da #7 e correções da #25, com provas e limites; não duplicar missões concluídas. Esta nova priorização resolve o que ficou por ligar, não volta ao ponto zero. |

**Marcos já entregues no Git:** a missão #7 teve PRs #12 (auditoria), #11 (referências), #13 (fontes), #15 (arquitetura), #17 (grafo/evidência), #19 (descoberta) e #21 (painel), corrigidas pela revisão #22 e integradas pela PR #24 (`e0feb68`); consta no [registro da revisão](terminal-research/revisao.md#1-veredito-por-pr). A base inclui a pesquisa CVM/SEC, DCF reverso, radar, teses guiadas e renda variável oriundos do trabalho #1–#6 (ver [auditoria](auditoria-2026-12.md) e [arquitetura §1](terminal-research/arquitetura.md#1-base-de-desenvolvimento-e-reconciliação-de-16)). A #25 entregou PR #30 (CLI de leitura, nomes MCP, teto sequencial/fallback), #31 (pedido no painel), #32 (trabalhador e timer), revisão #33 e integração #35 (`6b708a8`); #36 ajustou teste de permissão quando root. Também entraram #29 (ícone/PWA) e #1 (`fc27eac`, Meus dados e PWA). Tudo isso é distinguível no histórico e no código (`src/investir/{pesquisa,radar,teses,terminal,web}/`, `deploy/`); presença na VPS e utilização com dados do Caio **não verificadas daqui**. #59 e #60 já corrigem o histórico CDA na referência local da main; a base da missão #43 ainda não os inclui (ver [diagnóstico](roadmap/diagnostico.md)). Reconciliar no PR final, não reaplicar consertos nesta revisão documental.

## Direção

Leia [visão e metas](roadmap/visao-e-metas.md) para saber o resultado esperado e [diagnóstico](roadmap/diagnostico.md) para saber o que realmente temos. As duas propostas ([engenharia](roadmap/propostas/proposta-codex.md) e [produto](roadmap/propostas/proposta-gemini.md)) foram confrontadas no [debate](roadmap/debate.md).

**Decisão:** priorizar utilidade em produção sobre novas capacidades. Quanto maior o impacto para o uso diário e menor o esforço e o risco, mais cedo; trabalhos de segurança/recuperação entram antes de ações que aumentem escrita ou gasto, ainda que não sejam vistosos. Evitar uma grande limpeza antes de entregar. Sem mudança de stack. A ordem é de dependência e aceitação, não de quantidade de agentes. Um problema resolvido só no código não encerra uma missão operacional: precisa de prova de execução ou status "aguardando confirmação em produção".

### Agora — semanas 1–10 (operação e segurança)

| Iniciativa | Impacto | Esforço | Risco | Como medir | Missão ligada |
|---|---|---|---|---|---|
| 1. Hoje com ritual, satélite visível, notas automáticas e saúde honesta das coletas | Muito alto: patrimônio e mercado voltam a ser úteis todos os dias | M | Médio: dados antigos podem gerar falsa segurança | 7 dias de ritual válido com dados completos; 5 pregões seguidos de notas com insumos válidos; teste de estado antigo/parcial, satélite e falha visível; saúde protegida | [M1](missoes-propostas.md#m1--hoje-vivo-e-coletas-visíveis) |
| 2. Fontes e universo vivos: CDA, 13F/SEC, carga BR/EUA e cadeias | Muito alto: Radar e Desk deixam de depender de carga manual | M | Médio: atraso/sigilo, acesso SEC e fonte fora do ar | Regressão de republicação/sigilo, consulta agregada e tela do radar, duas cargas BR/EUA sem perda de cobertura válida | [M2](missoes-propostas.md#m2--radar-e-universo-com-dados-vivos) |
| 3. Deploy recuperável, memória concorrente segura, regras e documentação | Alto: reduz regressões e retrabalho de vários agentes; porta para novas escritas e modelos | G | Médio-alto: dados históricos e deploy | Restauração/rollback em sandbox, 50 registros concorrentes íntegros, recusa de versão inexistente, testes não root e regras/decisões registradas no Git | [M3](missoes-propostas.md#m3--entregar-sem-perder-a-memória) |
| 4. Primeiro modelo em produção, com orçamento diário compartilhado e isolamento | Muito alto: uso real da capacidade que já existe, sem surpresa no custo | G | Alto: gastos, dados e serviço de terceiros | Uma investigação autorizada registrada; teste de reserva concorrente e acesso negado a dados pessoais; fallback sem modelo | [M4](missoes-propostas.md#m4--ligar-modelos-com-travas) |

M1 começa já; M2 e M3 podem ser fatiadas e organizadas em frentes não sobrepostas **após** a entrega testada do contrato de estados e saúde da M1. Os dias de medição em produção podem correr em paralelo. Não condicionar a operação do ritual à decisão de licença ou à limpeza de todas as branches. A ativação em M4 é uma porta: sem dados conferidos, integridade/recuperação demonstradas (M3), limites, isolamento e autorização, não ligar sequer temporariamente. As dependências detalhadas e as exceções de aceite estão nas missões.

### Depois — meses 2–4 (jornadas completas)

| Iniciativa | Impacto | Esforço | Risco | Como medir | Missão ligada |
|---|---|---|---|---|---|
| 5. Pergunta → candidatos → fatos oficiais → ficha de pesquisa e DCF reverso | Muito alto: Desk útil para estudar empresas reais no BR/EUA | G | Médio-alto: dados atrasados, moeda e vieses históricos | Dois emissores além dos pilotos com pacote/DCF reproduzíveis quando elegíveis; lacunas explícitas nos demais; 12 perguntas com filtros validados e rastreáveis ou pedido de esclarecimento; nenhum dado posterior em consulta histórica suportada (recusar a que não puder ser reconstruída) | [M5](missoes-propostas.md#m5--pesquisa-com-provas-no-brasil-e-nos-eua) |
| 6. Radar/Explorador → Oficina → debate → registro; painel usável no celular | Alto: reduz dependência do desenvolvedor para usar o produto | G | Médio-alto: fontes externas, escrita local, tese v2 e versões | Duas jornadas completas sem terminal, sem duplicar tese; referência passiva comparável ou falta declarada; menu 390 px acessível | [M6](missoes-propostas.md#m6--do-sinal-à-tese-sem-ssh) |

### Mais tarde — meses 4–6, só com os pré-requisitos aceitos (fronteira útil)

| Iniciativa | Impacto | Esforço | Risco | Como medir | Missão ligada |
|---|---|---|---|---|---|
| 7. "O que mudou?" — diff de documentos, leitura por seções e banca cega de três fornecedores | Alto: menos trabalho braçal e mais contraditório com evidência | G | Alto: citações fora de contexto, custo, acesso a modelos | Comparação BR/EUA e avaliação de ao menos 20 afirmações contra método anterior; nenhum fato aceito sem prova contextual; custo contabilizado | [M7](missoes-propostas.md#m7--ler-o-que-mudou-e-comparar-os-modelos) |
| 8. Catalisadores úteis e um piloto setorial ligado a tese existente | Alto quando há teses ativas; não vale como vitrine | M | Médio: eventos inferidos confundidos com confirmados, métricas setoriais erradas | Calendário com datas/fontes ligadas a teses e um contrato de KPI setorial testado | [M8](missoes-propostas.md#m8--acompanhar-o-que-pode-mudar-uma-tese) |

Escala: P = pequena (recorte de poucos dias), M = média (vários pontos, uma rodada), G = grande (contratos e mais de uma PR revisada; dividir entregas, não fazer PR gigante). Estimativas relativas, não cronograma fechado. Risco inclui segurança financeira, privacidade, indisponibilidade, qualidade de dados e retrabalho; "alto" exige etapa de revisão antes de ativar. Impacto tem como referência as cinco metas, não número de funcionalidades.

M5 pode avançar no caminho sem IA enquanto o primeiro fornecedor é autorizado; M6 só abre debate real com dois fornecedores autorizados. M8 depende da versão documental da M7, não da vitória ou mesmo disponibilidade da banca de três. Não declarar aceite real se a respectiva demonstração estiver pendente.

## Não fazer agora

- **Nunca:** ordens automáticas, chaves de corretora para escrita ou execução de pagamentos. Registrar uma decisão/operação já feita é memória, não instrução de execução.
- **Novas escritas de patrimônio pelo painel:** manter registro manual via MCP existente (`src/investir/server.py`) neste ciclo; só estender após M3 e uso comprovado da oficina, com fila e confirmação humana (não dar escrita direta ao painel). Não criar edição de toda a política, importador da B3 ou integração brapi só para fechar checklist antigo.
- **Laboratório/backtest, simulação, calibração probabilística formal e atribuição de retorno:** ficam para fase posterior à base point-in-time completa, universo histórico incluindo deslistadas, custos, dividendos/câmbio e resultados realmente registrados. Porte EUA descritivo, universo da última carga, CDA republicada e insumos do DCF sem corte histórico completo não permitem reconstruir com segurança tudo o que se sabia no passado ([diagnóstico §4](roadmap/diagnostico.md#4-o-que-os-documentos-dizem-que-existe-e-não-existe-e-o-contrário)). Revisões de expectativas, exposição macro, custo de oportunidade e alertas sofisticados da fase 2 aguardam essa base ou casos reais.
- **Sete módulos de análise setorial de uma vez, Form 4/VLMO (negociações de administradores), forense contábil e dados alternativos indiscriminados:** um piloto em M8; reavaliar os demais com uma pergunta real, licença e fonte apropriada. Catálogo permanece em [fontes públicas](fontes-publicas.md); não comprar consenso/transcrição/dados pagos, nem ativar coleta paga X sem autorização/custo-benefício. Não confundir fonte pública com licença de redistribuição.
- **Reescrita em SPA, microsserviços ou Postgres; fusão de sete SQLite, todos os artefatos e todos os modelos de tese:** preferir ajustes localizados com testes e compatibilidade. Decidir regime de journal por prova de concorrência/permissão, não por uniformidade; nenhum limite arbitrário de linhas por arquivo. Não abolir v2 histórica nem enfraquecer seus bloqueios.
- **"Todos os testes <15s", 100% de CLIs/MCPs cobertos como meta isolada, deletar branches por contagem:** medir com `pytest --durations` e fechar regressões relevantes no trabalho correspondente; reconciliar ramos com mudanças úteis e aprovação antes de qualquer remoção. Preservar revisões e histórico.
- **Banca de três modelos em todas as consultas, leitura de tudo todo dia, ou acesso de agentes a arquivos pessoais:** M4 começa pequeno e M7 testa benefício marginal. Sem confirmação das condições de fornecimento e orçamento, modo determinístico permanece.
- **Gamificação de quantidade de triagem ou recompensa por negociar:** não é critério de sucesso; reduzir pressão, preservar aprendizado. Briefing por voz pode resumir evidências e lacunas depois de M7/M8, não criar assistente de negociação.

## Como fazer o roadmap sair do papel

Disparar as [missões prontas](missoes-propostas.md) pelo identificador estável M1–M8, começar pela M1, e manter no máximo uma integração ativa por arquivo compartilhado. Para cada missão: tirar linha de base, demonstrar com fixtures e testes, revisar independentemente, integrar em rodadas pequenas; o operador confere versão, serviços, agregados e tela autenticada depois do deploy. A atualização automática está em `deploy/investir-atualizar.sh`; não pular suas verificações nem fazer deploy manual. Registrar evidência sem dados pessoais em `docs/evidencias/issue-<n>/`. Voltar aqui após cada aceite, registrar data/PR e ajustar prioridades se a meta falhar; não reescrever os documentos de história.

[Diagnóstico](roadmap/diagnostico.md) · [Visão](roadmap/visao-e-metas.md) · [Debate](roadmap/debate.md) · [Missões](missoes-propostas.md)
