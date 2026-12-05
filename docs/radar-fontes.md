# Fontes do Radar: o que seguimos e por quê

Tudo aqui é gratuito e sem conta. A lista vive em `src/investir/radar/padrao.json`; o servidor pode sobrepor chaves em
`$INVESTIR_HOME/radar.json` (o resto continua vindo do padrão, então fonte nova no código chega sozinha).

## Critério de escolha

1. **Quem decide alocação fala primeiro.** Gestoras de ações com histórico longo e carta pública (as mesmas do CDA:
   Dynamo, Verde, SPX, Squadra, Alaska, Genoa, Guepardo, Encore, Atmos, IP, Real Investor...) pesam mais que
   comentaristas.
2. **Entrevista com gestor > opinião de influenciador.** Market Makers, Stock Pickers e Outliers entram inteiros
   (pelo RSS do podcast, para a mesma entrevista não contar duas vezes como convergência). Canais de opinião
   (Clube do Valor, Fundamentei, Tiago Reis, Sardinha) só entram quando o vídeo cita um papel, como `discussao`.
3. **Sem enchente.** Cada fonte tem teto por coleta (`max`) e janela (`dias`); notícias por papel viram uma ideia por
   dia com as manchetes, não uma por notícia. Brazil Journal só entra quando a matéria cita um ticker.
4. **Nada de raspar o que os termos proíbem.** Fóruns (Status Invest, Investidor10, ADVFN) e o X ficam de fora;
   o que vale de lá entra à mão (`radar_registrar`) ou, no caso do X, pela API paga se o Caio decidir.

## Lista atual (dez/2026)

| Fonte | Como | Tipo no feed |
|---|---|---|
| Google Notícias por gestora/gestor (21 buscas) | RSS de busca, 7 dias, até 5 por coleta | carta |
| Google Notícias por papel vigiado (teses, convergência, universo; até 15) | RSS de busca, 3 dias, 1 ideia/dia | discussao |
| Market Makers, Stock Pickers, Outliers | RSS do podcast, 14 dias, até 5 | carta |
| Verde, Encore, Kapitalo, Ibiuna (YouTube) | RSS do canal, sempre entra, 30 dias | carta |
| XP Asset, Clube do Valor, Fundamentei, Tiago Reis, Investidor Sardinha (YouTube) | RSS do canal, só se citar papel | discussao |
| Brazil Journal | RSS, 3 dias, só com ticker | mercado |
| Oaktree, Berkshire, Dynamo | página de cartas | carta |
| CVM CDA (17 gestoras), SEC 13F (7 gurus), fatos relevantes | ver README | gestora/guru/fato |

Sem canal oficial verificado (dez/2026): SPX (canal sem vínculo comprovado), Guepardo, Genoa, Dynamo, Squadra,
Absolute, Legacy. Eles aparecem pelas entrevistas nos podcasts e pelo Google Notícias.

## Saúde da coleta

O bloco **Fontes** em `/radar` separa a última tentativa da última coleta completa bem-sucedida.
Os seis grupos da CLI (`mercado`, `feeds`, `cda`, `13f`, `discussoes`, `historico`) têm
seu próprio registro em `radar.sqlite/coletas` ao concluir cada tentativa. Feeds, investidores 13F,
Bluesky, X, Google Notícias por papel e canais YouTube têm também registros individuais.

| Status persistido | Significado |
|---|---|
| `sucesso_com_novidades` | Coleta completa; novos itens (ou dados de histórico atualizados). |
| `sucesso_sem_novidades` | Consultas válidas sem itens novos, inclusive duplicatas; no histórico também indica verificação do mês já coletado. |
| `parcial` | Parte das consultas foi válida; há falhas ou lacunas explicitadas no detalhe. |
| `erro` | Nenhuma consulta aproveitável ou uma falha que invalida a coleta. |
| `desabilitada` | Não consultada: falta configuração, está desligada ou não há alvos. |
| `sem_comparaveis` | SEC 13F: índice consultado, mas menos de dois relatórios originais de períodos diferentes. Não é sucesso nem ausência de novidades. |

A SEC exige `INVESTIR_SEC_UA` em todo acesso vivo: somente o ambiente privado do operador é aceito,
não a chave antiga do radar.json. Identificação e e-mail devem estar em formato válido (ASCII),
sem valores de exemplo; isso não comprova a identidade/entrega do contato. Cache local permanece
consultável sem contato. A política `investir.sec_contato` sincroniza os consumidores da mesma
instalação (mesmo `INVESTIR_HOME`): intervalo mínimo de 0,25 s entre requisições, com lock no
descritor do diretório aberto para leitura, inclusive entre hosts, retries e redirects. Não há
novo arquivo ou permissão de escrita. O operador deve respeitar o teto agregado da SEC também
se houver outros clientes/instalações no mesmo IP.

X continua desligado sem `INVESTIR_X_BEARER`. A tela e o log mostram somente nomes de configuração e descrições
seguras de falhas, não mensagens brutas de exceção, URLs de configuração ou valores de variáveis.
Uma subfonte opcional desabilitada não invalida as consultas habilitadas de seu grupo.

A CLI `investir-radar [fonte ...]` imprime JSON com `status` geral e `fontes` (resultados por
grupo, incluindo `subfontes`). Algum resultado aproveitável — mesmo sem novidades — dá código 0;
se parte falhou ou não foi habilitada, o status geral é parcial. Só erros, ou só desabilitações,
dão código 1; se só há 13F sem comparáveis, também dá código 1. A falha não apaga itens já gravados. O CDA atualiza seus retratos em uma transação,
e o histórico não substitui uma série válida por série incompleta. Falhas de insumo exigem
nova tentativa no histórico; lacunas naturais de cobertura podem manter o ritmo mensal
quando ao menos metade das gestoras tem fundo localizado, sem marcar sucesso. Verificar um mês
já processado registra a tentativa (`sem_consulta`), mas não redata a última coleta válida.

### Comparação 13F no Radar

A seção **Gestores · SEC 13F** da visão padrão mostra emissor, CUSIP, movimento, peso das
posições consideradas, trimestre e data de entrega, além do link para o XML divulgado na SEC.
CUSIP não é ticker nem CIK; não se cria associação por nome ou semelhança de identificador.
A coleta compara dois originais `13F-HR` distintos no índice recente de cada gestor; revalida
as duas tabelas de posições antes de substituir os retratos e registra os dois trimestres,
datas de entrega e protocolos em `coletas`. A deduplicação conserva a triagem.

**Limitações:** emendas `13F-HR/A` não são aplicadas, inclusive republicações do período; essa
ressalva aparece também no detalhe da fonte. Não há busca em arquivos históricos de submissions.
Assim, menos de dois originais no índice recente significa falta de comparáveis. Resposta HTTP
de erro, índice inconsistente, tabela ilegível ou sem posições comparáveis são erros, não sinais
de venda. Só duas tabelas válidas sem sinal novo (inclusive sinais já registrados) geram
`sucesso_sem_novidades`; 13F antigos sem essa prova são lidos como não confirmados.
O 13F tem defasagem de publicação, e o sinal de aumento/redução usa quantidade e critérios de
materialidade (1% de peso e 25% de variação); não implica uma operação nos últimos dias nem
representa todo o patrimônio do gestor. Opções são excluídas.


### Contrato de leitura compartilhado

`investir.radar.base.saude_fontes(path=None, agora_em=None)` abre a base em somente leitura,
sem rede, sem migração nem criação de arquivo. Retorna `{"status": ..., "fontes": [...]}`:
o status da **base** é `ok` (consultável, não necessariamente saudável), `base_ausente` ou
`erro` (não consultável). Cada linha contém:

- `fonte`, `grupo` (grupo CLI), `status`, `detalhe` (texto seguro);
- `ultima_tentativa`, `ultimo_sucesso`: instante UTC ISO da tentativa, ou `None` se desconhecido;
- `cadencia_dias`, `limite_dias`, `antigo`: frequência esperada, idade máxima e sinalizador.

Mercado: por pregão (1 dia, com limite de 3 dias corridos para fins de semana);
feeds e discussões: 1 dia; CDA e histórico: 31 dias; 13F: 93 dias. Subfontes herdam a
cadência do grupo. Uma coleta válida fica marcada **Antigo** quando ultrapassa o limite,
ou quando a tentativa posterior não teve sucesso completo. Parcial não redata o sucesso
do grupo, mas as subfontes bem-sucedidas registram seus próprios sucessos. Trata-se de
frescor **da coleta no Radar**, não de uma certificação de data do documento, pregão ou cota.

Bases antigas preservam seus registros e IDs; o gravador amplia atomicamente o CHECK de
`coletas`, aceitando também os valores históricos `ok`/`vazio`. A leitura interpreta o
que é comprovável, sem transformar antigos vazios ambíguos em sucesso e sem expor detalhes
livres de erros legados. Grupos que não tinham registro de conclusão aparecem como
`legado` (resultado não confirmado), e fontes nunca registradas como `sem_tentativa`.
Esses dois estados são somente de leitura. A triagem de pesquisa não conta como coleta.

## Republicações da CDA (#89)

Radar e pesquisa usam a mesma política (`radar/cda_revalidacao.py`), configurada em
`$INVESTIR_HOME/radar.json`:

| Chave | Padrão | Regra |
|---|---:|---|
| `cda_revalidacao_meses` | 9 | Competência mais recente do índice e oito competências anteriores, inclusive lacunas de calendário. |
| `cda_revalidacao_dias` | 7 | A partir da última confirmação por GET/SHA-256, baixa novamente os meses dentro da janela, mesmo se os metadados HTTP forem iguais. |
| `cda_meses` | 8 | Janela de comparação/cache solicitada pelo Radar; a coleta mantém pelo menos a janela de revalidação mais um mês de base. |

O prazo assumido é de até 180 dias de sigilo para ações, conforme a
[Resolução CVM 175, Anexo Normativo I, art. 22, §4º, II](https://conteudo.cvm.gov.br/legislacao/resolucoes/resol175.html).
Nove competências dão margem à publicação e à cadência. Reduzir a janela pode perder
republicações sem metadados alterados. As duas rotinas verificam o índice e consultam HEAD
nos meses conhecidos ainda disponíveis que não estejam vencidos na janela. ETag,
Last-Modified e Content-Length diferente são indícios para GET imediato; comprimento igual
não prova igualdade. A confirmação é sempre pelo SHA-256 do ZIP integral baixado. O HEAD
não reinicia a cadência da conferência por hash.

Fora da janela, só há GET diante de mudança detectada, exceto primeira extração, uma
reextração por mudança de configuração/parser ou o bootstrap único de versão legada sem
baseline HTTP. O Radar mantém extratos pequenos dos meses já vistos para recomparar com
os vizinhos mesmo após a saída do ZIP do cache. Pesquisa guarda só o extrato e a referência
ao artefato. As bases são independentes; compare os hashes, não suponha que duas rotinas
executadas em dias diferentes viram a mesma versão. Sem validadores confiáveis, uma revisão
de mesmo tamanho fora da janela não é detectável por HEAD; meses removidos do índice mensal
não são buscados nos arquivos HIST nesta política.

As tabelas aditivas `cda_extratos` e `cda_versoes` mantêm competência, hash, número da
versão, assinatura da extração, primeira extração, extração da versão atual e última revalidação
por GET, em UTC. A versão cresce quando muda o hash ou a assinatura do extrato. O esquema
original de `carteiras` e `cda_meses` continua válido; data legada não comprovável fica nula
(na pesquisa, recupera-se a data de coleta do artefato associado quando disponível).
O registro de versões conserva referências, não as antigas carteiras/ZIPs completos. A data de
competência é diferente da data de extração: **não há consulta point-in-time da CDA**.
Republicação e reextração legada aparecem rotuladas como reconstrução posterior.

O filtro de meses incompletos das PRs #59/#60 permanece: bloco 4 com menos da metade do
maior tamanho da base de comparação não entra nos pares. Validação estrutural dos membros
BLC_4/CONFID, competência, colunas, linhas e números, e guarda de contração abaixo de metade
do tamanho anteriormente válido protegem contra arquivos anômalos (também se uma
republicação faria um mês antes completo ficar parcial). Não são prova absoluta de cobertura.
Falha de download, extração ou transação não substitui os extratos válidos. O cache do Radar
só recebe arquivos validados após o commit. Um mês parcial estruturalmente válido pode ter
metadados sem produzir comparação. As ideias ainda não triadas são reconciliadas pelas
chaves estáveis; quando um par muda, as obsoletas saem, as revisadas mantêm ID se a chave
é a mesma e a segunda rodada idêntica não recria sinais. Decisões já triadas ficam intactas
como registros da versão então consultada.

## Como a lista se ajusta

Não esperamos meses de acompanhamento próprio. Cada fonte começa com um **peso** (0,8 a 1,2) que multiplica o sinal das
suas ideias no feed:

- **Gestoras: histórico público.** `investir-radar historico` pega o maior fundo de ações de cada gestora na CDA, lê a
  cota no Informe Diário da CVM e calcula o retorno ao ano em 1, 3 e 5 anos contra Ibovespa e CDI (BCB, série 12).
  Excesso médio de +5% a.a. sobre o Ibovespa vira peso 1,10; -5% a.a. vira 0,90. Roda uma vez por mês e aparece em
  "Histórico das gestoras" no /radar. O peso vale também para as notícias e vídeos da gestora.
  A seleção do fundo usa a CDA consultada, inclusive republicações; é retrospecto descritivo, não informação
  disponível à época. Uma versão CDA nova no cache permite refazer a seleção no mesmo mês.
- **Canais sem cota para medir:** peso inicial em `reputacao_inicial` no padrao.json, com o motivo. Entrevista com
  gestor pesa mais; quem vende assinatura ou mede alcance, e não acerto, pesa menos.
- **Placar próprio:** o retorno das ideias de cada fonte contra o BOVA11 desde o evento (/radar); para CDA, desde
  a coleta da versão do sinal, nunca desde a competência antes de se conhecer a divulgação. Revelações
  incertas de sigilo não contam como compra/venda. Quando uma fonte
  tiver 10+ ideias com 30+ dias, o placar próprio prevalece; fonte com placar negativo, ou que você descarta quase
  sempre, sai da lista. A troca é feita pelo Claude sem perguntar, porque nada aqui custa dinheiro.

## Testado e descartado

- Substacks (Brazil Stocks, Socratic Loop, O Investidor): o Substack devolve 403 para o servidor (dez/2026).
- XP Asset como canal de gestora: 12 vídeos de produto na primeira coleta; agora só entra quando cita papel.
