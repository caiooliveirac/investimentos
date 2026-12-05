# Smoke de integração · issue #54

Executado em 4 de dezembro de 2026, em `INVESTIR_HOME` criado com `mktemp -d`. As consultas externas foram somente leitura. Os bancos, os ZIPs e os documentos brutos ficaram no ambiente temporário. A verificação das rotas usou o painel em loopback com `INVESTIR_WEB_DEV=1`.

## Resultado

- 32 gestoras candidatas, 1.371 documentos indexados, 142 baixados, 141 com corpo extraído e **137 documentos oficiais úteis de 23 casas**. A cobertura registra três cartas GEO já indexadas na fonte HIX como fora do escopo daquela gestora.
- 124 documentos triados, 2.318 menções registradas e maior fatia de leitura de 5,65%. HHI de leitura de 0,0476. A primeira triagem foi interrompida localmente depois de 12 leituras concluídas. O trabalhador retomou 104 e a rodada final leu oito.
- 34 candidatas por revisão manual em nove casas e seis rejeições com motivo. O leitor automático ficou desligado e registrou zero chamadas, zero propostas e zero teses atribuídas. Os fatos point-in-time detalhados do ambiente de produção e a homologação das candidatas pela rubrica continuam em aberto.
- 76 ZIPs `INF_DIARIO`, 2.258.955 cotas, 1.949 veículos no universo, 510 analisados e 435 estratégias avaliadas. O ranking tem 86 scores e o corte é 2026-11. A proveniência e as ressalvas estão no [relatório de ranking](ranking.md).
- O calendário fechou com 159 ocorridos, quatro janelas inferidas e dez registros invalidados. O IPE trouxe 158 entregas dos quatro emissores. A apresentação da Hapvida adicionou a evidência de RI da página 1. Dez protocolos de calendário traziam a competência anual e deixavam o assunto sem data. A primeira rodada expôs o falso positivo, o reteste ignorou os dez registros e a reconciliação invalidou os estados anteriores com a evidência original. A expectativa de recuperação de caixa do Grupo Mateus no segundo semestre de 2026 aparece como checagem inferida independente no relatório.
- Backup local verificado em quatro bancos com a API SQLite e `PRAGMA integrity_check`. A restauração foi verificada em simulação. A auditoria consultou os novos esquemas no banco descartável. O teste da auditoria também confirmou a mesma saída com WAL aberto e fechado, arquivos intactos e ausência das sentinelas de segredos.
- A fonte Encore devolveu HTTP 500 em `robots.txt` e entrou em espera. O GraphQL público da Velt veio vazio sem a variável esperada. Constellation entregou um PDF sem texto extraível. O backfill de Bogari usou a janela desde 2008 para abranger as cartas disponíveis. Os vetos de Dynamo e Opportunity constam no relatório. Nenhum resultado de agregador entrou no corpus.
- A suíte de rede opt-in passou em 66,53 s. Cobriu HTML, WordPress Media, WordPress Posts, RSS, índice JSON e URL fixa. O adaptador manual é coberto por testes offline. A execução comum pula o teste de rede.

## Reprodução

Use um diretório temporário e aguarde o encerramento de cada trabalho que compartilha o mesmo banco. O lote integral da CVM demora e ocupa espaço em disco. Os dados e os hashes de fontes públicas podem mudar com reapresentações ou remoções.

```bash
export INVESTIR_HOME="$(mktemp -d)"
export INVESTIR_LLM=nenhum

uv run investir-gestoras fontes backfill --lote 6 --max-min 22
uv run investir-gestoras fontes rodar --lote 1 --max-min 18
uv run investir-gestoras fontes backfill --gestora bogari --desde 2008-01 --lote 6 --max-min 8
uv run investir-gestoras fontes backfill --gestora squadra --lote 2 --max-min 6

uv run investir-gestoras ranking atualizar --desde 2016-11 --ate 2026-11 \
  --lote-meses 0 --pausa 10 --cda-mes 202608 --etf-desde 2015
uv run investir-gestoras ranking calcular --corte 2026-11

uv run investir-gestoras teses trabalhar --limite 96 --por-gestora 5 --max-segundos 600 --resumo
uv run investir-gestoras teses trabalhar --limite 104 --por-gestora 6 --max-segundos 720 --resumo
uv run investir-gestoras fontes backfill --gestora hix --gestora squadra --lote 1 --max-min 6
uv run investir-gestoras fontes backfill --gestora hix --gestora squadra --lote 1 --max-min 6
uv run investir-gestoras teses trabalhar --limite 8 --por-gestora 1 --resumo

uv run investir-gestoras catalisadores coletar --ipe --ano 2026 \
  --emissor-ipe cvm:24392 --emissor-ipe cvm:12653 --emissor-ipe cvm:19739 --emissor-ipe cvm:17450
uv run investir-gestoras catalisadores reconciliar
```

Os códigos CVM são Hapvida, Klabin, Localiza e Rumo, conferidos no [cadastro aberto](https://dados.cvm.gov.br/dados/CIA_ABERTA/CAD/DADOS/cad_cia_aberta.csv). A [base IPE](https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/IPE/DADOS/ipe_cia_aberta_2026.zip) baixada no smoke tinha SHA-256 `583204947b01b776b503f835c4c0abedf5f39653d034298c4fe71bd8224752a0`. Uma execução limpa com a correção pula os dez calendários sem data, mantendo as ocorrências e as janelas inferidas. Os dez estados invalidados da evidência versionada vieram do reteste da primeira rodada.

A apresentação consta na [central de RI](https://ri.hapvida.com.br/) e a página 1 traz a data. O [PDF oficial](https://filemanager-cdn.mziq.com/published/6bbd1770-f9f4-44e8-a1b1-d26b7585eec1/9101a451-0ff7-44b5-8771-23f4cb1329b8) tinha SHA-256 `50349f9daa5a7d18402f9507a185963b5d5cc525efe94ad03ac07480e0ad893b`. A coleta conferiu o robots.txt do RI e do domínio do PDF e os [termos da companhia](https://ri.hapvida.com.br/termos-e-condicoes-de-uso/).

```bash
url='https://filemanager-cdn.mziq.com/published/6bbd1770-f9f4-44e8-a1b1-d26b7585eec1/9101a451-0ff7-44b5-8771-23f4cb1329b8'
pdf="$INVESTIR_HOME/apresentacao-hapvida-3t26.pdf"
curl --fail --silent --show-error --max-time 60 "$url" -o "$pdf"
uv run investir-gestoras catalisadores anexar \
  --origem ri --fonte ri --sujeito empresa:cvm:24392 --ticker HAPV3 --tipo resultado \
  --descricao 'Apresentação de resultados do 3T26 da Hapvida' --inicio 2026-11-12 --publicado-em 2026-11-12 \
  --trecho '12 de novembro de 2026 Apresentação de Resultados 3T26' \
  --impacto 'Atualiza o trimestre para conferir sinistralidade, geração de caixa e adições líquidas.' \
  --arquivo "$pdf" --url "$url"
uv run investir-gestoras catalisadores estado ka36c96fdd1fa69d --estado ocorrido \
  --evidencia eca06eef6504f754 --autor smoke-issue-54 \
  --nota 'Apresentação disponibilizada pelo RI da companhia, página 1.'
```

O arquivo da amostra depende do SHA e da política da fonte. A geração falha se um trecho da amostra perder a correspondência com o documento ou a página.

```bash
uv run investir-gestoras cobertura metricas --dias 30
uv run investir-gestoras cobertura relatorio --saida docs/evidencias/issue-38 \
  --amostra docs/evidencias/issue-38/amostra-teses.json
uv run investir-gestoras backup criar --destino "$INVESTIR_HOME/backups/t7-smoke"
uv run investir-gestoras backup verificar "$INVESTIR_HOME/backups/t7-smoke"
uv run investir-gestoras backup restaurar "$INVESTIR_HOME/backups/t7-smoke"
bash -n docs/evidencias/issue-38/auditoria-producao.sh
bash docs/evidencias/issue-38/auditoria-producao.sh --home "$INVESTIR_HOME" --checkout "$PWD"
uv run python docs/evidencias/issue-38/testar-auditoria.py
INVESTIR_SMOKE_REDE=1 uv run pytest -q -s tests/test_gestoras_smoke.py
```

O relatório de cobertura foi gerado nesta árvore com o comando acima. O [resumo da execução](resumo-smoke.json) registra as contagens sanitizadas e as retomadas.

## Capturas

Servido com `INVESTIR_WEB_DEV=1 INVESTIR_WEB_PORT=8494 uv run investir-web`. As capturas usam Chromium sem GPU e dados do smoke. Foram abertas as rotas `/gestoras`, `/gestoras/ranking?mandato=long_only` e `/catalisadores/ka36c96fdd1fa69d`. A tela móvel usa viewport de 390 pixels.

![Cobertura no desktop](cobertura-desktop.png)

![Cobertura no celular](cobertura-celular.png)

![Ranking por mandato com drawdown](ranking-desktop.png)

![Catalisador com referência à página 1](catalisador-ri.png)
