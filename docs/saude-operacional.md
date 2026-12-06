# Contrato de saúde operacional (M1)

`investir.saude.resumo()` é a leitura compartilhada por Hoje, `/saude/detalhe` e
`/api/saude`. Não consulta provedores, não chama systemd, não abre conexões SQLite
em modo de escrita, não inicializa bases. Se uma rotina não puder ser consultada,
as demais continuam legíveis. A resposta pública `/saude` nem chama essa função.

## Formato

- `consultado_em`: instante ISO 8601 UTC; `atencao`: número de componentes com
  atraso, parcial, falha, sem dados ou base ausente.
- `componentes`: mapa com as chaves estáveis `ritual`, `mercado` (coleta),
  `notas` (pontuação), `radar`, `pesquisa`, `terminal` (trabalhador e fila) e
  `leitor_cartas` (leitor automático diário de cartas para a oficina de teses).
- `memoria.estado` (M3/t2, campo aditivo no mesmo nível de `componentes`):
  `ausente`, `vazia`, `integra`, `adulterada` ou `ilegivel`. O selo positivo
  é exclusivo da cadeia não vazia verificada. Falha de validação impede
  declarar o ritual bem-sucedido; não muda as seis chaves nem o cálculo de
  `atencao` da M1. Não inclui hashes, caminhos ou eventos.
- Cada entrada tem `status` (vocabulário do [README](../README.md#saúde-operacional)),
  `ultima_tentativa`, `ultimo_sucesso` (ISO UTC ou `null` quando não comprovados),
  `cadencia` (texto da frequência esperada), `detalhe` (texto fixo, sem exceções brutas).
  Pode conter datas de referência (ISO 8601 sem hora) e contagens.
- `radar.fontes` repete os campos por grupo/subfonte, com `grupo`, `nome`,
  `cadencia_dias` e `limite_dias`. Grupos e provedores conhecidos têm chaves fixas;
  nomes livres de feeds, investidores e canais são substituídos por rótulos
  numerados (não são identificadores persistentes). O Radar tem frequência por
  fonte; não há um único sucesso global: `radar.ultimo_sucesso` é `null`.
  Sua última tentativa é a mais recente das fontes. O resumo é **parcial**
  quando os resultados divergem, **falhou** quando há falhas e nenhuma fonte
  com resultado aproveitável, **desabilitado** se todas estão desabilitadas.
  Fontes explicitamente desabilitadas não contam como falha das habilitadas.
- `notas.contagens`: atuais (`frescas`), `antigas`, `sem_nota`. Sem nota por
  exclusão normal da metodologia não é falha automática.
  `terminal.contagens`: pendentes não encerrados/não cancelados, falhas e
  aguardando dados (último estado das investigações, inclusive históricas).
  `pedido_mais_antigo`: data do pedido pendente mais antigo, quando há.
- A interface converte os instantes para horário da Bahia e exibe idade relativa.
  Nenhum código de estado traz payloads de propostas, política, redação das
  perguntas, documentos, URLs de configuração, erros livres nem e-mail do dono.

## Quando o resultado é válido

| Rotina | Cadência e critério |
|---|---|
| Ritual (07h Bahia e ao salvar) | Usa `web.dados.situacao_ritual()` e `rodada_valida()`. Último sucesso vem de uma proposta registrada com estado completo, status ok, sem alerta e macro válido no dia da rodada, inclusive aguardar. Antes das 07h, a rodada válida anterior ainda está no prazo (Hoje continua exigindo proposta do dia). Estado novo, incompleto ou macro vencido impedem saúde ok. Sem estado: sem dados; estado informado mas memória inexistente: base ausente. |
| Mercado / notas (06h15 e 21h30 nos dias úteis para a segunda rodada) | Reusa `mercado.frescor.saude_mercado()` e o limite de um dia útil de atraso (sem inventar feriados). Coleta e pontuação têm datas de sucesso independentes. Nota exige frescor comprovado pela última coleta; não basta uma nota registrada. Falha ou parcial permanece explícita mesmo dentro da janela. Tentativa iniciada sem concluir por mais de 45 min é falha. |
| Radar (06h40 e 22h15 nos dias úteis para a segunda rodada) | Reusa `radar.base.saude_fontes()`: sinais de mercado toleram três dias corridos, feeds e discussões um, CDA/histórico 31 e 13F 93. Uma consulta válida sem novidades conta; verificação sem consulta não renova sucesso. Para 13F, isso exige dois relatórios originais comparados; menos de dois (`sem_comparaveis`) projeta `sem_dados`. Bloqueio SEC mostra apenas o motivo fixo de ausência/formato/exemplo de `INVESTIR_SEC_UA`, sem valor de contato. |
| Pesquisa (sábado, 07h30 Bahia) | A rodada semanal executa convicção (CDA), ingestão CVM e triagem com publicação no Radar, na ordem anterior. Sucesso integral requer CDA com mês completo, triagem com resultados e sem falhas registradas. Lacuna em uma parte com resultado aproveitável na outra é parcial; nenhuma parte aproveitável é falha. Tolerância de 7 dias + 2 horas desde o último sucesso (jitter de 10 min e duração de até 90 min). |
| Terminal/fila (a cada 5 min) | Sucesso no processamento inclusive fila vazia e cancelamentos; falta de dados ou falha em parte dos pedidos é parcial, todos os pedidos falhos é falha. Último sucesso deve ter até 10 min. Rodada em andamento tem até 22 min de tolerância (timeout de 20 min + margem do timer); pedido pendente há mais de 25 min sinaliza atraso. |
| Leitor de cartas (diária, às 13h30 Bahia) | Leitura pura (`mode=ro`) de `teses/leitor_cartas.sqlite`, sem criar arquivos. Banco ausente é `base_ausente`; sem execuções é `sem_dados`; `iniciada` recente (até 35 min) é `em_andamento` e expirada é `falhou`; `ok` dentro de 26h do último sucesso é `ok` (senão `atrasado`); `parcial` ou `teto` projeta `parcial`; `falhou` ou `sem_modelo` projeta `falhou`. Apenas `ok` atualiza `ultimo_sucesso`. Expõe apenas textos fixos e contagens (`teses_importadas`, `descartes`, `lacunas_recentes`), sem tickers, gestoras, caminhos ou erros brutos. |

As tolerâncias medem a **rotina**, não certificam o calendário de divulgação
de todos os documentos. Uma tentativa incompleta não vira sucesso por causa
de um cache disponível.

## Persistência e operação

Os executores de ritual, pesquisa semanal e terminal gravam apenas início, fim
e estado de cada execução, respectivamente em `ritual.execucoes.sqlite`,
`pesquisa/execucoes.sqlite` e `terminal/execucoes.sqlite` sob `INVESTIR_HOME`.
São arquivos operacionais separados da memória financeira; uma tentativa
interrompida fica sem conclusão. O CLI de ritual (também acionado pelo .path)
registra falhas antes da proposta, e o sucesso histórico continua vindo da
memória validada. A atualização só de macro não é uma rodada do ritual.
Bases legadas de pesquisa e terminal sem esses registros precisam da primeira
rodada agendada para comprovar sucesso; não se infere frescor por mtime ou
artefato bruto. O trabalhador da fila deve rodar mesmo sem pedidos.

Código de saída de `investir-ritual` (campo `status` no JSON):

| Código | Status |
|---:|---|
| 0 | `ok` (rodada válida) |
| 1 | `falhou` |
| 2 | `sem-estado` |
| 3 | `incompleto` |
| 4 | `macro_vencido` |
| 5 | `alerta` (outra proposta inválida) |

A CLI mantém a proposta e seus metadados no retorno do ritual; o **contrato
de saúde** é a projeção sem conteúdo pessoal. `--macro` isolado retorna 0 se
válido, 4 se vencido, 1 se falhar. Pesquisa e terminal também retornam 1 em
falha total (pesquisa interrompida por exceção mantém saída não zero mesmo
se já concluiu uma parte). Parciais consultáveis não renovam sucesso.

O painel continua com os mesmos caminhos de escrita da unit; abre o SQLite
com `mode=ro` para saúde. O Radar já usa WAL, cujo SQLite pode manter arquivos
auxiliares WAL/SHM no diretório gravável existente para triagem. Não se usa
`immutable=1` (ignoraria atualizações de um coletor concorrente). As novas
bases de execução usam journal DELETE. Nenhuma permissividade nova de
autenticação, POST ou serviço foi adicionada.


## Vida, prontidão e integridade (M3/t2)

| Rota | Acesso | Resposta |
|---|---|---|
| `GET /saude` | Público | 200, texto `ok`, exclusivamente vida do processo; não lê nenhum banco. |
| `GET /saude/pronto` | Público | 200, texto `pronto`, ou 503, texto `não pronto`; sem detalhe, contagem, hash ou caminho. |
| `GET /saude/detalhe`, `GET /api/saude` | Autenticado | Mesmo contrato M1 com o estado da memória, sem conteúdo dos eventos. |

Prontidão verifica memória existente e legível (cadeia vazia ou verificada), e
abertura em modo ro das tabelas essenciais de mercado, Radar, pesquisa, oficina
de teses, terminal e fila. Bases de execução ainda ausentes e a ausência de
pontuação são permitidas no legado; não constituem sucesso das rotinas.
Prontidão é apenas uma sonda local: não significa frescor, coleta bem-sucedida,
nem que há proposta atual. Não inicializa bancos. Se a memória não existir ou
não puder ser validada, a resposta é 503 mesmo com o processo vivo.

Em Hoje, o selo, a proposta e a situação do ritual usam o mesmo snapshot de
leitura da memória, liberado antes da renderização. Em caso de adulteração
ou ilegibilidade, não apresenta a proposta nem o histórico como confiáveis.
A validação de hashes detecta divergência da cadeia observada; não prova
autenticidade contra substituição integral da cadeia ou truncamento da cauda
sem uma âncora externa.

Os journals históricos continuam os mesmos: DELETE para diretórios protegidos
e WAL para Radar e oficina, onde há exceções de escrita local previstas na
unit. Um leitor estritamente ro só abre WAL quando os auxiliares necessários
estão disponíveis; caso contrário informa indisponibilidade, sem servir um
retrato antigo do arquivo principal. Os testes de concorrência e a decisão
de timeouts por banco estão em [evidências da M3/t2](evidencias/issue-83/t2/README.md).

## Carga e falsificadores do terminal (M2)

O componente `terminal` acima continua avaliando o trabalhador/fila a cada
5 min. A carga tem agenda e estado próprios, visíveis em **Research Desk →
Carga do universo** e no JSON de `investir-terminal universo contagem`. Não
confundir trabalhador em dia com listagens/integrações SEC em dia.
Veja [cadência, guardas e etapas](terminal-research/investigacoes.md#carga-automática-do-universo-e-das-cadeias-90).
