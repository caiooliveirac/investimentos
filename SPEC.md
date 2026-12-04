# Investir — especificação (v0.1)

Documento de decisões (fonte da verdade sobre escolhas e porquês):
https://claude.ai/artifact/VDrV3aB673QWXUAxYzLijC

## Princípios invioláveis

1. **Somente leitura no mundo financeiro.** Nenhum módulo envia ordens. Teste `test_nenhuma_ferramenta_de_ordem` impede ferramentas MCP com nomes de execução.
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

SQLite só de acréscimo (triggers bloqueiam UPDATE/DELETE) com cadeia de hashes.
Tipos: `estado`, `macro`, `proposta`, `tese`, `contestacao`, `decisao`, `politica`, `resultado`, `revisao`, `operacao`, `gatilho`, `dossie`.
Contestações e decisões referenciam o evento-alvo (`ref`).

## Ferramentas MCP (fase 1)

`macro_atual`, `ver_politica`, `ritual_diario`, `registrar_tese`, `contestar`, `revisar_tese`, `debate`,
`registrar_decisao`, `historico`, `verificar_integridade`.

Pesquisa de empresas (ver `docs/STOCK_PICKING.md`): `registrar_tese_empresa`, `pesquisa_fatos`, `pesquisa_dossie`,
`pesquisa_dcf`, `pesquisa_reverso`, `pesquisa_debate`, `pesquisa_falsificadores`. Tese v2 nunca fica apta sem verificação.

Renda variável (ver `docs/politica-renda-variavel.md`): `registrar_operacao`, `carteira_rv`, `estado_tese`,
`acompanhamento`, `verificar_politica_rv`. A cascata ganhou a regra `3a-satelite` antes do núcleo.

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
- [ ] Verificação automática de segredos no repositório.
- [ ] Agendamento diário via launchd.
