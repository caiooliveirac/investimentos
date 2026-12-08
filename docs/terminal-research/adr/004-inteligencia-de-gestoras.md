# ADR 004 · Inteligência de gestoras: fontes, ingestão, ranking, agentes de tese e catalisadores

Estado: proposta (2026-12-04, missão #38, t3, issue #44). Só documentação: nenhum arquivo de `src/` muda nesta parte.

Esta ADR é a especificação que t4, t5, t6 e t7 implementam. Resumo e plano: [t3.md](../../missoes/issue-38/t3.md). Cada decisão cita o achado de [t1](../../missoes/issue-38/t1.md) ou [t2](../../missoes/issue-38/t2.md) ([detalhe](../../missoes/issue-38/t2-fontes.md)) que a sustenta, ou a alternativa descartada.

## 0. Decisões em uma página

| # | Decisão | Evidência que sustenta |
|---|---|---|
| D1 | Pacote novo `src/investir/gestoras/` com quatro subpacotes de dono único (`fontes`, `ranking`, `teses`+`catalisadores`, `cobertura`). O radar e o terminal continuam como estão. | A missão proíbe reescrever o terminal da #7. O radar é um banco de triagem mutável ([base.py](../../../src/investir/radar/base.py)), impróprio para versões de documento. |
| D2 | Registro versionado em `src/investir/gestoras/fontes/registro.json`, validado por schema. `radar.json` sobrepõe por **id de fonte**, não por chave de topo. | t1: o overlay atual troca a lista inteira (`cfg.update`). t2: 32 gestoras com permissão diferente por fonte. |
| D3 | Fonte só é coletada com `permissao.estado = verificada`. Descoberta grava candidata auditável e nunca ativa sozinha. | t2: Dynamo veta agentes de IA, Opportunity veda qualquer uso, quatro casas vedam reprodução. |
| D4 | Três níveis de retenção por fonte: `integral`, `efemera`, `metadados`. Dynamo fica em `metadados` e `llm=false`. | t2, "Decisões para a t3". |
| D5 | Documentos e versões em `$INVESTIR_HOME/gestoras/fontes.sqlite`. Bytes e texto em `teses/artefatos`, pelo `teses.evidencia.guardar`. | ADR 002 (o sha256 liga os bancos). `terminal.evidencia.registrar` já lê `teses/artefatos`. |
| D6 | Notícia vira `lead` no radar, nunca `carta`, e não entra na leitura de tese. | t1: 21 buscas do Google News e 3 podcasts gravados como `carta`. |
| D7 | Ranking novo em `gestoras/ranking/`, em `ranking.sqlite`. Série = classe + subclasse fixas. Um ranking por mandato, nunca global. | t1: `cotas_do_mes` troca de série (variação espúria de −19,24%). O histórico elege um multimercado da SPX para o Ibovespa. |
| D8 | Fator de reputação do radar fica como está nesta missão. Migração para o ranking novo por chave de configuração, desligada por padrão. | [historico.py](../../../src/investir/radar/historico.py) alimenta `radar/jogo.py`. Trocar sem revisão mudaria a ordem do painel em produção. |
| D9 | Benchmark de bolsa: nível oficial importado à mão quando existir; senão ETF do COTAHIST rotulado `proxy_etf`. Yahoo sai. | t1: B3 restringe coleta automatizada, robots do Yahoo barrou o smoke, SGS 7 devolve 404 desde 2019. |
| D10 | Teses e catalisadores em tabelas **aditivas** de `terminal.sqlite`, criadas por `gestoras/teses/banco.py`. Evidência, lacuna, falsificador e chamada de modelo são os do terminal. | A missão manda reusar `terminal/evidencia.py` e o teto de `terminal/modelos.py`. O teto diário é contado por banco. |
| D11 | Cinco agentes. Só o leitor, o contraditório e a segunda checagem do verificador usam modelo. Sem modelo, nenhuma tese é criada: ficam menções com trecho literal. | t1: "nenhuma tese foi criada pelo coletor". ADR 003: padrão `INVESTIR_LLM=nenhum`. |
| D12 | Tese atribuída só com evidência `trecho_conferido=1`, página, URL, data com origem e autoria. Sem cota: zero teses é resultado válido. | Pedido original. t2: datas de pasta do WordPress erradas em três casas. |
| D13 | Catalisador nunca tem data sem evidência. `inferido` guarda intervalo e a regra que o gerou. | Pedido original. `/catalisadores` é hoje `_em_breve` ([web/terminal.py](../../../src/investir/web/terminal.py)). |
| D14 | Esquemas só aditivos. Backup por API do SQLite com manifesto antes de qualquer migração. | ADR 001 e 002. |
| D15 | A missão exige revisão humana antes de merge em `main`. | t1: o atualizador segue `main` por padrão, então merge em `main` é deploy. |

Decisões pendentes do dono estão na seção 11. Nenhuma bloqueia t4–t7: cada uma tem um padrão conservador.

## 1. Estrutura do pacote e dos bancos

```
src/investir/gestoras/
  __init__.py          conteúdo fixo (abaixo), idêntico em t4, t5 e t6
  cli.py               t4 · despacha subcomandos
  fontes/              t4 · registro, permissão, descoberta, adaptadores, ingestão
  ranking/             t5 · CVM, séries, benchmarks, métricas, score
  teses/               t6 · modelo, banco, entidades, agentes, rubrica
  catalisadores/       t6 · modelo, fontes, calendário
  cobertura/           t7 · métricas, relatório, backup
```

`gestoras/__init__.py` é criado por quem chegar primeiro, com exatamente este conteúdo (arquivos idênticos não conflitam no merge):

```python
"""Inteligência de gestoras (ADR 004): fontes, ingestão, ranking, teses e catalisadores."""

from pathlib import Path

from .. import config


def raiz() -> Path:
    """$INVESTIR_HOME/gestoras, criado se faltar."""
    d = config.home() / "gestoras"
    d.mkdir(parents=True, exist_ok=True)
    return d
```

`gestoras/cli.py` (t4) registra o script único `investir-gestoras` no `pyproject.toml` e descobre os subcomandos sem conhecer os outros subpacotes:

```python
SUBPACOTES = ("fontes", "ranking", "teses", "catalisadores", "cobertura")
# para cada nome: importlib.import_module(f"investir.gestoras.{nome}.comandos").registrar(subparsers)
# ModuleNotFoundError do próprio subpacote é ignorado (a parte ainda não entrou); outro erro sobe.
```

Cada subpacote expõe `comandos.registrar(sub: argparse._SubParsersAction) -> None` e `comandos.main(argv) -> int`, para rodar com `python -m investir.gestoras.<nome>.comandos` antes de o `cli.py` existir.

| Banco | Dono | Natureza | Journal |
|---|---|---|---|
| `$INVESTIR_HOME/gestoras/fontes.sqlite` | t4 | Índice de documentos, versões, tentativas e descobertas. Só acréscimo: correção é linha nova. | DELETE |
| `$INVESTIR_HOME/gestoras/ranking.sqlite` | t5 | Cache reconstruível das cotas e benchmarks, mais execuções só de acréscimo. | DELETE |
| `$INVESTIR_HOME/terminal/terminal.sqlite` | t6 (tabelas novas) | Teses de gestora, pareceres, menções, catalisadores. Só acréscimo, com as guardas do terminal. | DELETE (já é) |
| `$INVESTIR_HOME/teses/artefatos/` | t4 grava, todos leem | Bytes e texto por sha256, formato do `teses.evidencia.guardar`. | — |
| `$INVESTIR_HOME/radar/radar.sqlite` | inalterado | t4 só passa a gravar `tipo='lead'`. | WAL (já é) |

Journal DELETE pelo motivo da ADR 002: o painel roda com `ReadOnlyPaths` e WAL exige `-shm` gravável. Cada banco novo tem a tabela `esquema(versao INTEGER PRIMARY KEY, aplicado_em TEXT NOT NULL, descricao TEXT NOT NULL)`.

**Descartado.** (a) Pôr documentos em `radar.sqlite`: é WAL, mutável e o painel grava nele. (b) Um banco único `gestoras.sqlite` para as três partes: três jobs concorrentes no mesmo arquivo e três donos do mesmo `SCHEMA`. (c) Banco próprio para as teses de gestora: duplicaria `evidencias` e `chamadas_modelo` e abriria um segundo teto diário de modelo, porque `modelos.gasto_hoje(c)` soma por conexão.

## 2. Registro de fontes versionado (t4)

### 2.1 Schema

Arquivo: `src/investir/gestoras/fontes/registro.json`. Modelos pydantic em `fontes/modelo.py`. O schema foi exercitado contra as 32 gestoras da t2 no [protótipo descartável](../../evidencias/issue-44/prototipo-registro.py) ([saída](../../evidencias/issue-44/prototipo-registro.txt), [exemplo de 4 gestoras](../../evidencias/issue-44/registro-exemplo.json)): 32 gestoras, 28 fontes, 4 sem arquivo, e as quatro violações testadas foram recusadas. A t4 parte dos modelos do protótipo e pode acrescentar campos; não pode afrouxar as regras de validação.

```
Registro   { schema_version: "gestoras-1", gestoras: [Gestora] }
Gestora    { slug, nome, site, cnpj_gestora: [str], mandato_principal: long_only|long_bias|long_short|macro,
             nomes_radar: [str], fontes: [Fonte], sem_arquivo: str|null }
Fonte      { id: "<slug>/<nome>", gestora, classe: primaria|entrevista|noticia,
             tipo_documento: carta|relatorio|lamina|entrevista|transcricao|video|noticia,
             adaptador: lista_html|wp_media|wp_posts|rss|json_indice|graphql|url_fixa|manual,
             url, parametros: {...}, data_ordem: [pdf_texto|nome_arquivo|rotulo_pagina|api],
             permissao: Permissao, retencao: integral|efemera|metadados, llm: bool,
             limites: { intervalo_s=5, max_docs_rodada=5, max_bytes=40e6 },
             frequencia_dias: int|null, backfill_desde: "AAAA-MM"|null,
             estado: ativa|pausada|candidata, origem: Origem, nota }
Permissao  { estado: verificada|candidata|vetada, robots_url, robots_http, robots_permite_caminho,
             robots_veta_ia, termos_url, termos_restricao: nenhuma|sem_redistribuicao|uso_vedado,
             exige_login, verificado_em, verificado_por, autorizacao: {por, em, referencia}|null }
Origem     { tipo: semente|descoberta|overlay, agente, url_origem, regra, data }
```

Slugs fixos, os da t2: `guepardo, squadra, bogari, hix, brasil-capital, ip-capital, dynamo, encore, real-investor, trigono, constellation, spx, arx, navi, perfin, atmos, oceana, sharp, absoluto, opportunity, az-quest, tarpon, tempo, kinea, velt, moat, alaska, verde, genoa, truxt, charles-river, organon`. `nomes_radar` liga o slug ao `nome` usado em `padrao.json` (CDA), para cruzar posição divulgada.

Regras que o validador impõe:

1. `estado=ativa` exige `permissao.estado=verificada`, com `robots_url`, `verificado_em` e `verificado_por`.
2. `robots_veta_ia=true` sem `autorizacao` força `llm=false` e `retencao=metadados`. Evidência: [robots da Dynamo](../../evidencias/issue-38/robots/dynamo.txt).
3. `termos_restricao=sem_redistribuicao` sem `autorizacao` proíbe `retencao=integral` (Sharp, Alaska, Perfin, Tarpon).
4. `termos_restricao=uso_vedado` ou `exige_login=true` não pode ser `verificada` sem `autorizacao` (Opportunity; cartas da SPX e da Velt).
5. `classe=noticia` exige `llm=false` e `retencao=metadados`.
6. `adaptador=url_fixa` não aceita `backfill_desde`: o histórico é o snapshot mensal do próprio coletor (t2, achado 2).
7. Gestora sem fonte exige `sem_arquivo` com a justificativa individual (ARX, Tarpon, Tempo, Truxt).
8. Slugs e ids de fonte únicos; o id começa pelo slug.

### 2.2 Retenção

| Nível | O que fica no disco | Quem usa |
|---|---|---|
| `integral` | Bruto e texto em `teses/artefatos`, sem prazo. | Fontes sem restrição (23 no protótipo). |
| `efemera` | Bruto e texto até a leitura pelos agentes, no máximo 7 dias. Depois o expurgo apaga `<sha>.pdf` e `<sha>.txt.extraido` e mantém `<sha>.json`, o hash, os metadados e os trechos já registrados como evidência (≤ 1.200 caracteres cada, limite de `evidencias.trecho`). | Sharp, Alaska, Perfin. |
| `metadados` | Título, URL, data e, se o robots permitir o download, hash. Sem texto, sem modelo. | Dynamo, Opportunity, toda notícia. |

O painel nunca serve o PDF nem o texto integral de nenhum nível: mostra trecho, página e link para o original. Depois do expurgo, `conferir_citacao` devolve `documento_ausente`; a tela mostra "conferida na leitura em `<data>`; cópia local não retida por política da fonte".

**Descartado.** (a) Cópia privada integral para as quatro casas com aviso de reprodução: a t2 recomenda o contrário e a decisão é do dono (seção 11). (b) Só hash e link, sem leitura: perderia Alaska (arquivo desde 2014) e Sharp sem que os termos vedem a leitura. (c) Tirar a Dynamo do registro: perderia o link e o aviso de carta nova, que o robots permite ao `User-agent: *`.

### 2.3 Sobreposição por `$INVESTIR_HOME/radar.json`

`radar.json` continua sendo o arquivo de overlay do dono. As chaves antigas (`gestoras`, `feeds`, `google_news`…) seguem a regra antiga de `radar.coletor.carregar_config` para o radar. A chave nova `gestoras_fontes` é lida só por `fontes/registro.py` e funde por id:

```json
{"gestoras_fontes": {
  "desativar": ["dynamo/cartas"],
  "ajustes": {"guepardo/cartas": {"limites": {"max_docs_rodada": 3}, "frequencia_dias": 100}},
  "fontes": [ { "...": "Fonte completa, com origem.tipo = overlay" } ],
  "gestoras": [ { "...": "Gestora nova completa" } ]
}}
```

- `desativar`: põe a fonte em `pausada`. Sempre aceito.
- `ajustes`: só `limites`, `frequencia_dias`, `backfill_desde`, `parametros` e `estado` (para `pausada`). Não muda `permissao`, `retencao` nem `llm`.
- `fontes`/`gestoras`: entrada completa, validada pelo mesmo schema. Id já existente no registro substitui a entrada inteira; nesse caso, relaxar `retencao`, `llm` ou `permissao.estado` em relação ao versionado exige `permissao.autorizacao` preenchida. Sem ela, a carga falha com erro explícito.
- Overlay inválido não derruba a coleta: a carga usa só o versionado, grava `tentativas(etapa='registro', status='erro')` e o relatório de cobertura mostra o erro.

Assinatura:

```python
# fontes/registro.py
def carregar(overlay: Path | None = None) -> Registro          # versionado + overlay; nunca lança por overlay ruim
def carregar_versionado() -> Registro                          # só o arquivo do pacote; lança ValidationError
def erros_do_overlay(overlay: Path | None = None) -> list[str]
def fontes_ativas(reg: Registro) -> list[Fonte]                # estado=ativa e permissao.estado=verificada
def sha_do_registro(reg: Registro) -> str                      # sha256 do JSON canônico; entra em cada execução
```

**Descartado.** Estender `padrao.json`: o arquivo já mistura seis assuntos, o overlay troca listas inteiras (t1) e o `_leia` dele avisa que mudar a lista de gestoras refaz as carteiras da CDA.

### 2.4 Verificação de permissão

```python
# fontes/permissao.py
TOKENS_IA = ("ClaudeBot", "Claude-User", "Claude-SearchBot", "anthropic-ai", "GPTBot", "ChatGPT-User", "CCBot",
             "Google-Extended", "PerplexityBot")
UA = "investir-pessoal/0.1 (leitura de documento publico; uso pessoal)"

@dataclass(frozen=True)
class Robots:
    url: str; http: int; sha256: str | None; permite_caminho: bool; veta_ia: bool; crawl_delay: float | None

def ler_robots(cli: httpx.Client, url_fonte: str) -> Robots
def pode_coletar(fonte: Fonte, robots: Robots) -> tuple[bool, str]   # (pode, motivo)
```

- O robots é relido a cada rodada, por host, e o hash vai para `tentativas`. Se `permite_caminho` virar falso ou `veta_ia` virar verdadeiro, a fonte é pulada com `status='bloqueado_robots'` e aparece no relatório. O registro versionado só muda por PR.
- Robots ausente (404) conta como permitido para `*`, como a t2 registrou. Erro 5xx ou timeout no robots adia a fonte: não coleta sem conseguir ler.
- 401, 403, desafio de Cloudflare, tela de login ou paywall: registra e para. Sem cabeçalho de navegador falso, sem cookie, sem `Range` onde o servidor recusa. Evidência: t2, armadilhas de rede.
- Termos de uso não são lidos por máquina. `termos_restricao` é preenchido por pessoa e fica no registro com `termos_url`.

### 2.5 Descoberta autônoma auditável

A descoberta nunca edita o registro nem coleta documento. Ela grava candidatas em `fontes.sqlite`:

```sql
CREATE TABLE descobertas (
    id TEXT PRIMARY KEY,                 -- "q" + sha256(gestora|url_candidata)[:15]
    ts TEXT NOT NULL,
    agente TEXT NOT NULL,                -- "descoberta:deterministico", "descoberta:llm:<modelo>", "humano:<quem>"
    gestora TEXT,                        -- slug, ou NULL para gestora ainda fora do registro
    nome_gestora TEXT NOT NULL,
    url_candidata TEXT NOT NULL,
    url_origem TEXT NOT NULL,            -- página onde o link foi visto
    regra TEXT NOT NULL CHECK (regra IN ('link_no_site_oficial','sitemap','wp_api','cadastro_cvm','agregador_manual','manual')),
    detalhe TEXT NOT NULL DEFAULT '{}',  -- JSON: texto do link, HTTP, amostra de 3 URLs de documento
    robots_sha256 TEXT, robots_permite INTEGER, robots_veta_ia INTEGER
);
CREATE TABLE descobertas_decisoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    descoberta TEXT NOT NULL REFERENCES descobertas(id),
    ts TEXT NOT NULL,
    decisao TEXT NOT NULL CHECK (decisao IN ('verificada','rejeitada','vetada','adiada')),
    por TEXT NOT NULL,                   -- sempre uma pessoa: "humano:<quem>"
    motivo TEXT NOT NULL,
    termos_url TEXT, termos_restricao TEXT
);
```

Regras de descoberta:

| Regra | O que faz | Limite |
|---|---|---|
| `link_no_site_oficial` | Na home e nas páginas de 1º nível do `site` da gestora, procura links cujo texto ou caminho contenha `carta`, `relat`, `insight`, `biblioteca`, `conteudo`. | Só o domínio do `site`. Máximo de 10 páginas por gestora por rodada. |
| `sitemap` | Lê `sitemap.xml` do domínio oficial, se o robots o anunciar. | Idem. |
| `wp_api` | Testa `/wp-json/wp/v2/media?search=` e `/wp-json/wp/v2/posts` quando o robots permite. Evidência: t2, achado 3. | Uma chamada por endpoint. |
| `cadastro_cvm` | No `registro_fundo_classe.zip`, lista gestoras com classe de ações fora do registro. Entra sem URL, só como nome. | Não acessa site algum. |
| `agregador_manual` | Pessoa registra o que viu num agregador. As 9 gestoras da t2 entram assim. | Nenhuma chamada automática a Quem Tem Boca Investe, Endurion, Ledge ou Plutocrata: os termos proíbem (t2). |

Promoção: `investir-gestoras fontes promover <id> --por <quem> --termos-url ... --restricao ...` grava a decisão e **imprime** a entrada `Fonte` pronta. Quem promove cola no `registro.json` (PR) ou no overlay. Não existe caminho de código que ative fonte sem `descobertas_decisoes.decisao='verificada'` assinada por pessoa.

Modo com modelo (opcional): classifica a lista de links de uma página candidata ("é arquivo de cartas?"). Só troca o `agente` e o `detalhe`; a candidata continua candidata.

```python
# fontes/descoberta.py
def descobrir(c, reg: Registro, cli: httpx.Client, *, regras: Sequence[str] = ("link_no_site_oficial", "sitemap", "wp_api"),
              gestoras: Sequence[str] | None = None, exe: Executor | None = None) -> dict
def registrar_manual(c, nome_gestora: str, url_candidata: str, url_origem: str, por: str, regra: str = "manual") -> str
def decidir(c, descoberta: str, decisao: str, por: str, motivo: str, termos_url=None, restricao=None) -> None
def entrada_para_registro(c, descoberta: str) -> dict        # Fonte em JSON, para colar
```

## 3. Ingestão de documentos (t4)

### 3.1 Tabelas de `fontes.sqlite`

```sql
PRAGMA journal_mode = DELETE;

CREATE TABLE documentos (
    id TEXT PRIMARY KEY,                 -- "d" + sha256(gestora|url_canonica|periodo)[:15]
    gestora TEXT NOT NULL,               -- slug
    fonte TEXT NOT NULL,                 -- id da fonte no registro
    url TEXT NOT NULL,                   -- como foi vista
    url_canonica TEXT NOT NULL,
    periodo TEXT NOT NULL DEFAULT '',    -- '' para documento de URL própria; AAAA-MM para adaptador url_fixa
    classe TEXT NOT NULL CHECK (classe IN ('primaria','entrevista','noticia')),
    tipo TEXT NOT NULL CHECK (tipo IN ('carta','relatorio','lamina','entrevista','transcricao','video','noticia')),
    titulo TEXT NOT NULL,
    autoria TEXT,                        -- quem assina, se o índice disser; senão NULL (a leitura pode preencher)
    data_referencia TEXT,                -- último dia do período a que o documento se refere; NULL = desconhecida
    data_precisao TEXT CHECK (data_precisao IN ('dia','mes','trimestre','semestre','ano')),
    data_publicacao TEXT,                -- quando a gestora publicou, se a fonte disser; NULL = desconhecida
    data_origem TEXT NOT NULL CHECK (data_origem IN ('pdf_texto','nome_arquivo','rotulo_pagina','api','desconhecida')),
    data_regra TEXT NOT NULL DEFAULT '', -- regex ou campo que produziu a data
    indexado_em TEXT NOT NULL,
    duplicata_de TEXT REFERENCES documentos(id),
    duplicata_regra TEXT CHECK (duplicata_regra IN ('sha256','texto_sha256','titulo_data')),
    UNIQUE (url_canonica, periodo)
);
CREATE INDEX documentos_gestora ON documentos(gestora, data_referencia);

CREATE TABLE versoes (
    documento TEXT NOT NULL REFERENCES documentos(id),
    n INTEGER NOT NULL,                  -- 1, 2, ... (conteúdo novo na mesma URL e período)
    sha256 TEXT,                         -- bytes; NULL quando retencao=metadados sem download
    texto_sha256 TEXT,                   -- sha256 do texto normalizado (teses.evidencia.normalizar)
    bytes INTEGER, mime TEXT,
    paginas INTEGER, caracteres INTEGER,
    extracao TEXT NOT NULL CHECK (extracao IN ('pypdf','html','texto','sem_texto','criptografado','nao_baixado')),
    retencao TEXT NOT NULL CHECK (retencao IN ('integral','efemera','metadados')),
    etag TEXT, last_modified TEXT,
    coletado_em TEXT NOT NULL,
    data_referencia TEXT, data_precisao TEXT, data_origem TEXT,   -- releitura da data com o texto em mãos
    PRIMARY KEY (documento, n)
);
CREATE INDEX versoes_sha ON versoes(sha256);

CREATE TABLE expurgos (                  -- retencao=efemera: quando bruto e texto saíram do disco
    sha256 TEXT NOT NULL, ts TEXT NOT NULL, motivo TEXT NOT NULL CHECK (motivo IN ('lido','prazo','politica'))
);

CREATE TABLE tentativas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    fonte TEXT NOT NULL,
    documento TEXT REFERENCES documentos(id),
    etapa TEXT NOT NULL CHECK (etapa IN ('registro','robots','indice','download','extracao')),
    status TEXT NOT NULL CHECK (status IN ('ok','vazio','nao_modificado','erro','bloqueado_robots','bloqueado_acesso','limite')),
    http INTEGER, erro_classe TEXT,      -- 'timeout','tls','dns','http_4xx','http_5xx','parse','pdf','tamanho'
    tentativa INTEGER NOT NULL DEFAULT 1,
    latencia_ms INTEGER,
    robots_sha256 TEXT,
    detalhe TEXT NOT NULL DEFAULT ''     -- curto, sem corpo de resposta e sem cabeçalhos
);
CREATE INDEX tentativas_fonte ON tentativas(fonte, ts);

CREATE TABLE rodadas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    inicio TEXT NOT NULL, fim TEXT, modo TEXT NOT NULL CHECK (modo IN ('recorrente','backfill','descoberta')),
    registro_sha TEXT NOT NULL, resumo TEXT NOT NULL DEFAULT '{}'
);
```

Guardas `BEFORE UPDATE/DELETE ... RAISE(ABORT, 'só acréscimo')` em todas, no padrão de `terminal/fila.py`, com uma exceção: `rodadas` aceita um `UPDATE` de `fim` e `resumo`. Correção de data, de duplicata ou de título é linha nova em `versoes` (data) ou documento novo apontando `duplicata_de`.

### 3.2 Artefatos

`ingestao.py` chama `teses.evidencia.guardar(conteudo, tipo, url)` sem `raiz`, para o destino ser `teses/artefatos`. Com isso:

- `terminal.evidencia.registrar(c, EvidenciaEntrada(sha256=...))` encontra o bruto por `_bruto_oficina` e confere o trecho.
- `teses.evidencia.conferir_citacao` e `pagina_do_trecho` funcionam sem adaptação: o texto de PDF já vem com `[página N]`.
- A oficina pode citar o mesmo documento pelo mesmo hash, sem baixar de novo.

`guardar` e `texto_pdf` não mudam. PDF criptografado (Squadra): `pypdf` usa `cryptography`, que já vem por `pyjwt[crypto]`; a t4 declara a dependência direta no `pyproject.toml`. PDF de imagem (Constellation, AZ Quest recentes): `extracao='sem_texto'`, sem OCR nesta missão, e o documento aparece como lacuna no relatório. **Descartado:** OCR agora (dependência de sistema nova no VPS, sem auditoria de produção).

### 3.3 Adaptadores

```python
# fontes/adaptadores.py
@dataclass(frozen=True)
class Achado:
    url: str; titulo: str; rotulo: str = ""; data_api: str | None = None; autoria: str | None = None

class Adaptador(Protocol):
    def listar(self, fonte: Fonte, obter: Callable[[str], bytes], *, max_paginas: int) -> Iterator[Achado]: ...

ADAPTADORES: dict[str, Adaptador]   # lista_html, wp_media, wp_posts, rss, json_indice, graphql, url_fixa, manual
```

| Adaptador | Paginação | Casas (t2) |
|---|---|---|
| `lista_html` | `parametros.paginacao = {tipo: nenhuma \| pagina \| ajax, padrao, max}` | Guepardo, Squadra, Bogari, HIX, IP, Atmos, Oceana, Genoa, Organon, Alaska, Sharp, Absoluto, AZ Quest; Brasil Capital por `admin-ajax.php?action=alm_get_posts` |
| `wp_media` | `page`/`per_page` até `X-WP-TotalPages` | Navi, Perfin, Kinea |
| `wp_posts`, `rss` | idem / sem paginação | Trígono, Moat, Charles River |
| `json_indice` | arquivo único | Verde (`/public/fundos/data/relatorios/<id>.json`), Encore |
| `graphql` | cursor | Velt (só o material público) |
| `url_fixa` | um documento por rodada | Real Investor, Constellation, lâminas SPX |
| `manual` | documento enviado pelo dono (`investir-gestoras fontes anexar <arquivo> --gestora ... --data ...`) | qualquer fonte com autorização individual |

`parametros.reescrever_host` cobre o caso da HIX (cartas antigas apontam para um IP que não responde). `obter` é sempre GET: os PDFs da Guepardo dão 404 em HEAD (t2).

### 3.4 Data real

`fontes/datas.py`, função pura e testada com os nomes reais da t2:

```python
@dataclass(frozen=True)
class DataDoc:
    referencia: date | None; precisao: str | None; publicacao: date | None; origem: str; regra: str

def datar(achado: Achado, fonte: Fonte, texto_primeira_pagina: str | None) -> DataDoc
```

- Ordem padrão: `pdf_texto`, `nome_arquivo`, `rotulo_pagina`, `api`. A fonte pode reordenar com `data_ordem`.
- A pasta `/wp-content/uploads/AAAA/MM/` nunca é usada. Evidência: errada em Organon, Perfin e Encore (t2, achado 1).
- Período vira o último dia: `2T26` → 2026-06-30 com `precisao='trimestre'`; `1S26` → 2026-06-30, `semestre`; `Mar05` → 2005-03-31, `mes`.
- Sem data confiável: `referencia=None`, `origem='desconhecida'`. O documento é indexado, **não** vai para a leitura de tese e conta como lacuna. Nunca se usa a data da coleta. Evidência: t1, os 68 links do acervo ficaram com a data do smoke.
- Divergência entre o índice e a 1ª página do PDF: vale o PDF, e a versão guarda a data relida.

### 3.5 Deduplicação

Nesta ordem, na indexação e de novo depois do download:

1. **URL canônica:** esquema `https`, host minúsculo sem `www.` duplicado, sem fragmento, sem `utm_*`, `fbclid`, `gclid`, com `reescrever_host` aplicado. `UNIQUE (url_canonica, periodo)`.
2. **sha256 dos bytes** igual ao de outro documento: o novo aponta `duplicata_de`, regra `sha256`.
3. **`texto_sha256`** igual (PDF reenviado com bytes diferentes, caso Organon): regra `texto_sha256`.
4. **Mesma gestora + título normalizado (`radar.base.sem_acento`, minúsculas, sem pontuação) + mesma `data_referencia`:** regra `titulo_data`. Só marca; não apaga.

Duplicata não vai para a leitura. O original é o de `indexado_em` mais antigo.

### 3.6 Taxa, retries e saúde

- **Sequencial por host.** Intervalo = maior entre `crawl_delay` do robots, `limites.intervalo_s` (padrão 5 s) e 10 s para `dados.cvm.gov.br`. Evidência: t1 registrou requisições paralelas à CVM antes de ler o atraso.
- **Na rodada:** até 3 tentativas para timeout, erro de rede, 429 e 5xx, com espera de 2 s, 8 s e 30 s mais ruído de até 20%, respeitando `Retry-After`. Sem nova tentativa para 401, 403, 404 e 410.
- **Entre rodadas:** com `n` erros consecutivos na etapa `indice`, a fonte só volta depois de `min(6 h × 2^(n−1), 7 dias)`.
- **Tamanho:** download interrompido acima de `limites.max_bytes`, `erro_classe='tamanho'`.
- **Requisição condicional:** `If-None-Match` e `If-Modified-Since` quando a versão anterior guardou os cabeçalhos; 304 vira `nao_modificado`.

Saúde por fonte, calculada de `tentativas` e `documentos` (sem coluna mutável):

```python
# fontes/saude.py
@dataclass(frozen=True)
class Saude:
    fonte: str; estado: str; ultimo_ok: str | None; erros_consecutivos: int; proxima_tentativa: str | None
    ultimo_documento: str | None; dias_sem_documento: int | None; atrasada: bool; motivo: str

def saude(c, reg: Registro, em: datetime | None = None) -> list[Saude]
```

`estado`: `saudavel`; `degradada` (≥ 3 erros seguidos); `quebrada` (≥ 8 erros seguidos ou 7 dias sem `ok`); `bloqueada` (último status `bloqueado_*`); `pausada`. `atrasada` quando `dias_sem_documento > 2 × frequencia_dias`. Casas de uma carta por ano (Absoluto, Sharp, Squadra) têm `frequencia_dias=365`; Bogari, parada desde abril de 2021, entra com `frequencia_dias=null` e nota (t2, achado 7).

### 3.7 Cotas e diversidade

- `limites.max_docs_rodada` por fonte: 5 na coleta recorrente; no backfill, `--lote` (padrão 20) por fonte.
- Notícias (`classe='noticia'`): no máximo 5 por gestora por semana, só metadados, gravadas no radar como `tipo='lead'`.
- A fila de leitura de tese (seção 5.3) é montada em rodízio por gestora: um documento de cada casa por volta, do mais novo para o mais velho. Nenhuma gestora passa de 25% dos documentos lidos no dia.

Evidência: t1, a busca da SPX ocupa o limite quando as outras vêm vazias; t2, achado 7, sobre frequência baixa. **Descartado:** priorizar por volume ou por recência global, que é o desenho que deixa uma casa dominar.

### 3.8 Backfill de 3 a 5 anos

- A indexação lista o arquivo inteiro que a página oferece. É barato e dá o inventário completo para o relatório.
- O download vai de `backfill_desde` (padrão `2021-12`, cinco anos) até hoje, do mais novo para o mais velho, em lotes. Não há cursor: o pendente é "documento sem versão e sem tentativa `ok`".
- Fontes mais curtas que 3 anos (Kinea Gama 2023, Organon 2021, Navi 2023, Perfin 2024) são baixadas inteiras e a profundidade real aparece no relatório.
- `url_fixa` não tem backfill. O histórico começa na primeira rodada.

```python
# fontes/ingestao.py
def indexar(c, fonte: Fonte, cli: httpx.Client, *, max_paginas: int = 50) -> dict
def baixar_pendentes(c, fonte: Fonte, cli: httpx.Client, *, lote: int, desde: str | None = None) -> dict
def rodar(reg: Registro | None = None, *, modo: str = "recorrente", gestoras: Sequence[str] | None = None,
          lote: int | None = None, max_minutos: float = 30, cli: httpx.Client | None = None) -> dict
def expurgar(c, em: datetime | None = None) -> dict            # retencao=efemera vencida ou já lida
def pendentes_de_leitura(c, *, limite: int, por_gestora: int) -> list[dict]   # rodízio; usado pela t6
def documento(c, doc_id: str) -> dict | None                   # documento + última versão
def abrir(caminho: Path | None = None) -> sqlite3.Connection
def abrir_leitura(caminho: Path | None = None) -> sqlite3.Connection | None
```

`pendentes_de_leitura` devolve só documento com `classe IN ('primaria','entrevista')`, `llm=true` na fonte, `extracao IN ('pypdf','html','texto')`, `data_origem <> 'desconhecida'` e `duplicata_de IS NULL`. A t6 passa quais já leu (seção 5.2).

### 3.9 O que muda no radar

Só o necessário para a notícia deixar de ser carta:

- `radar/base.py`: `TIPOS["lead"] = "Pista"`.
- `radar/feeds.py`: `fontes_google_news` passa a usar `g.get("item", "lead")`.
- `radar/padrao.json`: podcasts e YouTube com `"item": "lead"` enquanto não houver transcrição autorizada; `Dynamo (cartas)` continua como página de índice (só link e título, que é o que o crawler já faz) e ganha `"_politica"` citando esta ADR.
- `radar/coletor.py`: só `carregar_config` e `rodar_feeds`.
- Itens antigos: `investir-gestoras fontes reclassificar-noticias` lista, sem alterar, os `itens` com `tipo='carta'` e `fonte LIKE 'Notícias · %'` ou URL de `news.google.com`. Com `--aplicar`, exige backup recente (seção 8), grava a lista de ids em `backups/<ts>/reclassificados.json` e faz o `UPDATE`. A volta é o `UPDATE` inverso com a lista.

Transcrição: só entra como `classe='entrevista'` quando a fonte for a própria gestora ou o canal autorizar, com `permissao` verificada. O smoke da t1 mostrou robots barrando `/feeds/videos.xml` e os podcasts via Anchor: ficam como `lead`.

## 4. Ranking de gestores (t5)

### 4.1 Onde fica e o que não muda

Módulo novo `gestoras/ranking/`, banco `ranking.sqlite`. `radar/historico.py` e o fator de reputação continuam funcionando. A t5 faz duas correções pontuais no caminho antigo, porque a t1 mostrou que ele produz número errado hoje:

1. `historico.cotas_do_mes`: deixa de trocar de série. Fica só a linha da classe (`ID_SUBCLASSE` vazio). Se o CNPJ só tem subclasses no mês, o CNPJ sai do resultado e o horizonte fica sem dado. A docstring já promete isso. Teste com as três amostras reais da t1 em fixture reduzida.
2. `coletor.rodar_historico`: escolhe a CDA entre os meses aceitos por `cda.meses_completos`, e não `cdas[-2]`. Evidência: t1, "mecanismo observado para SPX".

A t5 toca só a função `rodar_historico` em `radar/coletor.py`; a t4 toca só `carregar_config` e `rodar_feeds`.

**Migração do fator (fase 2, desligada).** A t7 lê `cfg.get("reputacao_fonte", "historico")`. Com `"ranking"`, o fator de cada gestora passa a ser `0,8 + 0,4 × score/100` da estratégia de referência do mandato principal, só quando `confianca ∈ {alta, media}`; senão 1,0. Grava em `reputacao` com `origem='ranking:<execucao>'`. O padrão continua `historico` até o dono aceitar uma execução revisada. **Descartado:** trocar já. O fator muda a ordem do `/radar` em produção e a t8 ainda não revisou o ranking.

### 4.2 Unidade de análise

```
gestora ─┬─ estratégia (mandato + nome: "long only", "small caps", "long bias"...)
         │     ├─ veículo de referência (o que o investidor compra)
         │     └─ outros veículos (master, feeders, previdência, exclusivos)
```

- **Série** = `(cnpj_classe, id_subclasse)`, com `id_subclasse=''` para a classe. Fixada em `ranking/veiculos.json`. A série nunca muda sozinha. Evidência: t1, tabela "Resultado de `cotas_do_mes`".
- **Continuidade pré-RCVM 175.** A série da classe emenda com a série legada `CNPJ_FUNDO` de mesmo CNPJ, com `emenda_em` gravado. Qualquer outra sucessão (subclasse nova, incorporação, troca de CNPJ) só com `antecessora` e `antecessora_fonte` (URL de documento público) no `veiculos.json`. Sem vínculo documentado: lacuna.
- **Classe parou de reportar:** lacuna a partir da última cota. Nenhuma subclasse é escolhida no lugar.
- **Mandato** por veículo, não por gestora: `long_only`, `long_bias`, `long_short`, `macro`, com `mandato_fonte` (regulamento, lâmina ou classe ANBIMA) e `mandato_inferido: bool`. Evidência: t2 marcou vários "long only" como inferidos da classe ANBIMA.
- **Veículo de referência**, regra determinística gravada em `regra_referencia`: entre os veículos da estratégia com `papel ∈ {feeder, independente}`, abertos ao investidor comum (fora previdência, exclusivo e institucional restrito), o de início mais antigo; empate, o de maior mediana de cotistas nos últimos 12 meses. O `veiculos.json` pode fixar outro com `referencia: true` e `referencia_motivo`. O master serve para a CDA, não para o retorno do investidor.
- **Master e feeder** da mesma estratégia contam uma vez. O vínculo vem do BLC_2 da CDA (`CNPJ_FUNDO_CLASSE_COTA`) e é conferido contra o `veiculos.json`. Evidência: t1, Porto Alísios e Porto Seguro Master.
- **Feeder encerrado da mesma estratégia (emenda da issue #161).** Um fundo do cadastro (RCVM 175 ou `cad_fi.csv`) cujo master no BLC_2 pertence a uma estratégia de `veiculos.json` da mesma gestora entra direto nessa estratégia, com `referencia=0` e `regra_referencia='vinculado_feeder_blc2: ...'`. Feeder antigo sem CDA recente (fechado na migração CVM 175) é reconhecido pela série: para cada `<slug>/encerrado-<cnpj>`, compara-se a série diária com cada veículo vivo (`origem='veiculos.json'`, não cancelado) da mesma gestora e do mesmo CNPJ de gestor (`veiculos_gestores`; CNPJs divergentes nunca vinculam; sem registro em um dos lados vale a mesma gestora). A comparação usa só pares consecutivos de datas comuns separados por até 7 dias corridos (`max_intervalo_dias = 7`) e exige **todos** os critérios de `deduplicacao_feeder_encerrado` (`series.PARAMETROS_DEDUP_FEEDER`, versão `dedup-feeder-1`, gravado em `execucoes.parametros`): `min_dias_comuns ≥ 60` dias de retorno em comum; `correlacao_min ≥ 0,985` (Pearson); razão de volatilidade entre `razao_vol_min = 0,85` e `razao_vol_max = 1,15`; `tracking_error_anual_max ≤ 0,03` (3% a.a.); `mediana_diff_diaria_max ≤ 0,001` (0,1 p.p.); `dif_retorno_anual_max ≤ 0,05` (5 p.p. a.a.); desvio diário `≥ vol_diaria_min = 1e-6` (variância nula nunca vincula). Os critérios de escala impedem que um fundo com metade da exposição (correlação ≈ 1, vol pela metade) seja tomado por duplicata; as folgas de tracking error e de diferença média absorvem taxa diferente e caixa nos últimos dias antes do encerramento. Com mais de um par aprovado vence o menor tracking error, depois a maior correlação, depois o id da estratégia e, por fim, o id do veículo vivo. O vínculo grava `estrategia=<viva>`, `referencia=0` e `regra_referencia='vinculado_feeder_encerrado: ...'`, sem apagar a linha nem as cotas; o mandato inferido pelo cadastro não pesa. Estratégias do `veiculos.json` nunca se fundem entre si. `atualizar_cotas` aplica a regra ao final (e `atualizar_cadastro` quando já há cotas); `calcular` repete a detecção em memória com os parâmetros da execução, para banco montado à mão ou limiar alterado, e lista os feeders **encerrados** vinculados em `execucoes.resumo["feeders_encerrados_vinculados"]`.

`ranking/veiculos.json` (dono: t5), semeado com as classes de [cvm-classes-selecionadas.json](../../evidencias/issue-38/cvm-classes-selecionadas.json):

```
{ "schema_version": "veiculos-1",
  "estrategias": [ { "id": "guepardo/long-only", "gestora": "guepardo", "nome": "...", "mandato": "long_only",
                     "benchmark": "IBOV", "mandato_fonte": "...", "mandato_inferido": true,
                     "veiculos": [ { "cnpj_classe": "06035405000141", "id_subclasse": "", "papel": "feeder",
                                     "master": "12987189000137", "referencia": true, "referencia_motivo": "...",
                                     "antecessora": null, "antecessora_fonte": null } ] } ],
  "eventos_equipe": [ { "gestora": "verde", "data": "2024-04", "precisao": "mes", "evento": "...",
                        "url": "...", "fonte_tipo": "noticia", "confirmado": false } ] }
```

### 4.3 Benchmark por mandato

| Mandato | Benchmark principal | Secundário (descritivo) | Observação |
|---|---|---|---|
| `long_only` | IBOV | CDI | Estratégia de small caps usa SMLL; de dividendos, IDIV. Declarado por estratégia em `veiculos.json`. |
| `long_bias` | IBOV | CDI | Rankeado só contra outros long bias. A captura de alta e de baixa é a métrica central. |
| `long_short` | CDI | IBOV | IBOV só para beta e captura. |
| `macro` | CDI | — | Nunca comparado ao IBOV. Evidência: t1 (SPX Falcon Institucional Master, multimercado, eleito para o Ibovespa) e t2, achado 6. |

O ranking é **por mandato**. Não existe posição global nem score que misture mandatos. O fundo de ações de uma casa macro (Verde AM Ações, Kinea Gama, SPX Falcon/Patriot, Opportunity Lógica) é uma estratégia `long_only` ou `long_bias` própria, separada do multimercado da casa.

**Descartado para long bias:** (a) só CDI, que premia beta de bolsa em mercado de alta; (b) híbrido 50% IBOV + 50% CDI, que é um benchmark inventado, sem regulamento que o declare; (c) IPCA + X ou IMA-B: a t1 não confirmou série diária gratuita do IMA-B depois de 22/05/2023. Estratégia cujo regulamento declare IPCA+ fica com o benchmark principal da tabela e uma lacuna registrada.

Fontes das séries:

| Série | Fonte | `qualidade` |
|---|---|---|
| CDI | BCB SGS 12, em blocos datados (t1) | `oficial` |
| IBOV, SMLL, IDIV | CSV `data;nivel` que o dono põe em `$INVESTIR_HOME/gestoras/benchmarks/<CODIGO>.csv`, vindo da consulta manual à B3 | `oficial_manual` |
| IBOV, SMLL, IDIV | ETF do COTAHIST (BOVA11, SMAL11, DIVO11), baixado com `mercado.cotahist.baixar` e `ler_zip` | `proxy_etf` |

Regra: usa `oficial_manual` se o arquivo cobre a janela inteira; senão `proxy_etf`; senão a métrica relativa fica nula com motivo. Cada métrica grava `benchmark` e `benchmark_qualidade`, e a tela mostra o rótulo. O proxy carrega taxa de administração e erro de aderência do ETF, o que favorece o fundo comparado em alguns pontos-base por ano; a t5 mede a diferença entre proxy e oficial no ano que a t1 conferiu (2025: IBOV 33,95%, SMLL 30,70%, IDIV 29,99%) e publica no relatório. A data de início de cada ETF vem do próprio COTAHIST; janela anterior ao ETF fica sem benchmark de bolsa.

**Descartado:** Yahoo `^BVSP` (robots barrou no smoke; mensal não serve a drawdown); BCB SGS 7 (404 desde 2019); raspar a B3 (termos restringem automação); provedor "Dados B3" (chave e termos não verificados pela t1; fica como candidato).

### 4.4 Dados da CVM

- INF_DIARIO: anuais `HIST` 2000–2020 e mensais desde 2021-01. Colunas dos dois layouts: `CNPJ_FUNDO` ou `CNPJ_FUNDO_CLASSE`, `ID_SUBCLASSE` (ausente = vazio), `DT_COMPTC`, `VL_QUOTA`, `VL_PATRIM_LIQ`, `NR_COTST`.
- Cadastro: `registro_fundo_classe.zip` (fundo, classe, subclasse) e `cad_fi.csv` legado, que tem os cancelados com data.
- CDA: BLC_2 para master/feeder. As posições continuam no radar.
- Intervalo de 10 s entre downloads. Cada ZIP entra em `arquivos` com sha256; ZIP republicado com hash novo reprocessa o mês e o hash antigo fica no histórico.

### 4.5 Tabelas de `ranking.sqlite`

```sql
PRAGMA journal_mode = DELETE;

CREATE TABLE arquivos (                  -- proveniência; só acréscimo
    sha256 TEXT PRIMARY KEY, url TEXT NOT NULL, competencia TEXT NOT NULL, baixado_em TEXT NOT NULL,
    bytes INTEGER NOT NULL, linhas_lidas INTEGER
);
CREATE TABLE veiculos (                  -- cache: recarregado de veiculos.json + cadastro a cada execução
    id TEXT PRIMARY KEY,                 -- "<cnpj_classe 14 dígitos>:<id_subclasse ou ''>"
    estrategia TEXT NOT NULL, gestora TEXT NOT NULL,
    cnpj_fundo TEXT, cnpj_classe TEXT NOT NULL, id_subclasse TEXT NOT NULL DEFAULT '',
    nome TEXT NOT NULL, mandato TEXT NOT NULL, benchmark TEXT NOT NULL,
    papel TEXT NOT NULL CHECK (papel IN ('master','feeder','independente')),
    master TEXT, referencia INTEGER NOT NULL DEFAULT 0, regra_referencia TEXT,
    situacao TEXT, inicio_cadastro TEXT, cancelado_em TEXT,
    antecessora TEXT, antecessora_fonte TEXT, emenda_em TEXT,
    origem TEXT NOT NULL CHECK (origem IN ('veiculos.json','cadastro'))
);
CREATE TABLE veiculos_gestores (         -- cache aditivo (issue #161): CNPJ do gestor no cadastro CVM
    veiculo TEXT PRIMARY KEY, cnpj_gestor TEXT NOT NULL
);
CREATE TABLE cotas (                     -- cache reconstruível
    veiculo TEXT NOT NULL, dia TEXT NOT NULL, cota REAL NOT NULL, pl REAL, cotistas INTEGER,
    arquivo TEXT NOT NULL REFERENCES arquivos(sha256), PRIMARY KEY (veiculo, dia)
);
CREATE TABLE benchmarks (
    codigo TEXT NOT NULL, dia TEXT NOT NULL, nivel REAL NOT NULL,   -- CDI: índice acumulado, base 1 no primeiro dia
    origem TEXT NOT NULL, qualidade TEXT NOT NULL CHECK (qualidade IN ('oficial','oficial_manual','proxy_etf')),
    PRIMARY KEY (codigo, dia, qualidade)
);
CREATE TABLE execucoes (                 -- só acréscimo
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, corte TEXT NOT NULL,   -- último mês fechado, AAAA-MM
    parametros TEXT NOT NULL,            -- JSON: janelas, regimes, semente, blocos, versão do código
    entradas_sha TEXT NOT NULL,          -- sha256 de (arquivos usados + veiculos.json + benchmarks)
    resumo TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE metricas (                  -- só acréscimo
    execucao INTEGER NOT NULL REFERENCES execucoes(id), veiculo TEXT NOT NULL,
    janela TEXT NOT NULL,                -- '12m','36m','60m','120m','desde_inicio','regime:<nome>'
    metrica TEXT NOT NULL, valor REAL,   -- NULL = não calculável
    motivo TEXT NOT NULL DEFAULT '',     -- por que NULL, ou ressalva
    n_meses INTEGER, inicio TEXT, fim TEXT,
    benchmark TEXT, benchmark_qualidade TEXT,
    ic_baixo REAL, ic_alto REAL,
    PRIMARY KEY (execucao, veiculo, janela, metrica)
);
CREATE TABLE scores (                    -- só acréscimo; uma linha por estratégia com veículo de referência elegível
    execucao INTEGER NOT NULL REFERENCES execucoes(id), estrategia TEXT NOT NULL, veiculo TEXT NOT NULL,
    mandato TEXT NOT NULL, score REAL, posicao INTEGER, n_grupo INTEGER NOT NULL,
    confianca TEXT NOT NULL CHECK (confianca IN ('alta','media','baixa','sem_dados')),
    componentes TEXT NOT NULL,           -- JSON: métrica -> {valor, percentil}
    ressalvas TEXT NOT NULL DEFAULT '[]',-- JSON: mandato inferido, proxy, equipe mudou em <data>, encerrado...
    PRIMARY KEY (execucao, estrategia)
);
CREATE TABLE eventos_equipe (            -- cache de veiculos.json
    gestora TEXT NOT NULL, data TEXT NOT NULL, precisao TEXT NOT NULL, evento TEXT NOT NULL,
    url TEXT NOT NULL, fonte_tipo TEXT NOT NULL, confirmado INTEGER NOT NULL
);
```

### 4.6 Métricas

Todas são funções puras em `ranking/metricas.py` sobre séries `list[tuple[date, float]]`, testadas com séries sintéticas de resposta conhecida.

| Métrica (`metrica`) | Definição |
|---|---|
| `cagr` | `(C_fim / C_ini)^(365,25 / dias) − 1`, com as datas reais das cotas. |
| `excesso` | `(1 + cagr_fundo) / (1 + cagr_bench) − 1`, com o benchmark nas mesmas datas (último nível com data ≤ data da cota). |
| `vol` | Desvio-padrão dos log-retornos diários × √252. |
| `sortino` | `(cagr − cagr_cdi) / desvio_baixa`; `desvio_baixa` = raiz da média de `min(r_m − cdi_m, 0)²` mensal × √12. |
| `max_drawdown` | `min_t (C_t / max_{s≤t} C_s − 1)` em cota diária. Grava `pico_em` e `vale_em` em `motivo` como JSON. |
| `recuperacao_dias` | Dias corridos do vale até a primeira cota ≥ pico. NULL com `motivo='nao_recuperado'` se ainda não voltou. |
| `drawdown_relativo` | O mesmo sobre `C_t / B_t`. |
| `captura_alta`, `captura_baixa` | Meses com benchmark > 0 (< 0): `(∏(1+r_f))^(1/k) − 1` dividido por `(∏(1+r_b))^(1/k) − 1`. Exige k ≥ 12; senão NULL. Benchmark de bolsa do mandato; para `long_short` e `macro`, IBOV, só descritivo. |
| `pct_meses_acima` | Fração dos meses com `r_f > r_bench`. Para mandatos de CDI, substitui a captura no score. |
| `pior_mes`, `melhor_mes` | Retornos mensais extremos. |
| `rolling12_pct_excesso`, `rolling36_pct_excesso` | Fração das janelas móveis mensais com excesso > 0. Também `_mediana` e `_p10`. |
| `beta` | Covariância dos retornos mensais com o IBOV sobre a variância. Descritivo. |

- **Retorno mensal:** última cota do mês sobre a última do mês anterior, da mesma série.
- **Janelas** 12, 36, 60 e 120 meses terminando no último mês fechado, mais `desde_inicio`. A janela exige cota em ≥ 95% dos meses e nenhum buraco maior que 10 dias úteis; senão `valor=NULL`, `motivo='cobertura'`. Evidência: t1, cobertura varia por série.
- **Sanidade:** retorno diário com |r| > 15% vai para `ressalvas` e para o relatório. Não é apagado nem corrigido.
- **Stress nomeados** (janelas de calendário, parâmetros de `execucoes.parametros`): `regime:2020` = 2020-01-01 a 2020-12-31; `regime:2021-22` = 2021-06-01 a 2022-12-31; `regime:2024` = 2024-01-01 a 2024-12-31. Em cada uma: retorno do fundo, do benchmark, excesso e `max_drawdown` dentro da janela.
- **Regimes definidos pelos dados:** episódios de queda do IBOV ≥ 15% do pico ao vale (`regime:queda:<pico>`), com pico, vale e recuperação tirados da própria série; e períodos de Selic meta ≥ 12% a.a. (SGS 432, `regime:juro_alto:<início>`). Nenhuma data de episódio é escrita à mão.
- **Incerteza:** bootstrap em blocos do excesso mensal (bloco de 6 meses, 2.000 reamostragens, semente 38, tudo em `parametros`), IC de 90% em `ic_baixo`/`ic_alto` para `excesso`, mais `n_meses` em toda métrica.
- **Confiança:** `alta` se n ≥ 60 e o IC de 90% do excesso exclui zero; `media` se n ≥ 36; `baixa` se 12 ≤ n < 36; `sem_dados` abaixo de 12.

### 4.7 Sobrevivência, encerrados e mudança de equipe

- O universo de cada execução é toda classe cujo gestor no cadastro seja uma gestora do registro, de classe ANBIMA de ações ou multimercado, **inclusive canceladas** (`cad_fi.csv` e `registro_fundo_classe`). Entram em `veiculos` com `origem='cadastro'` e `cancelado_em`.
- Estratégia encerrada fica nas janelas em que existiu, com `ressalvas: ["encerrado em <data>"]`, e conta na sobrevivência (`vivos_inicio`, `encerrados_na_janela`) de cada janela em que estava viva no início.
- **Janela truncada (emenda da issue #161).** Janela fixa (`12m`, `36m`, `60m`, `120m`) só compõe posição, score e percentil se o veículo cobre a janela **inteira** até o corte. Encerrou antes do último dia útil (seg–sex) do mês de corte com cobertura válida e ≥ 12 meses até o encerramento: as métricas parciais da janela são gravadas, com `motivo` (ou a chave `nota` no JSON de drawdown/recuperação) e `ressalvas` marcados `encerrou na janela (N de M meses)`, e ficam fora do grupo elegível daquela coluna. O feeder vinculado à estratégia viva (seção 4.2) não conta como estratégia encerrada; o fundo encerrado distinto continua no universo, na sobrevivência e na seção de encerrados do relatório.
- Limite declarado no relatório: o registro foi montado em 2026 com casas que existem hoje. O viés de seleção das gestoras não é corrigido; só o viés entre fundos das casas listadas. O snapshot do cadastro é o atual (t1).
- Mudança de equipe: `eventos_equipe`, semeado com a tabela da t2. O ranking não recorta a série. Mostra o evento na linha do tempo e acrescenta a ressalva "equipe mudou em `<data>`" quando o evento cai dentro da janela. Evento só de notícia fica `confirmado=0`. A Kinea não foi pesquisada (t2): lacuna.
- Data de disponibilidade: a cota tem `DT_COMPTC`. A CDA tem competência e pode ser republicada depois do sigilo; o ranking não usa posição, e a tese usa a CDA com defasagem explícita (seção 5.6).

### 4.8 Score de performance

Só dentro do mandato, só para o veículo de referência, só com n ≥ 36 meses e grupo com ≥ 5 estratégias elegíveis. Fora disso, `score=NULL` e a tela mostra as métricas cruas. Elegível = janela fixa **completa** de 60 ou 36 meses até o corte (seção 4.7, emenda da issue #161): `n_grupo` e os percentis contam só essas estratégias; quem encerrou no meio da janela fica com `score=NULL`, `posicao=NULL` e componentes sem percentil.

`score` = média simples, × 100, dos percentis no grupo de:

1. `excesso` na maior janela disponível entre 60 e 36 meses;
2. `rolling36_pct_excesso` (ou `rolling12_pct_excesso` se n < 72);
3. `captura_baixa`, invertida (mandatos de bolsa) ou `pct_meses_acima` (mandatos de CDI);
4. `drawdown_relativo`, invertido (bolsa) ou `max_drawdown`, invertido (CDI);
5. `sortino`.

Componente nulo sai da média e entra em `ressalvas`; com menos de 3 componentes, `score=NULL`. Pesos iguais de propósito: sem dados para calibrar, peso diferente seria opinião disfarçada. A t5 publica a tabela de componentes ao lado do score.

**Separação.** `scores.score` mede performance do veículo. A qualidade de tese (seção 5.5) e a saúde da fonte (seção 3.6) são outras tabelas, outros módulos, outras colunas na tela. Nenhuma função soma ou multiplica as três. Evidência: pedido original e o ranking Moody's Local citado pela Real Investor, que a t2 trata como pista de marketing a recalcular.

```python
# ranking/
def carregar_veiculos(caminho: Path | None = None) -> dict                      # veiculos.py
def atualizar_cadastro(c, cli) -> dict                                          # cvm.py
def atualizar_cotas(c, cli, *, desde: str, ate: str, lote_meses: int = 12) -> dict
def serie(c, veiculo: str, inicio: date | None = None, fim: date | None = None) -> list[tuple[date, float]]  # series.py
def serie_benchmark(c, codigo: str, inicio: date, fim: date) -> tuple[list[tuple[date, float]], str]         # benchmarks.py
def calcular(c, *, corte: str | None = None, parametros: dict | None = None) -> int   # score.py → id da execução
def ultima_execucao(c) -> dict | None
def tabela(c, execucao: int, mandato: str) -> list[dict]                        # para o painel e o relatório
def linha_do_tempo(c, execucao: int, estrategia: str) -> dict                   # cota, benchmark, drawdowns, eventos
```

## 5. Agentes de tese (t6)

### 5.1 Papéis

| Agente | Lê | Escreve | Modelo | Sem modelo |
|---|---|---|---|---|
| **Descoberta** (`teses/triagem.py`) | Texto do documento (`teses.evidencia.texto_do_artefato`), dicionário de entidades | `gt_leituras`, `gt_mencoes` | Não usa | É o modo normal: acha empresas citadas, o parágrafo e a página. |
| **Leitor de tese** (`teses/leitor.py`) | Texto saneado e delimitado, lista de empresas da triagem | `gt_propostas` (crua, com trechos) | Fronteira | Não roda. Nenhuma tese é criada por regra. |
| **Analista fundamentalista independente** (`teses/analista.py`) | Só emissor, ticker e datas. `pesquisa.fatos` (`conhecidos`, `ttm`, `anuais`) em duas datas, triagem e valuation. **Não recebe o texto da gestora.** | `afirmacoes` do terminal com `autor='gestoras.analista'`, `lacunas` | Opcional, só para redigir o mecanismo como hipótese | Completo: números, preço implícito, alavancagem. |
| **Contraditório** (`teses/contraditorio.py`) | Proposta validada + saída do analista | `gt_pareceres` | Fronteira, de outro fornecedor que o leitor quando houver | Checagens mecânicas (abaixo). |
| **Verificador de evidência** (`teses/verificador.py`) | Proposta, texto, `evidencias` | `evidencias` do terminal, `gt_teses_versoes`, `gt_rejeicoes` | Python sempre. Segunda checagem opcional com modelo | Completo. |

A descoberta de **fontes** é da t4 (seção 2.5). Aqui, "descoberta" é achar, nos documentos já coletados, onde há empresa e possível tese.

### 5.2 Estrutura reaproveitada

| Necessidade | Peça existente | Uso |
|---|---|---|
| Bytes e texto por hash | `teses.evidencia.guardar`, `texto_do_artefato` | Leitura do texto; detecção de adulteração. |
| Trecho literal e página | `teses.evidencia.localizar`, `pagina_do_trecho`, `conferir_citacao`; `terminal.evidencia.conferir_trecho`, `contem_numero` | Validador do leitor e verificador. |
| Evidência persistida | `terminal.evidencia.registrar(c, EvidenciaEntrada(fonte='gestora', sha256=..., localizador='p. N', publicado_em=..., as_of=..., trecho=...))` | Toda afirmação atribuída aponta para `evidencias.id`. |
| Isolamento de conteúdo externo | `terminal.modelos.sanear`, `embrulhar`, `DIRETIVA`; `terminal.leitor.contexto_suspeito` | O texto da carta é dado, nunca instrução (ADR 003). |
| Chamada e custo | `terminal.modelos.chamar`, `gravar_chamada`, `Conta`, teto `INVESTIR_LLM_TETO_USD_DIA` | `agente='gestoras.leitor'`, `'gestoras.contraditorio'`, `'gestoras.verificador'`, `'gestoras.analista'`; `investigacao=None`. |
| Fatos point-in-time | `pesquisa.fatos.conhecidos/ttm/anuais(c, emissor, conceito, em)` | Analista, em `em = data do documento` e `em = hoje`. |
| Analista determinístico | `terminal.agentes.fundamentalista`, `agentes.valuation`, `pesquisa.triagem` | Base do analista independente. |
| Debate com juiz mecânico | `teses.debate` (`_ARG`, `julgar_argumento`, `POSICOES`) | Formato e juiz do contraditório. |
| Falsificador mensurável | `terminal.falsificadores.registrar`, `checar`; `teses.modelo.Medida` e `METRICAS` | Falsificadores e resultado ao longo do tempo. |
| Lacuna | `terminal.lacunas` | Item da rubrica ausente; empresa ambígua. |
| Fila | `fontes.ingestao.pendentes_de_leitura` (derivada, sem tabela nova) | A fila de leitura é "documento elegível ainda sem linha em `gt_leituras`". A fila do terminal (`terminal/fila.py`) fica intocada. |

Uma única extensão em código existente, da t6: em `terminal/modelo.py`, acrescentar `"gestora"` ao `Literal` `Fonte`. A coluna `evidencias.fonte` não tem `CHECK`. Entrevista e transcrição usam `"imprensa"` quando o canal é de terceiro e `"gestora"` quando é canal da própria casa.

**Descartado: pedir leitura pela fila do terminal.** `investigacoes.trabalhar` consome todo pedido pendente como investigação, e o painel é o único escritor da fila (ADR 002). Marcar pedidos com um tipo novo exigiria mudar o trabalhador da #7. Ler um documento fora da ordem é comando (`investir-gestoras teses ler <documento>`); o botão no painel fica fora desta missão, declarado como lacuna.

### 5.3 Fluxo por documento

```
documento (primária ou entrevista autorizada; data conhecida; llm=true)
  └─ 1 triagem ............ menções: empresa resolvida, parágrafo literal, página        → gt_leituras, gt_mencoes
      ├─ sem empresa ...... leitura encerrada como "sem_empresa" (não é erro)
      └─ 2 leitor ......... proposta por empresa, com trechos literais por item da rubrica → gt_propostas
          └─ 3 validador .. cada trecho confere? página? número consta? contexto suspeito?
              └─ 4 analista (em paralelo, cego para o texto da gestora)                    → afirmacoes, lacunas
                  └─ 5 contraditório .. argumentos com referência; juiz mecânico           → gt_pareceres
                      └─ 6 verificador . registra evidências, aplica a rubrica             → gt_teses_versoes | gt_rejeicoes
```

- Fila em rodízio por gestora, teto de 25% por casa por dia (seção 3.7).
- Documento longo: `sanear` corta em 60.000 caracteres. O leitor divide por página em blocos de até 50.000 caracteres com uma página de sobreposição; cada bloco é uma chamada.
- Cada etapa grava início, fim, entradas (sha) e saída em `gt_leituras_etapas`. Rodar de novo o mesmo documento com o mesmo modelo e prompt é idempotente pelo hash.
- Documento com `retencao=efemera`: as etapas 1 a 6 rodam antes do expurgo; a t6 chama `fontes.ingestao.expurgar` ao fim da leitura.

### 5.4 Modelos, custo e modo determinístico

- `INVESTIR_LLM` continua sendo a chave única: `nenhum` (padrão), `claude` ou `codex`. Com `nenhum`, rodam triagem, analista, checagens mecânicas e verificador; o resultado são menções, hipóteses próprias numéricas e catalisadores oficiais. **Nenhuma tese atribuída nasce sem leitor.**
- Papéis com modelo recebem configuração própria, lida só por `gestoras/teses/modelos.py`:

| Variável | Formato | Padrão |
|---|---|---|
| `INVESTIR_LLM_GESTORAS_LEITOR` | `executor[:modelo]` | executor de `INVESTIR_LLM`, com o modelo de fronteira dele |
| `INVESTIR_LLM_GESTORAS_CONTRADITORIO` | idem | o **outro** executor, se a CLI existir (`shutil.which`); senão o mesmo, com `independencia='mesma_familia'` gravado no parecer |
| `INVESTIR_LLM_GESTORAS_VERIFICADOR` | idem | o mesmo do contraditório |
| `INVESTIR_LLM_GESTORAS_CHAMADAS_RODADA` | inteiro | 12 |

- "Modelo de fronteira" é o mais capaz da CLI no dia da implementação, fixado por nome em `modelos.py` e gravado em `chamadas_modelo.modelo`. A escolha é por qualidade de leitura, não por custo: um leitor fraco inventa paráfrase e o validador rejeita tudo. Sugestão a confirmar pela t6: `claude:claude-opus-5-5` para o leitor e o modelo padrão de `rodar_codex` para contraditório e verificador. O executor é `pesquisa.debate.EXECUTORES[nome]` com `functools.partial(..., modelo=...)`; `terminal/modelos.py` não muda.
- **Teto.** Toda chamada passa por `terminal.modelos.chamar(c_terminal, None, agente, ...)`. O teto diário em dólares e em chamadas é o mesmo do terminal, somado no mesmo banco. Teto atingido: a leitura para, o documento volta à fila, a etapa registra `teto diário`. Com o padrão de 200 chamadas por dia e cerca de três chamadas por documento, cabem na ordem de 60 documentos por dia; o backfill de leitura começa pelos 8 documentos mais recentes de cada casa. Subir o teto é decisão do dono.
- **Isolamento.** A unit do terminal avisa que as CLIs de assinatura não funcionam com `ProtectHome=true`. A unit `investir-gestoras-teses.service` da t7 roda determinística por padrão. O modo com modelo roda à mão (`investir-gestoras teses trabalhar --limite N`, com o usuário que tem as credenciais) até o dono decidir a pendência da ADR 003.

### 5.5 Contrato da tese e rubrica

`gestoras/teses/modelo.py` (pydantic, `extra='forbid'`, base `teses.modelo.Registro`):

```python
Item = Literal["percepcao_variante", "mecanismo", "valuation", "cenarios", "riscos", "falsificadores", "catalisadores"]

class Trecho(Registro):
    texto: str = Field(min_length=20, max_length=1200)   # literal
    pagina: int | None = None                            # preenchida pelo validador com pagina_do_trecho

class ItemRubrica(Registro):
    item: Item
    origem: Literal["gestora", "propria", "ausente"]
    resumo: str = ""                                     # nas palavras do agente; nunca exibido como citação
    trechos: list[Trecho] = []                           # obrigatório se origem == "gestora"
    evidencias: list[str] = []                           # ids de `evidencias`, preenchidos pelo verificador
    afirmacoes: list[str] = []                           # ids de `afirmacoes` do analista, se origem == "propria"

class CatalisadorCitado(Registro):
    descricao: str
    data_inicio: date | None; data_fim: date | None      # só o que o texto diz; intervalo quando o texto dá intervalo
    precisao: Literal["dia", "mes", "trimestre", "semestre", "ano"] | None
    trecho: Trecho
    impacto: str = ""                                    # o que muda, com unidade, se o texto disser
    medida: Medida | None = None                         # teses.modelo.Medida, quando mensurável

class PosicaoDivulgada(Registro):
    fonte: str                                           # "cda:<nome_radar>"
    competencia: str                                     # AAAA-MM da carteira
    coletada_em: date                                    # quando o radar gravou
    peso: float | None; quantidade: float | None
    defasagem_dias: int                                  # data do documento − fim da competência
    variacao: Literal["nova", "aumentou", "reduziu", "zerou", "estavel", "sem_comparacao"]

class TeseGestora(Registro):
    schema_version: Literal["tese-gestora-1"] = "tese-gestora-1"
    gestora: str                                         # slug
    empresa: str                                         # id de entidade: "empresa:cvm:<cd>", "empresa:sec:<cik>", "empresa:ext:<slug>"
    ticker: str | None
    nome_citado: str                                     # como aparece no texto
    lado: Literal["comprado", "vendido", "indefinido"]
    documento: str                                       # id em fontes.sqlite
    artefato_sha256: str
    url: str
    data_documento: date; data_origem: str; data_precisao: str
    classe_documento: Literal["primaria", "entrevista"]
    autoria: str                                         # quem assina; "a gestora" se a carta não é assinada
    autoria_trecho: Trecho | None                        # onde o documento diz quem assina, se disser
    itens: list[ItemRubrica]                             # exatamente os 7 itens, cada um uma vez
    catalisadores: list[CatalisadorCitado] = []
    posicao: PosicaoDivulgada | None = None              # separada do texto; nunca vira "a gestora disse"
    hipoteses_proprias: list[str] = []                   # ids de afirmações do analista, rotuladas
```

Portões do verificador, em ordem. O primeiro que falha decide:

| # | Portão | Falha → |
|---|---|---|
| 1 | Documento `primaria` ou `entrevista` com permissão; notícia nunca | `rejeitada: fonte_noticia` |
| 2 | `data_origem ≠ desconhecida` | `rejeitada: sem_data` |
| 3 | Empresa resolvida para uma entidade (seção 5.7) | `rejeitada: empresa_nao_resolvida` (ambígua vira lacuna) |
| 4 | Todo trecho de item `gestora` confere literalmente (`conferir_trecho`) e tem página quando é PDF | `rejeitada: trecho_nao_confere` |
| 5 | `contexto_suspeito` falso em todos os trechos | `rejeitada: injecao_suspeita` |
| 6 | Número citado no resumo consta no trecho (`contem_numero`) | o item volta a `ausente` |
| 7 | Há `mecanismo` de origem `gestora` com trecho | `mencao` (empresa citada sem tese) |
| 8 | Marketing: os trechos só falam do fundo, da casa, de rentabilidade passada ou de posição sem porquê | `rejeitada: marketing` |
| 9 | Segunda checagem (com modelo, se ligado): "o trecho sustenta o resumo?" → `sustenta`, `nao_sustenta`, `ambiguo` | `nao_sustenta`: item volta a `ausente`; `ambiguo`: fica, com ressalva |
| 10 | Já existe versão da mesma tese com o mesmo `hash` | `rejeitada: duplicada` |

Classificação final:

- `tese_completa`: os 7 itens com origem `gestora`, e ao menos um catalisador com data ou intervalo no texto.
- `tese_parcial`: `mecanismo` de origem `gestora` mais ao menos um outro item `gestora`. Os itens que faltam viram `lacunas` do terminal. Os que o analista preencheu aparecem como **hipótese própria**, com rótulo e cor diferentes na tela, nunca misturados aos da gestora.
- `mencao`: só registro em `gt_mencoes`.
- `rejeitada`: linha em `gt_rejeicoes` com motivo e o trecho que falhou.

`qualidade_tese` = número de itens de origem `gestora` (0 a 7), mais as ressalvas (`entrevista`, `data_precisao`, `independencia`, `ambiguo`). É uma contagem, não um score ponderado, e não entra no ranking de performance.

**Sem cota.** Nenhuma função recebe "quantas teses produzir". Documento sem tese encerra como `sem_tese`, e o relatório mostra quantos foram assim, por casa. Evidência: t1, "usar volumes para forçar teses premiaria disponibilidade e repetição".

### 5.6 Posição divulgada

Vem de `radar.carteiras` (`fonte='cda:<nome_radar>'`, `periodo`), lida em modo `ro`. O verificador procura a competência mais recente **anterior** à data do documento e grava `PosicaoDivulgada` com `defasagem_dias`. A tela escreve "posição de `<competência>`, divulgada com defasagem" em bloco próprio. Posição nunca preenche item da rubrica e nunca é citada como fala da gestora. Sem carteira para a casa ou papel em sigilo (`cda.fundos_em_sigilo`): `posicao=None` com motivo. Evidência: t1, "a CDA demonstra posição divulgada, sem evidenciar a justificativa da casa".

### 5.7 Nomes sem ticker

```python
# teses/entidades.py
@dataclass(frozen=True)
class Entidade:
    id: str; nome: str; tickers: tuple[str, ...]; cnpj: str | None; pais: str | None; origem: str

@dataclass(frozen=True)
class Resolucao:
    estado: Literal["resolvida", "ambigua", "nao_listada", "desconhecida"]
    entidade: Entidade | None; candidatas: tuple[Entidade, ...]; regra: str

def dicionario(cp=None, cm=None, ct=None) -> "Dicionario"       # pesquisa.emissores, mercado.emissores, terminal nos+apelidos, apelidos.json
def mencoes(texto: str, dic: "Dicionario") -> list[dict]        # {nome_citado, inicio, fim, pagina, paragrafo, resolucao}
def resolver(nome: str, dic: "Dicionario", contexto: str = "") -> Resolucao
```

- Fontes do dicionário: `pesquisa.sqlite:emissores` (nome, CNPJ, CIK, tickers), `mercado.sqlite:emissores` (ticker → CNPJ, nome), `terminal.sqlite:nos` e `nos_apelidos`, e `gestoras/teses/apelidos.json` versionado (nome de uso → id; por exemplo o nome comercial que difere da razão social).
- Normalização com `radar.base.sem_acento`, sem sufixos societários (`S.A.`, `SA`, `Holding`, `Participações`, `ON`, `PN`).
- Ticker explícito (`radar.base.TICKER_RE`) resolve direto se existir no dicionário.
- Um candidato: `resolvida`. Mais de um: `ambigua`, vira lacuna com as candidatas, sem chute. Empresa estrangeira ou fechada: `nao_listada`, id `empresa:ext:<slug>`, tese aceita sem ticker e sem analista.
- O leitor pode propor um nome; ele só vale se `resolver` chegar a `resolvida` ou `nao_listada`. Apelido novo entra em `apelidos.json` por PR.

### 5.8 Tabelas em `terminal.sqlite` (aditivas)

Criadas por `gestoras.teses.banco.preparar(c)`, chamada pelos comandos da t6 e nunca por `terminal.banco.conectar`. Prefixo `gt_` (teses) e `gc_` (catalisadores). Guardas de só acréscimo geradas como em `terminal/banco.py`.

```sql
CREATE TABLE IF NOT EXISTS gt_leituras (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    documento TEXT NOT NULL, artefato_sha256 TEXT NOT NULL, gestora TEXT NOT NULL,
    ts TEXT NOT NULL, modo TEXT NOT NULL CHECK (modo IN ('deterministico','llm')),
    prompt_versao TEXT NOT NULL, leitor TEXT NOT NULL DEFAULT 'nenhum',
    resultado TEXT NOT NULL CHECK (resultado IN ('sem_empresa','sem_tese','mencoes','teses','erro','teto','adiada')),
    resumo TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS gt_leituras_doc ON gt_leituras(documento);
CREATE TABLE IF NOT EXISTS gt_leituras_etapas (
    leitura INTEGER NOT NULL REFERENCES gt_leituras(id), etapa TEXT NOT NULL,
    inicio TEXT NOT NULL, fim TEXT, entradas_sha TEXT NOT NULL, saida_sha TEXT, erro TEXT,
    chamada INTEGER                      -- chamadas_modelo.id
);
CREATE TABLE IF NOT EXISTS gt_mencoes (
    id TEXT PRIMARY KEY,                 -- "m" + sha256(artefato|empresa|inicio)[:15]
    leitura INTEGER NOT NULL REFERENCES gt_leituras(id), gestora TEXT NOT NULL, documento TEXT NOT NULL,
    empresa TEXT, nome_citado TEXT NOT NULL, resolucao TEXT NOT NULL, pagina INTEGER,
    trecho TEXT NOT NULL CHECK (length(trecho) <= 1200), evidencia TEXT REFERENCES evidencias(id)
);
CREATE TABLE IF NOT EXISTS gt_propostas (
    id INTEGER PRIMARY KEY AUTOINCREMENT, leitura INTEGER NOT NULL REFERENCES gt_leituras(id),
    conteudo TEXT NOT NULL, hash TEXT NOT NULL, chamada INTEGER
);
CREATE TABLE IF NOT EXISTS gt_teses (
    id TEXT PRIMARY KEY,                 -- "t" + sha256(gestora|empresa|lado)[:15]
    gestora TEXT NOT NULL, empresa TEXT NOT NULL, ticker TEXT, lado TEXT NOT NULL, criada_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gt_teses_versoes (
    tese TEXT NOT NULL REFERENCES gt_teses(id), n INTEGER NOT NULL,
    ts TEXT NOT NULL, documento TEXT NOT NULL, data_documento TEXT NOT NULL,
    estado TEXT NOT NULL CHECK (estado IN ('tese_completa','tese_parcial')),
    qualidade INTEGER NOT NULL CHECK (qualidade BETWEEN 0 AND 7),
    conteudo TEXT NOT NULL,              -- JSON de TeseGestora
    hash TEXT NOT NULL,                  -- teses.modelo.hash_conteudo(conteudo)
    leitura INTEGER NOT NULL REFERENCES gt_leituras(id), parecer INTEGER,
    ressalvas TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (tese, n), UNIQUE (tese, hash)
);
CREATE TABLE IF NOT EXISTS gt_pareceres (
    id INTEGER PRIMARY KEY AUTOINCREMENT, proposta INTEGER NOT NULL REFERENCES gt_propostas(id),
    ts TEXT NOT NULL, modo TEXT NOT NULL, autor TEXT NOT NULL, independencia TEXT NOT NULL,
    conteudo TEXT NOT NULL,              -- argumentos no formato de teses.debate._ARG, com o julgamento mecânico
    veredito TEXT NOT NULL CHECK (veredito IN ('de_pe','fragil','quebrada','evidencia_insuficiente'))
);
CREATE TABLE IF NOT EXISTS gt_rejeicoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, leitura INTEGER NOT NULL REFERENCES gt_leituras(id),
    gestora TEXT NOT NULL, documento TEXT NOT NULL, empresa TEXT, nome_citado TEXT,
    motivo TEXT NOT NULL CHECK (motivo IN ('fonte_noticia','sem_data','empresa_nao_resolvida','trecho_nao_confere',
        'injecao_suspeita','marketing','mencao_simples','sem_mecanismo','duplicada','sem_autoria','esquema_invalido')),
    detalhe TEXT NOT NULL DEFAULT ''
);
```

A ordem das versões de uma tese é `data_documento`, depois `n`. Backfill grava carta antiga depois de carta nova sem quebrar a história.

### 5.9 Histórico, diff e resultado

```python
# teses/historico.py
def versoes(c, tese: str) -> list[dict]                          # ordenadas por data_documento
def diff(a: dict, b: dict) -> dict                               # por item: entrou | saiu | mudou | igual; lado; posição; catalisadores
def linha_do_tempo(c, tese: str, cm=None, cr=None) -> dict       # versões + posição CDA por competência + preço + falsificadores checados
def resultado(c, tese: str, em: date, cm=None) -> dict           # retorno do papel desde cada versão, contra o benchmark do mandato
```

- `diff` é determinístico e compara conteúdo estruturado. Mudança só de `resumo` com os mesmos trechos conta como `igual`.
- Falsificador com `Medida` vai para `terminal.falsificadores.registrar` com `sujeito='gt:<tese>'`; `falsificadores.checar` já grava a checagem por data.
- `resultado` é descritivo. Sem preço em `mercado.sqlite` para a data, devolve lacuna.

### 5.10 Contraditório sem modelo

Checagens mecânicas, cada uma um argumento no formato `_ARG` com `refs` conferíveis por `teses.debate.julgar_argumento`:

1. O preço já exige o que a tese promete? (`triagem:crescimento_exigido_5a`, `triagem:retorno_implicito`.)
2. Número da tese contradito por fato publicado até a data do documento (`pesquisa.fatos.ttm` com `em=data_documento`).
3. A casa reduziu ou zerou a posição depois do documento (CDA posterior).
4. Tese sem falsificador mensurável.
5. Catalisador citado já vencido sem evidência de ocorrência.

Com modelo, o contraditório recebe o pacote (proposta validada, fatos do analista, estas checagens) e devolve argumentos no mesmo formato; o juiz mecânico descarta referência inexistente e número que não fecha.

### 5.11 Ponte com a oficina

Nada vai para a oficina nem para a memória sozinho (ADR 002). `investir-gestoras teses rascunho <tese> --autor <quem>` monta um `TeseGuiada` com as citações (`Citacao` com `artefato_sha256`, `trecho`, `localizador='p. N'`, `publicado_em`) e chama `teses.oficina.criar`. É gesto explícito do dono, como `terminal.explorador.rascunho_tese_guiada`. A partir daí valem a verificação e o debate da oficina.

```python
# teses/pipeline.py
def ler_documento(c, doc_id: str, *, conta: Conta, exes: dict[str, Executor | None] | None = None,
                  cp=None, cm=None, cr=None, hoje: date | None = None) -> dict
def trabalhar(*, limite: int = 3, por_gestora: int = 1, max_segundos: float = 900) -> dict
# teses/banco.py
def preparar(c) -> None
def gravar_versao(c, tese: TeseGestora, leitura: int, estado: str, parecer: int | None, ressalvas: list[str]) -> tuple[str, int]
def listar(c, *, gestora: str | None = None, empresa: str | None = None, estado: str | None = None) -> list[dict]
def rejeicoes(c, *, gestora: str | None = None, desde: str | None = None) -> list[dict]
```

## 6. Calendário de catalisadores (t6)

### 6.1 Fontes

| Origem (`origem`) | De onde | Reuso | Estado inicial |
|---|---|---|---|
| `ipe` | CVM IPE: categoria "Calendário de Eventos Corporativos" e entregas de resultado, fato relevante, aviso | `mercado.noticias.CVM` e `_csv_do_zip` para baixar e abrir o ZIP; parser próprio em `catalisadores/fontes.py`, porque `parse_ipe` descarta a categoria de calendário e `noticias.tipo` tem `CHECK` que não a aceita | `confirmado` quando o documento traz a data; `ocorrido` para entrega já feita |
| `sec` | `submissions` do emissor (8-K com itens, 10-Q, 10-K) | `pesquisa.sec.SUBMISSIONS`, `pesquisa.artefatos.obter` (UA e intervalo já tratados), `terminal.evidencia.resolver_sec` | `ocorrido` para protocolo feito; `inferido` para o próximo, pela regra de prazo |
| `gestora` | `CatalisadorCitado` de uma tese aceita | evidência do trecho | `inferido`, com o intervalo do texto |
| `ri` | Página de RI anexada à mão (`investir-gestoras catalisadores anexar`) | `teses.evidencia.baixar` | `confirmado` se a página traz a data |
| `falsificador` | `falsificadores.checar_ate` de tese do terminal ou de `gt:<tese>` | `terminal.falsificadores.listar` | `inferido` (prazo de checagem, não evento) |
| `setorial` | Só calendário oficial de divulgação anexado (ANP, ANEEL, IBGE, BCB) | idem `ri` | `confirmado` |

Lacunas declaradas: não há coletor genérico de RI nem calendário de guidance nesta missão. Guidance só entra pelo IPE (fato relevante ou comunicado) ou por anexo manual. Calendário de resultados de agregador (Nasdaq e semelhantes) fica fora, pelo motivo da t3 da missão #7: sem licença de dado aberto.

### 6.2 Regras de data

1. **Sem data na fonte, sem data no banco.** `data_inicio` e `data_fim` vêm do documento ou de uma regra nomeada. A data da coleta nunca vira data de evento.
2. **Intervalo é intervalo.** "No segundo semestre de 2027" grava 2027-07-01 a 2027-12-31, `precisao='semestre'`. Não se escolhe um dia.
3. **`inferido` exige `regra`.** Regras admitidas: `texto_da_gestora` (o trecho é a evidência), `prazo_regulatorio` (prazo legal de ITR, DFP, 10-Q ou 10-K contado do fim do período; a t6 cita a norma no registro e confere o texto normativo antes de codificar o número de dias), `checar_ate`. Padrão histórico ("costuma divulgar na 2ª semana") **não** é regra admitida.
4. **`confirmado` exige evidência oficial com a data escrita**: `evidencias.id` de fonte `cvm`, `sec`, `ri` ou calendário oficial.
5. **`ocorrido` e `invalidado` exigem evidência do fato** (o documento entregue, o 8-K, o comunicado de cancelamento). Prazo vencido sem evidência não muda o estado: a tela mostra a marca derivada "vencido, sem confirmação".
6. Mudança de data pela companhia: novo estado `confirmado` com a nova data em `nota` e novo registro de catalisador ligado por `substitui`.

### 6.3 Tabelas (aditivas, em `terminal.sqlite`)

```sql
CREATE TABLE IF NOT EXISTS gc_catalisadores (
    id TEXT PRIMARY KEY,                 -- "k" + sha256(sujeito|tipo|data_inicio|data_fim|origem|ref)[:15]
    sujeito TEXT NOT NULL,               -- id de entidade ("empresa:cvm:...") ou "macro:<tema>"
    ticker TEXT,
    tipo TEXT NOT NULL CHECK (tipo IN ('resultado','assembleia','provento','evento_corporativo','regulatorio',
                                       'guidance','dado_setorial','macro','vencimento','checagem','outro')),
    descricao TEXT NOT NULL,
    data_inicio TEXT NOT NULL CHECK (date(data_inicio) = data_inicio),
    data_fim TEXT NOT NULL CHECK (date(data_fim) = data_fim AND data_fim >= data_inicio),
    precisao TEXT NOT NULL CHECK (precisao IN ('dia','mes','trimestre','semestre','ano')),
    origem TEXT NOT NULL CHECK (origem IN ('ipe','sec','ri','gestora','falsificador','setorial')),
    regra TEXT NOT NULL DEFAULT '',      -- obrigatória quando o primeiro estado é 'inferido'
    evidencia TEXT REFERENCES evidencias(id),
    impacto TEXT NOT NULL DEFAULT '',    -- o que muda se acontecer
    medida TEXT,                         -- JSON de teses.modelo.Medida, quando mensurável
    substitui TEXT REFERENCES gc_catalisadores(id),
    autor TEXT NOT NULL, registrado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS gc_catalisadores_data ON gc_catalisadores(data_inicio);
CREATE TABLE IF NOT EXISTS gc_estados (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    catalisador TEXT NOT NULL REFERENCES gc_catalisadores(id), ts TEXT NOT NULL,
    estado TEXT NOT NULL CHECK (estado IN ('confirmado','inferido','ocorrido','invalidado')),
    evidencia TEXT REFERENCES evidencias(id), nota TEXT NOT NULL DEFAULT '', autor TEXT NOT NULL,
    CHECK (estado = 'inferido' OR evidencia IS NOT NULL)
);
CREATE TABLE IF NOT EXISTS gc_vinculos (
    catalisador TEXT NOT NULL REFERENCES gc_catalisadores(id),
    alvo TEXT NOT NULL,                  -- "gt:<tese>", "oficina:<id>", "tema:<id>"
    papel TEXT NOT NULL CHECK (papel IN ('gatilho','confirma','falsifica')),
    ts TEXT NOT NULL, autor TEXT NOT NULL, PRIMARY KEY (catalisador, alvo, papel)
);
```

O estado vigente é o último de `gc_estados`. O registro de um catalisador e o primeiro estado entram na mesma transação (`terminal.banco.gravar`).

```python
# catalisadores/
def registrar(c, cat: Catalisador, estado: str, evidencia: str | None, autor: str, nota: str = "") -> str
def mudar_estado(c, catalisador: str, estado: str, evidencia: str | None, autor: str, nota: str = "") -> None
def vincular(c, catalisador: str, alvo: str, papel: str, autor: str) -> None
def calendario(c, *, de: date, ate: date, sujeitos: Sequence[str] | None = None, estados: Sequence[str] | None = None) -> list[dict]
def coletar_ipe(c, cli, *, ano: int, emissores: set[str]) -> dict
def coletar_sec(c, cp, *, ciks: set[str]) -> dict
def da_tese(c, tese: str, n: int) -> list[str]
def reconciliar(c, hoje: date) -> dict      # liga entrega do IPE/SEC a catalisador aberto do mesmo sujeito e tipo → 'ocorrido'
```

Escopo de emissores: os que têm tese em `gt_teses`, tese na oficina ou nó em tema do terminal. Não é o mercado inteiro.

### 6.4 Tela `/catalisadores`

`web/catalisadores.py` (t6) com `async def tela(request) -> Response` e `async def detalhe(request) -> Response`. Lê `terminal.sqlite` por `terminal.banco.abrir_leitura` e tolera a ausência das tabelas `gc_*` (mostra o estado vazio com a explicação). Conteúdo: lista por data, com filtro de estado, sujeito e janela; cada linha mostra o intervalo com a precisão ("2º sem. 2027", nunca um dia fabricado), estado, origem, link para `/evidencia/{id}`, teses ligadas e a marca "vencido, sem confirmação". A t7 troca `Route("/catalisadores", terminal.catalisadores)` por `catalisadores.tela` e acrescenta `/catalisadores/{id}`.

## 7. Observabilidade e execução (t7)

### 7.1 Métricas

`cobertura/metricas.py` abre os bancos em modo `ro` e devolve um dicionário estável:

```python
def coletar(em: datetime | None = None, *, dias: int = 30) -> dict
# { "em", "registro_sha", "overlay_erros": [...],
#   "gestoras": [ { "slug", "mandato", "fontes": [ {id, estado, saude, ultimo_ok, erros_7d, atrasada} ],
#       "documentos": {indexados, baixados, com_texto, sem_texto, duplicatas, sem_data, por_classe: {...}, mais_antigo, mais_novo},
#       "leitura": {lidos, pendentes, sem_empresa, sem_tese, mencoes},
#       "rejeicoes": {motivo: n}, "teses": {tese_completa, tese_parcial}, "catalisadores": {confirmado, inferido, ocorrido, invalidado},
#       "frescor_dias", "llm": {chamadas, validas, custo_lista_usd}, "ranking": {estrategias, com_score, confianca: {...}} } ],
#   "diversidade": { "gestoras_com_documento", "gestoras_com_tese", "maior_fatia_leitura", "maior_fatia_teses", "hhi_teses", "alerta": [...] },
#   "llm": { "hoje": gasto_hoje, "tetos": tetos_diarios, "por_agente": {...} },
#   "lacunas": [ ... ] }
```

- Custo de modelo: `chamadas_modelo WHERE agente LIKE 'gestoras.%'`.
- Diversidade: alerta quando uma gestora passa de 25% dos documentos lidos ou das teses aceitas na janela, e quando menos de 8 casas têm tese.
- Lacunas: toda gestora `sem_arquivo`, fonte `bloqueada`, documento `sem_texto` ou `sem_data`, estratégia sem score e o motivo.

`cobertura/relatorio.py`: `gerar(saida_md: Path, saida_json: Path, *, dias: int = 30) -> dict`. Uma linha por gestora das 32, inclusive as sem fonte, com a justificativa individual. Destino na missão: `docs/evidencias/issue-38/cobertura.md` e `.json`.

### 7.2 Jobs

| Unit | Comando | Quando (America/Bahia) | Escreve em |
|---|---|---|---|
| `investir-gestoras-ingestao` | `investir-gestoras fontes rodar --max-min 30` | diário, 05:50 | `gestoras/`, `teses/artefatos`, `radar/` (leads) |
| `investir-gestoras-backfill` | `investir-gestoras fontes backfill --lote 20 --max-min 40` | diário, 01:10, 02:10, 03:10 e 04:10 | idem |
| `investir-gestoras-ranking` | `investir-gestoras ranking atualizar --lote-meses 12 && ... calcular` | domingo, 03:30 | `gestoras/` |
| `investir-gestoras-teses` | `investir-gestoras teses trabalhar --limite 3` | a cada 30 min | `terminal/`, `gestoras/` (expurgo) |
| `investir-gestoras-catalisadores` | `investir-gestoras catalisadores coletar && ... reconciliar` | diário, 07:10 | `terminal/` |
| `investir-gestoras-cobertura` | `investir-gestoras cobertura relatorio --saida $INVESTIR_HOME/gestoras/cobertura` | diário, 07:40 | `gestoras/` |

- Todas `Type=oneshot`, com o endurecimento de `investir-terminal.service`, `ReadOnlyPaths=/var/lib/investir` e `ReadWritePaths` só do que a tabela lista. `EnvironmentFile=-/etc/investir/gestoras.env`.
- O backfill termina sozinho: sem pendente, sai com `status='vazio'`. O backfill do ranking é o mesmo comando em lotes de 12 meses, do mais novo para o mais velho, até 120 meses.
- `deploy/investir-atualizar.sh`: novas units em `UNITS`, timers no `enable`, e `install -d` de `/var/lib/investir/gestoras`, `/var/lib/investir/gestoras/benchmarks` e `/var/lib/investir/backups` antes do `daemon-reload` (`tests/test_deploy.py` cobra as três listas).
- Smoke real: `tests/test_gestoras_smoke.py`, com `pytest.mark.skipif(not os.environ.get("INVESTIR_SMOKE_REDE"))`. Só leitura, uma fonte por adaptador, respeitando robots e intervalo. Sem a variável, não roda; o CI e o atualizador não a definem. **Descartado:** marcador com `addopts` no `pyproject.toml`, que obrigaria três partes a editar o mesmo bloco.

### 7.3 Painel

`web/gestoras.py` (t7): `/gestoras` (cobertura por casa, saúde das fontes, diversidade, custo), `/gestoras/ranking` (uma tabela por mandato, com confiança, benchmark e rótulo de proxy), `/gestoras/{slug}` (fontes, documentos, teses, linha do tempo da estratégia com drawdowns e eventos de equipe) e `/gestoras/teses/{id}` (versões, diff, posição com defasagem, hipóteses próprias rotuladas, rejeições). Leitura apenas. Performance, qualidade de tese e saúde de fonte aparecem em colunas separadas, sem número combinado.

## 8. Migração, backup e rollback

**O que muda em dado existente:** nada de estrutura. Bancos novos (`gestoras/fontes.sqlite`, `gestoras/ranking.sqlite`); tabelas `gt_*` e `gc_*` novas em `terminal.sqlite`, criadas com `IF NOT EXISTS`; nenhum `ALTER`, nenhum `DROP`. A única alteração de linha existente é opcional e manual: reclassificar notícias antigas do radar de `carta` para `lead` (seção 3.9).

```python
# cobertura/backup.py  (comando: investir-gestoras backup criar|verificar|restaurar)
BANCOS = ("radar/radar.sqlite", "terminal/terminal.sqlite", "terminal-fila/fila.sqlite", "teses/teses.sqlite",
          "gestoras/fontes.sqlite", "gestoras/ranking.sqlite")

def criar(destino: Path | None = None) -> dict          # $INVESTIR_HOME/backups/<AAAAMMDD-HHMMSS>/
def verificar(pasta: Path) -> dict
def restaurar(pasta: Path, *, confirmar: bool = False) -> dict
def recente(horas: int = 24) -> Path | None             # usado pelos comandos que alteram dado existente
```

- `criar` usa `sqlite3.Connection.backup` (cópia consistente mesmo com escrita em curso e com WAL), roda `PRAGMA integrity_check` na cópia e grava `manifesto.json`: arquivo, bytes, sha256, contagem de linhas por tabela, hash do `sqlite_master`, SHA do checkout (`git rev-parse HEAD`, ou "indisponível"), e contagem e bytes de `teses/artefatos` (endereçados por conteúdo e imutáveis: listados, não copiados).
- O manifesto não contém valor de variável de ambiente nem conteúdo de `radar.json`: só `existe: true/false`.
- `restaurar` sem `--confirmar` só mostra o que faria. Com a flag: exige que nenhum job esteja escrevendo (obtém `BEGIN IMMEDIATE` em cada banco de destino; não chama `systemctl`), faz um backup do estado atual e então copia.
- Comandos que alteram linha existente (`reclassificar-noticias --aplicar`, troca de `reputacao_fonte`) recusam rodar sem `recente()`.

**Ordem de implantação** (para o dono; nada disso é feito nesta missão):

1. No VPS, rodar o [auditor somente leitura da t1](../../evidencias/issue-38/auditoria-producao.sh) e guardar a saída: é a primeira evidência real de SHA, timers e contagens.
2. `investir-gestoras backup criar` e `verificar`.
3. Atualizar o código. Os jobs novos criam os bancos novos.
4. Conferir `/gestoras`, só então decidir a reclassificação das notícias antigas e, depois da revisão do ranking, `reputacao_fonte`.

**Rollback.** Voltar o checkout ao SHA anterior e desabilitar os timers `investir-gestoras-*`. O código antigo ignora os bancos novos e as tabelas `gt_*`/`gc_*`. Dois pontos pedem atenção: (a) itens `lead` no radar: o código antigo os mostra com o rótulo cru; o `UPDATE` inverso com `reclassificados.json` desfaz os reclassificados, e os leads novos podem ficar ou ser descartados pela triagem; (b) evidências com `fonte='gestora'` em `terminal.sqlite`: o pydantic antigo recusa esse valor ao ler `Evidencia`; as telas do terminal só as alcançam por `/evidencia/{id}` vindo das telas novas, que não existem no código antigo. Se for preciso apagar tudo, `restaurar` do backup do passo 2.

## 9. Divisão de arquivos

Regra: cada arquivo tem um dono. Quem não é dono não edita. Arquivo novo fora da lista entra no subpacote do dono.

| Parte | Pode criar ou editar | Só leitura (importa, não edita) |
|---|---|---|
| **t4** fontes e ingestão | `src/investir/gestoras/__init__.py` (conteúdo fixo), `gestoras/cli.py`, `gestoras/fontes/**`; `radar/base.py` (só `TIPOS`), `radar/feeds.py`, `radar/padrao.json`, `radar/coletor.py` (**só** `carregar_config` e `rodar_feeds`); `pyproject.toml` e `uv.lock` (script `investir-gestoras`, dependência `cryptography`); `tests/test_gestoras_fontes.py`, `tests/fixtures/gestoras/fontes/**`, ajustes em `tests/test_radar.py` pelos leads; `docs/missoes/issue-38/t4.md`, `docs/radar-fontes.md` | `teses/evidencia.py`, `terminal/modelos.py`, `radar/cda.py` |
| **t5** ranking | `gestoras/__init__.py` (conteúdo fixo), `gestoras/ranking/**` (inclui `veiculos.json`); `radar/historico.py`, `radar/coletor.py` (**só** `rodar_historico` e `_zip_inf_diario`); `tests/test_gestoras_ranking.py`, `tests/fixtures/gestoras/ranking/**`, ajustes em `tests/test_radar.py` só nos testes de histórico; `docs/missoes/issue-38/t5.md` | `radar/cda.py`, `mercado/cotahist.py`, `sources/bcb.py`, `gestoras/fontes/registro.json` (slugs) |
| **t6** teses e catalisadores | `gestoras/__init__.py` (conteúdo fixo), `gestoras/teses/**`, `gestoras/catalisadores/**`; `terminal/modelo.py` (**só** `"gestora"` em `Fonte`); `web/catalisadores.py`; `tests/test_gestoras_teses.py`, `tests/test_catalisadores.py`, `tests/fixtures/gestoras/teses/**`; `docs/missoes/issue-38/t6.md` | `teses/**`, `terminal/**` (resto), `pesquisa/**`, `mercado/noticias.py`, `radar/base.py`, `gestoras/fontes/ingestao.py` (`pendentes_de_leitura`, `documento`, `expurgar`) |
| **t7** integração | `gestoras/cobertura/**`; `web/gestoras.py`, `web/app.py`, `web/paginas.py` (navegação), `web/terminal.py` (**só** remover `catalisadores` de `_em_breve`), `web/radar.py` (link para o ranking novo), `web/static/**`; `radar/jogo.py` e `radar/coletor.py` (**só** a chave `reputacao_fonte`, depois de t4 e t5 integradas); `deploy/**`; `tests/test_gestoras_cobertura.py`, `tests/test_gestoras_smoke.py`, `tests/test_deploy.py`, `tests/test_web.py`; `README.md`, `docs/terminal-research/painel.md`, `docs/missoes/issue-38/t7.md`, `docs/evidencias/issue-38/cobertura.*`, amostra real em `docs/evidencias/issue-38/amostra-teses.*` | tudo de t4, t5 e t6 |

Pontos de contato e como não colidem:

- `radar/coletor.py` tem três donos de **funções diferentes**; a t7 só entra depois das outras duas. `tests/test_radar.py` idem, por bloco de teste.
- t6 depende de três funções da t4 (`pendentes_de_leitura`, `documento`, `expurgar`) e do formato de `teses/artefatos`. Enquanto a t4 não estiver integrada, a t6 testa com fixtures que gravam direto por `teses.evidencia.guardar` e com um `fontes.sqlite` criado pelo SQL da seção 3.1, copiado para a fixture.
- t7 depende das assinaturas das seções 3.6, 3.8, 4.8, 5.11 e 6.3. Mudança de assinatura em t4–t6 tem de aparecer no `tN.md` da parte.
- Nenhuma parte edita `terminal/banco.py`, `terminal/modelos.py`, `terminal/evidencia.py`, `teses/evidencia.py`, `teses/oficina.py`, `teses/debate.py`, `pesquisa/fatos.py` ou `store.py`.

## 10. Política de revisão

- **A missão #38 exige revisão humana antes de merge em `main`.** O PR final (`mission/38` → `main`) fica aberto para o dono, sem rótulo de merge automático. Motivo adicional ao pedido: `deploy/investir-atualizar.sh` segue `main` por padrão (t1) e instala o que encontrar depois dos testes; merge em `main` é deploy.
- Os PRs das partes entram em `mission/38` depois do check, como o orquestrador define. Isso não chega a `main`.
- A missão #7 apareceu como automática apesar de o objetivo mencionar revisão. Fica registrado como divergência a confirmar com o dono (seção 11). A t8 (revisão independente) confere, antes do PR final, que o rótulo da #38 pede revisão humana.
- Nenhuma parte faz merge, deploy, publicação ou ordem. Nenhuma parte aplica a reclassificação de notícias nem troca `reputacao_fonte` em produção.

## 11. Pendências do dono (com o padrão adotado enquanto não decide)

| Pendência | Padrão adotado | Origem |
|---|---|---|
| Dynamo: pedir autorização à gestora? | `metadados`, `llm=false` | t2 |
| Sharp, Alaska, Perfin, Tarpon: cópia privada integral? | `efemera` (7 dias, depois só hash, link e trechos citados) | t2 |
| Níveis oficiais de IBOV, SMLL e IDIV: o dono fornece o CSV? | `proxy_etf` rotulado | t1 |
| Uso das assinaturas `claude`/`codex` por job e unit sem `ProtectHome` | Jobs determinísticos; leitura com modelo à mão | ADR 003 |
| Teto diário de modelo para o backfill de leitura | US$ 2,00 e 200 chamadas (o atual) | `terminal/modelos.py` |
| Trocar o fator de reputação para o ranking novo | `reputacao_fonte="historico"` | seção 4.1 |
| Reclassificar notícias antigas do radar para `lead` | Não aplicado; comando em modo de listagem | seção 3.9 |
| Política de merge da #38 (a #7 apareceu como auto) | Revisão humana obrigatória | pedido original |
| Auditoria real do VPS (SHA, timers, contagens) | Lacuna aberta; rodar o auditor da t1 antes de implantar | t1 |

## 12. Riscos

- **Produção desconhecida.** A t1 não confirmou SHA nem esquema do VPS. Todo o desenho é aditivo por isso, mas a tabela `ajustes` e o cache da CDA em produção podem diferir do checkout.
- **Layout de site muda.** Cada adaptador depende de HTML de terceiros. A saúde por fonte e o relatório existem para a quebra aparecer em um dia, e não em silêncio.
- **Proxy de benchmark.** ETF não é o índice. O rótulo fica visível e a diferença é medida; ainda assim, excesso pequeno contra proxy não sustenta conclusão.
- **Mandato inferido.** Vários "long only" vêm da classe ANBIMA (t2). O ranking carrega a ressalva até alguém ler o regulamento.
- **Leitor com modelo erra por omissão.** O validador barra o que não confere, não o que o leitor deixou de extrair. A amostra real da t7 mede isso à mão em alguns documentos.
- **Custo.** Com o teto atual, ler cinco anos de 28 fontes leva semanas. É escolha: diversidade e documentos recentes primeiro.
- **Interpretação de termos de uso** não é parecer jurídico (t2). A política é conservadora e reversível por autorização registrada.
