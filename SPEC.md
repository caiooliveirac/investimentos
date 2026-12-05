# Investir — especificação (v0.1)

Referência histórica ao documento de decisões originalmente citado:
https://claude.ai/artifact/VDrV3aB673QWXUAxYzLijC

Esse artefato externo não é acessível aos agentes; seu conteúdo não foi
reconstruído nem inventado. [DECISIONS.md](DECISIONS.md) é o registro versionado
vigente de escolhas, porquês e esperas verificáveis; [AGENTS.md](AGENTS.md) é a
fonte única das regras de trabalho.

## Princípios invioláveis

1. **Somente leitura no mundo financeiro.** Nenhum módulo envia ordens, pagamentos ou transferências, nem acessa credenciais de corretora. Escritas locais somente explícitas e auditáveis (memória, dados de entrada, triagem, oficina e pedidos). Teste `test_nenhuma_ferramenta_de_ordem` impede ferramentas MCP com nomes de execução.
2. **Credenciais fora do código.** Tokens em Keychain ou `.env` (ignorado pelo Git). Dados pessoais em `$INVESTIR_HOME` (padrão `~/.investir`).
3. **Custo zero por padrão.** Qualquer serviço pago exige aprovação explícita do Caio.
4. **Determinismo e auditoria.** O motor é função pura do estado + política; cada proposta guarda o hash das entradas e a versão da política.
5. **Não forçar operações.** "Aguardar" é saída válida.

## Cascata (motor `cascade.propose`)

| Ordem | Regra | Condição | Destino |
|---|---|---|---|
| 0 | dados velhos | idade dos dados macro > `max_data_age_days` | alerta, nenhuma alocação |
| 1 | `1-divida-cara` | rotativo/cheque especial, ou CET anual > Selic × (1 − IR) + margem | amortizar, maior CET primeiro |
| 2 | `2-reserva` | reserva < meses-alvo × despesas essenciais | completar reserva |
| 3a | `3a-satelite` | tese apta (contestada, 24h, nota ≥ 0,70, sem alerta bloqueante) e satélite abaixo de 20% | até 30% do aporte, dentro dos limites de posição e setor |
| 3 | `3-nucleo` | sobra ≥ aporte mínimo | classes abaixo do alvo, proporcional ao déficit |
| 4 | `4-aguardar` | sobra < aporte mínimo ou sem núcleo | Tesouro Selic / conta remunerada |

## Memória (`store.Store`)

SQLite só de acréscimo (triggers bloqueiam UPDATE/DELETE) com cadeia de hashes e acréscimo atômico entre processos (`BEGIN IMMEDIATE`).
Tipos: `estado`, `macro`, `proposta`, `tese`, `contestacao`, `decisao`, `politica`, `resultado`, `revisao`, `operacao`, `gatilho`, `dossie`.
Contestações e decisões referenciam o evento-alvo (`ref`).
No painel e na saúde operacional, a integridade distingue exatamente cinco estados (`EstadoMemoria`):
`ausente`, `vazia`, `integra`, `adulterada` e `ilegivel` — apenas `integra` recebe selo positivo.
Snapshots verificáveis e restauração offline protegida usam a CLI `investir-copia` (`snapshot`, `verificar`, `restaurar`).

## Ferramentas MCP (fase 1)

`macro_atual`, `ver_politica`, `ritual_diario`, `registrar_tese`, `contestar`, `revisar_tese`, `debate`,
`registrar_decisao`, `historico`, `verificar_integridade`.

Pesquisa de empresas (ver `docs/STOCK_PICKING.md`): `registrar_tese_empresa`, `pesquisa_fatos`, `pesquisa_dossie`,
`pesquisa_dcf`, `pesquisa_reverso`, `pesquisa_debate`, `pesquisa_falsificadores`. Tese v2 nunca fica apta sem verificação.

Renda variável (ver `docs/politica-renda-variavel.md`): `registrar_operacao`, `carteira_rv`, `estado_tese`,
`acompanhamento`, `verificar_politica_rv`. A cascata ganhou a regra `3a-satelite` antes do núcleo.

## Painel web (contrato atual na base M3)

Consultas GET/HEAD, com autenticação Access e memória/terminal em somente leitura:
`/`, `/dados`, `/memoria`, `/politica`, `/mercado`, `/ativo/{ticker}`, `/api/resumo`,
`/api/serie/{ticker}`, `/radar` e detalhe, `/teses` e detalhe/edição,
`/explorador`, `/explorador/tema/{slug}`, `/explorador/no/{no_id}`,
`/explorador/relacao/{id}`, `/evidencia/{id}`, `/desk`, `/desk/descobrir`,
`/desk/{id}`, `/empresas`, `/empresas/{ticker}`. `/research` e `/patrimonio` redirecionam;
`/catalisadores` e `/laboratorio` são áreas anunciadas na base desta missão.
`/sw.js` serve o service worker.

POSTs são exceções locais: `/dados`, `/radar/{id}/triagem`, `/teses/nova`,
`/teses/{id}/salvar`, `/teses/{id}/comentar`, `/teses/{id}/registrar` e `/desk/pedir`.
Exigem autenticação e mesma origem; não relaxar essas guardas nem as permissões
dos bancos. O registro enfileirado é escrito na memória pelo trabalhador, não pela
rota. `GET /saude` (200 `ok`, vida) e `GET /saude/pronto` (200 `pronto` ou 503
`não pronto`, prontidão local sem dados nem criação de bases) são públicos;
`/saude/detalhe` e `/api/saude` são autenticadas e não expõem dados pessoais. Ver
[README](README.md#painel-web-leitura-financeira-escritas-locais-limitadas) e
[contrato de saúde](docs/saude-operacional.md).

## Critérios de aceitação da fase 1

- [x] Ritual reprodutível: mesma entrada, mesma saída (`test_deterministico`).
- [x] Dívida acima da Selic líquida recebe aporte antes de investimento (`test_avalanche…`, `test_cartao…`).
- [x] Reserva abaixo do alvo vem antes do núcleo (`test_reserva_vem_antes_do_nucleo`).
- [x] Dados macro velhos geram alerta em vez de decisão (`test_dados_velhos…`).
- [x] Memória só de acréscimo e verificável (`test_store_e_so_de_acrescimo`, `test_cadeia_detecta_adulteracao`).
- [ ] Coletor BCB validado contra a API real (requer rodar no Mac; rede da nuvem bloqueia).
- [ ] Importador do extrato de posição da B3 confere com a Área do Investidor em até 0,5%.
- [ ] Coletor brapi com cache respeitando 1.000 req/mês.
- [ ] MCP funcionando no Claude Desktop e em mais um cliente (ChatGPT ou Hermes).
- [x] Verificação local de segredos e diffs (M3/t4: `scripts/checar_pr.py`).
- [ ] Check hospedado de PR: workflow versionado aguarda autorização; verificar cobertura do orquestrador ou obter autorização do mantenedor antes da integração.
- [ ] Agendamento diário via launchd.
