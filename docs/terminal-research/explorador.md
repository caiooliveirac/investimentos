# Explorador de teses econômicas

O terminal liga empresas, insumos, produtos e temas por relações documentadas. A saída traz relações, exposição disponível, confiança, fatos publicados, inferências, lacunas e condições mensuráveis de revisão. O vínculo com uma cadeia serve à investigação econômica.

## Demonstração offline

Na raiz do repositório, use um diretório separado para a demonstração. Os comandos usam os arquivos versionados em [exemplos/cadeias](../../exemplos/cadeias/) e funcionam sem rede.

```bash
export INVESTIR_HOME="$(mktemp -d)"
uv run investir-terminal cadeia importar exemplos/cadeias/gargalos-ia.json --offline
uv run investir-terminal cadeia importar exemplos/cadeias/saude.json --offline
uv run investir-terminal cadeia importar exemplos/cadeias/saude-br.json --offline

uv run investir-terminal tema ver tema:gargalos-ia --data 2026-05-13 --desde 2025-02-01 --json
uv run investir-terminal tema ver tema:glp1 --data 2026-05-13 --desde 2025-02-01 --json
uv run investir-terminal tema ver tema:verticalizacao-saude-suplementar --data 2026-05-13 --desde 2025-02-01 --json
```

A saída curta é obtida removendo `--json`. O [relatório da demonstração](../evidencias/issue-16/cadeias.md) lista cada aresta, confiança, trecho referenciado, data e hash. O [manifesto](../../exemplos/cadeias/gravacoes/manifesto.json) identifica os bytes gravados e, para recortes, a origem e o hash do PDF ou ZIP integral. O 10-K da NVIDIA e o 20-F da Novo Nordisk foram conferidos nas cópias publicadas pelos emissores. Os registros locais dos índices EDGAR reproduzem apenas os filings escolhidos para a demonstração. O comunicado da WEG foi guardado integralmente. O recorte FRE preserva as linhas das versões e contrapartes selecionadas para saúde brasileira.

- **Gargalos de IA.** Fornecimento de wafers e memória, montagem e encapsulamento, cliente direto anônimo e infraestrutura elétrica. TSM e MU aparecem como fornecedores da NVIDIA. WEGE3 aparece com evidência de fabricação de transformadores destinados, entre outras aplicações, a data centers. A receita da WEG ligada ao tema e a capacidade física de HBM, CoWoS e EUV aparecem como lacunas.
- **GLP-1.** O 20-F da Novo Nordisk sustenta a presença de Novo Nordisk e Eli Lilly no mercado e registra uma projeção de restrições periódicas de capacidade publicada em 2025. O horizonte do filing limita a interpretação do gargalo.
- **Saúde suplementar no Brasil.** Os FRE sustentam contratos de assistência à saúde, inclusive os declarados por Hapvida e Fleury. Os registros cobrem partes relacionadas e preservam a distinção entre contratos observados e hipóteses sobre verticalização.

## Consultas e oficina

```bash
uv run investir-terminal cadeia no empresa:sec:0001045810 --data 2026-05-13
uv run investir-terminal cadeia caminho tema:gargalos-ia empresa:cvm:5410 --data 2026-05-13
uv run investir-terminal cadeia gargalos tema:glp1 --data 2026-05-13
uv run investir-terminal cadeia expostas tema:gargalos-ia --data 2026-05-13
uv run investir-terminal tema rascunho tema:gargalos-ia WEGE3
uv run investir-terminal falsificadores checar
```

O caminho é mínimo em número de saltos e percorre as relações nos dois sentidos. A confiança de uma empresa exposta é a menor das arestas no caminho. O percentual exibido pertence à relação em que foi divulgado. A concentração calculada usa apenas as arestas sustentadas que estão no grafo consultado.

O comando de rascunho grava na oficina existente e referencia as evidências no caminho para o ticker. A checagem de falsificadores usa as séries já coletadas para a oficina e registra o valor observado, a data, a referência e o resultado. Uma série ausente abre uma lacuna. Os falsificadores das sementes usam métricas agregadas como condições de revisão e documentam quando elas servem de aproximação.

O servidor `investir-mcp` expõe oito consultas locais de leitura. `tema_economico` retorna também `fala` para uso por voz.

| Consulta | Resultado |
| --- | --- |
| `temas_economicos()` | Versões atuais dos temas |
| `tema_economico(tema_id, data, desde)` | Grafo, empresas, evidências, fatos, inferências, lacunas e falsificadores |
| `cadeia_no(no_id, data)` | Nó e vizinhos |
| `cadeia_caminho(origem, destino, data)` | Caminho mínimo sustentado |
| `cadeia_gargalos(tema_id, data)` | Gargalos e concentração observada |
| `cadeia_empresas_expostas(tema_id, data)` | Empresas alcançáveis por arestas sustentadas |
| `evidencia_ver(evidencia_id)` | Trecho, contexto local e metadados de proveniência |
| `lacunas_abertas(sujeito, limite)` | Perguntas de investigação ainda abertas |

## Ingestão e datas

As sementes declaram as pontas e a relação a verificar. A carga diária importa as sementes offline e rotula o autor com o nome do arquivo. Uma nova importação preenche somente relações ainda sem estado: preserva hipóteses, rejeições, encerramentos e revisões existentes, inclusive do próprio autor da semente. Atualizar uma relação existente é uma revisão explícita, não uma recarga das sementes. A importação usa regras explícitas com localizador e trecho literal. Cada percentual precisa aparecer como percentual na evidência indicada. Um trecho que diverge do documento deixa a relação como hipótese com uma lacuna. Uma fonte indisponível gera erro e lacuna no relatório, e a relação candidata fica sem registro no grafo. A importação continua para as demais relações e retorna código 1 quando houve erro.

`documento_sec` resolve CIK, formulário e data de corte pelo índice de submissões da SEC. Para coleta ao vivo, use `cadeia importar` sem `--offline` e configure `INVESTIR_SEC_UA` fora do Git com a identificação solicitada pela SEC. `documento_fre` resolve a versão usando `DT_RECEB` e confere o campo `Objeto_Contrato` da contraparte nas transações com partes relacionadas. A data de referência do formulário pode ser posterior à de entrega. O corte de publicação continua regido por `DT_RECEB`. As origens `url`, `sha256` e `fato_id` reusam o armazém de pesquisa. Documentos externos passam por extração de texto e comparação literal em Python.

Cada relação que aparece em `--data` depende de evidências publicadas até o corte. No backend, `estado_em` aceita também o instante limite de registro para consultar o histórico da aresta. O explorador aplica o corte de publicação ao grafo usando a versão editorial atual do tema. Por padrão, a janela de mudanças cobre sete dias. O hash da consulta ignora identificadores operacionais de linha e carimbos de coleta e gravação. Alterar evidências, relações, conteúdo editorial ou a janela altera o hash conforme o conteúdo consultado.

O banco fica em `$INVESTIR_HOME/terminal/terminal.sqlite`, com journal DELETE e tabelas de acréscimo. Os artefatos ficam no armazém de pesquisa já existente. O cache local pode receber uma cópia de uma gravação offline, com proveniência marcada como recorte. As tabelas anteriores e o livro de memória continuam com os esquemas atuais.

## Verificação

```bash
uv run pytest -q
git diff --check origin/mission/7...HEAD
```
