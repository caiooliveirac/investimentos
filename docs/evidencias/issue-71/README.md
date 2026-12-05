# Issue #71 (M1 / #70 t1) — Hoje

Evidências de um ambiente descartável, com dados inteiramente artificiais.
O painel foi servido em loopback, em modo local de desenvolvimento; o script
criou todos os arquivos e o SQLite em um `INVESTIR_HOME` temporário. Nenhuma
consulta ao BCB real nem ao mercado, nenhuma operação financeira.

## Capturas

| Cenário | Resultado no Hoje | Evidência |
|---|---|---|
| Sem arquivo de estado | Aguardando seus dados; link para preencher; nenhuma alocação | [ausente.png](ausente.png) |
| Rascunho com renda, mas sem faturas e outros gastos | Dados incompletos; lista de lacunas; nenhuma alocação | [parcial.png](parcial.png) |
| Estado completo salvo depois da proposta | Aguardando o ritual; data da última rodada, acesso à Memória; sem alocações antigas | [aguardando-ritual.png](aguardando-ritual.png) |
| Proposta do dia anterior, macro ainda válido | Proposta vencida; sem alocações antigas | [proposta-vencida.png](proposta-vencida.png) |
| Leitura macro da proposta passa do limite | Macro vencido; referência da leitura; sem alocações antigas | [macro-vencido.png](macro-vencido.png) |
| Rodada válida com tese artificial apta | Proposta atual; satélite e núcleo juntos: R$ 300,00 + R$ 700,00 = R$ 1.000,00 (valores fictícios); reserva inicial separada da reserva-alvo | [atual-satelite-nucleo.png](atual-satelite-nucleo.png) |

Cópias idênticas das capturas estão em [issue-70/hoje](../issue-70/hoje/)
para o dossiê da missão. PNGs de 1366 px de largura, todos abaixo de 500 KB.
Para reproduzir no Chromium instalado localmente, sem novas dependências do projeto:

```bash
uv run python docs/evidencias/issue-71/capturar_hoje.py
```

## Contrato para a saúde (t4)

- `investir.web.dados.situacao_ritual()` retorna uma instância de
  `SituacaoRitual`, sem HTML, saldos, dívidas ou alocações. O mesmo cálculo
  está em `dados.resumo().situacao_ritual`.
- `status`, em ordem de precedência:
  - `sem_dados`: nenhum dos arquivos de estado ativos existe, mesmo se houver histórico.
  - `incompleto`: há lacunas no estado salvo.
  - `aguardando_ritual`: não há rodada para a revisão exata do estado atual
    (inclusive registro legado sem identificação da entrada).
  - `macro_vencido`: a leitura mais recente ou a efetivamente usada na rodada
    não está dentro do limite da política vigente.
  - `alerta`: rodada registrada, mas sem macro comprovado ou fora do critério de validade.
  - `proposta_vencida`: a rodada válida corresponde a outro dia.
  - `atual`: estado completo, revisão correspondente, proposta do dia e macro válido.
- Datas: `estado_ts` (carimbo de salvamento, ou mtime para o formato manual),
  `proposta_ts` (registro da **última tentativa**, inclusive incompleta/alerta),
  `proposta_data` (data-base `as_of`), `macro_ts` (registro da última leitura),
  `macro_data` (referência dessa leitura), `macro_da_proposta` (referência
  usada na rodada), `idade_macro` e `limite_macro_dias`. A data-base mantém
  o `date.today()` usado no ritual/motor; carimbos ISO 8601 no banco são UTC e
  a apresentação das horas usa America/Bahia. O limite existente
  `Policy.max_data_age_days` (padrão 7 dias corridos) aceita o próprio dia do limite.
- Para contar **rodadas historicamente válidas**, filtre eventos de tipo
  `proposta` com `dados.rodada_valida(evento["payload"])`. O predicado
  exige `completo is True`, `status == "ok"`, nenhuma lacuna ou alerta e
  referência do macro dentro do limite registrado na data da rodada.
  Deduplicar por `as_of` para medir dias válidos (um dia pode ter vários salvamentos).
  Uma proposta de aguardar ou sem dinheiro novo conta; uma tentativa
  incompleta ou com macro vencido não conta. O predicado valida o retrato
  histórico; não significa que a proposta continue atual.
- O ritual grava explicitamente `completo: false`, `status: "incompleto"`,
  `faltando: [...]` e `allocations: []` para rascunhos, sem chamar o motor
  ou o BCB. A tentativa está ligada ao retrato do estado via `ref`. Para
  estado completo, grava `completo: true`, `faltando: []`, `estado_hash`,
  `estado_atualizado_em`, `macro_reference_date` e `max_data_age_days`
  além do payload do motor. Se falta o arquivo, mantém o erro sem estado;
  se o BCB falha e não tem cache, mantém falha sem nova proposta. Cache
  dentro da idade permitida é aceito; cache vencido produz alerta, não sucesso.
- O arquivo manual original com agregados explícitos continua válido.
  Formulários (inclusive os legados que erroneamente gravavam `faltando: []`)
  exigem faturas e outros gastos, com zero explícito quando não houver.
  As convenções anteriores de reserva inexistente e dívidas foram preservadas.
- Propostas legadas sem evidência explícita de completude e revisão não são
  contadas como válidas nem exibidas como atuais. Não há migração destrutiva.
  É necessário rodar o ritual novamente. O histórico continua acessível na
  Memória. `Resumo.proposta`, `proposta_id` e `decisao` ficam nulos fora de
  `atual`, inclusive no JSON já existente; o horário da última rodada permanece
  no contrato da situação, que não depende dos valores de patrimônio.

A revisão #71 não altera a cascata, as units, o código de autenticação,
as guardas de origem/permissão ou as rotas que as outras partes modificam.
O aceite em produção (dias válidos consecutivos, após preenchimento real)
continua pendente de medição pelo operador após integração/deploy.
