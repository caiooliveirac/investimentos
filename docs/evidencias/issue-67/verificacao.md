# Evidências de verificação documental — issue #67

Data: 05/12/2026. Branch de trabalho recebida em `8bd4b00`; base comum com a referência local da main: `9c0a264`; main local: `463bd61`. Não houve acesso ao GitHub, servidor de produção ou base real.

## Resultado da suíte

`uv run pytest -q`, executado uma vez ao final da revisão, como usuário comum (UID diferente de zero): **301 passed, 1 warning in 54.05s**. Saída integral em [pytest.txt](pytest.txt). O aviso de depreciação já existe na base. Não foram modificados testes.

## Sondas locais de fatos novos

[Saída](sondas-locais.txt) de cinco asserções com diretórios e bancos temporários, BCB simulado e uma empresa fictícia. Não foram utilizadas redes de produção ou ferramentas de modelo. As sondas confirmam o comportamento atual, não são provas de um conserto no produto:

- `web/dados.integridade()` com banco inexistente retorna íntegra/zero eventos; `web/paginas.selo()` exibe "Memória íntegra".
- `web/meus_dados.ler_formulario()` com renda e sem gastos marca campos faltantes; após salvar no diretório temporário, `config.load_state_file()` retira a marca e `server.ritual_diario()` grava proposta com BCB simulado.
- `terminal/universo.carregar()` com um emissor fictício já classificado, seguido de carga sem SIC/setor, perde classificação.
- `terminal/universo.carregar()` com lista vazia substitui o país por zero linhas.
- `terminal/agentes.valuation()` com triagem artificial e crescimento implícito igual a zero devolve lacuna em vez de estimativa.

Os novos testes de regressão propostos para essas situações são critérios de M1/M2/M3/M5, não mudanças realizadas nesta issue.

## Checagem documental automatizada

O script lê os cinco documentos finais, as duas propostas, a especificação t3 e a linha de roadmap do README. Verifica destinos de links relativos, âncoras de cabeçalho, referências a caminhos expandidos, intervalos de linha e nomes de testes nos documentos finais. A validação de sentido das afirmações foi manual, conforme [Revisão independente](../../roadmap/debate.md#revisão-independente). Caminhos intencionais de ramos locais são verificados com `git cat-file`, sem rede. Cada consulta do checklist foi executada em SQLite em memória a partir dos esquemas do código: nada em `/var/lib/investir` foi lido.

Resultado:

```text
8 documentos novos + README, 98 links relativos (incluindo âncoras), 445 referências a caminhos, 315 intervalos de linha, 5 nomes de testes (nos 5 finais).
8 missões com 8 campos cada; ordem e vínculos do roadmap conferidos.
Dependências exigidas (resumo; etapas/autorizações estão nos textos):
M1 nenhuma
M2 M1
M3 M1
M4 M1, M2, M3
M5 M2, M4
M6 M2, M3, M4, M5
M7 M4, M5, M6
M8 M5, M6, M7
14 consultas SQLite em 6 esquemas em memória, nenhuma base real.
Formatos comuns de endereço de contato/chave nos cinco finais: 0 (busca limitada, não garantia universal).
Erros: 0
```

### Escopo Git e preservação do histórico

`git merge-base HEAD origin/main` → `9c0a2648a2219ad5435e77c7c6fd3063df08e306`. Não há branch local chamada `main`, por isso a comparação usa a ref local `origin/main`.

Após o primeiro commit de revisão, antes de acrescentar os anexos de QA:

```text
$ git diff --stat origin/main...24d3bf9
 README.md                                 |   1 +
 docs/evidencias/issue-65/pytest.txt       |  12 ++
 docs/evidencias/issue-65/verificacao.txt  |  44 ++++
 docs/missoes-propostas.md                 | 142 +++++++++++++
 docs/missoes/issue-43/t3.md               |  41 ++++
 docs/roadmap.md                           |  70 +++++++
 docs/roadmap/debate.md                    | 113 ++++++++++
 docs/roadmap/diagnostico.md               | 127 +++++++++++
 docs/roadmap/propostas/proposta-codex.md  | 325 +++++++++++++++++++++++++++++
 docs/roadmap/propostas/proposta-gemini.md | 336 ++++++++++++++++++++++++++++++
 docs/roadmap/visao-e-metas.md             |  23 ++
 11 files changed, 1234 insertions(+)
```

A comparação direta entre as duas pontas não tem o mesmo significado. O delta que só existe na referência local da main é anterior à issue #67:

```text
$ git log --oneline 9c0a264..origin/main
463bd61 Radar: histórico acha o fundo da gestora mesmo com a carteira recente sob sigilo (#60)
0829c5e Radar: histórico das gestoras usa o mês completo da CDA, não o penúltimo do cache (#59)
$ git diff --stat 9c0a264..origin/main
 src/investir/radar/coletor.py | 20 +++++++++++++++-----
 tests/test_radar.py           |  9 ++++++++-
 2 files changed, 23 insertions(+), 6 deletions(-)
```

A comparação `git diff --stat origin/main` inclui esses dois arquivos na direção inversa, mesmo quando não há edição de produto na missão. Não houve merge, rebase, cherry-pick nem reaplicação dos patches de CDA. A comparação da contribuição a partir da base comum está limitada a docs/ e uma linha de link no README da entrega t3; a parte t4 não tocou o README. Antes do commit, `git diff --check`, `git diff --exit-code 8bd4b00 -- src tests deploy pyproject.toml uv.lock README.md SPEC.md docs/roadmap/propostas docs/missoes/issue-43/t3.md` retornaram sem alteração de escopo. A base anterior a #43 só ganha documentos; nenhum documento preexistente é apagado ou reescrito.

## Script usado na checagem de documentos

Para repetir, a partir da raiz de uma cópia local do repositório, executar o bloco com Python 3. Não consulta a rede, não altera código ou bancos reais, não imprime valores suspeitos de contato/chave.

```python
from pathlib import Path
import ast
import re
import sqlite3
import subprocess
from urllib.parse import unquote, urlsplit
from collections import defaultdict

root = Path.cwd()
files = [Path('docs/roadmap.md'), Path('docs/missoes-propostas.md'), *sorted(Path('docs/roadmap').glob('*.md')), *sorted(Path('docs/roadmap/propostas').glob('*.md')), Path('docs/missoes/issue-43/t3.md')]
assert len(files) == 8
finals = files[:5] # 2 + 3
errors = []
def check(cond, description):
    if not cond:
        errors.append(description)
def anchors(p):
    # GitHub: lowercase, punctuation removed (unicode letters preserved),
    # spaces become hyphens, duplicates get a numerical suffix.
    seen = defaultdict(int)
    out = set()
    fenced = False
    for line in p.read_text().splitlines():
        if re.match(r'^\s*(?:```|~~~)', line):
            fenced = not fenced
        if fenced:
            continue
        m = re.match(r'^#{1,6}\s+(.+?)\s*#*$', line)
        if not m:
            continue
        title = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', m.group(1))
        slug = re.sub(r'[^\w -]', '', title.lower()).replace(' ', '-')
        key = slug if seen[slug] == 0 else f'{slug}-{seen[slug]}'
        seen[slug] += 1
        out.add(key)
    return out

links = paths = line_refs = symbols = 0
for p in [*files, Path('README.md')]:
    # inline links, not literal API routes and not external URLs
    for m in re.finditer(r'!?\[[^]\n]+\]\(([^\s)]+)\)', p.read_text()):
        u = urlsplit(m.group(1))
        if u.scheme or u.netloc:
            continue
        target = p.parent / unquote(u.path) if u.path else p
        links += 1
        check(target.exists(), f'{p}: link ausente {m.group(1)}')
        if u.fragment and target.is_file() and target.suffix == '.md':
            check(unquote(u.fragment) in anchors(target), f'{p}: âncora ausente {m.group(1)}')
    if p not in finals:
        continue

    def expand(s):
        if '{' not in s:
            return [s]
        m = re.search(r'\{([^{}]+)\}', s)
        if not m:
            return [s]
        return [z for part in m.group(1).split(',') for z in expand(s[:m.start()]+part+s[m.end():])]
    for m in re.finditer(r'`((?:src/investir/|tests/|deploy/|exemplos/)[^`\s]+|pyproject\.toml|SPEC\.md(?::\d+(?:-\d+)?)?)`', p.read_text()):
        part = m.group(1)
        # skip references to planned paths (none under these prefixes),
        # expand brace patterns for existing files.
        if part == 'tests/test_catalisadores.py':
            for ref in ('origin/claude/project-thread-nmz7su','origin/mission/38'):
                check(subprocess.run(['git','cat-file','-e',f'{ref}:{part}'],capture_output=True).returncode==0,
                      f'{ref}:{part}')
            paths += 2
            continue
        pa, sep, suffix = part.partition(':')
        for name in expand(pa):
            target = Path(name)
            if '*' in name:
                check(bool(list(root.glob(name))), f'{p}: glob sem resultados {name}')
                paths += 1
                continue
            paths += 1
            check(target.exists(), f'{p}: referência ausente {name}')
            if target.is_file():
                if suffix.startswith(':'):
                    sym = suffix[1:]
                    if sym.startswith('test_'):
                        symbols += 1
                        check(any(isinstance(node, ast.FunctionDef) and node.name == sym for node in ast.walk(ast.parse(target.read_text()))), f'{p}: teste ausente {part}')
                elif sep:
                    total = len(target.read_text().splitlines())
                    for span in suffix.split(','):
                        if re.fullmatch(r'\d+(?:-\d+)?',span):
                            line_refs += 1
                            ns = list(map(int,span.split('-')))
                            check(1 <= ns[0] <= ns[-1] <= total, f'{p}: linha inválida {part} ({total} linhas)')

missions = Path('docs/missoes-propostas.md').read_text()
blocks = list(re.finditer(r'^## (M[1-8]) — .+$',missions,re.M))
order = [b.group(1) for b in blocks]
check(order == [f'M{i}' for i in range(1,9)], 'missões ausentes ou fora de ordem')
fields = ['Título da issue','Objetivo','Por que agora','Critérios de aceite','Riscos','Dependências','Tamanho','Equipe sugerida']
deps = {}
for i, m in enumerate(blocks):
    b = missions[m.end():blocks[i+1].start() if i+1<len(blocks) else missions.index('## Decisões e ações')]
    keys = re.findall(r'^- \*\*([^:*]+):\*\*', b, re.M)
    keys = [k.replace(' (mais tarde)','') for k in keys]
    check(keys == fields, f'{m.group(1)}: campos {keys}')
    dep = re.search(r'^- \*\*Dependências:\*\* (.+)',b,re.M).group(1)
    # "pode ir em paralelo" is not a dependency. Ranges indicate dependencies of all listed.
    # Restrict to required dependency sentence + explicit prerequisite M2 for M6.
    necessary = dep.split('. ')[0]
    deps[m.group(1)] = sorted(set(re.findall(r'\bM[1-8]\b', necessary)))
    for x in deps[m.group(1)]:
        check(order.index(x)<i, f'{m.group(1)}: dependência fora da ordem {x}')
    criteria = b.split('- **Critérios de aceite:**',1)[1].split('- **Riscos:**',1)[0]
    check(len(re.findall(r'^  \d+\. ',criteria,re.M)) >= 4,f'{m.group(1)}: critérios insuficientes')
    for a in re.findall(r'(tests/test_\w+\.py)',criteria):
        check(Path(a).is_file(),f'{m.group(1)}: teste citado inexistente {a}')
    check('uv run pytest -q' in criteria,f'{m.group(1)}: sem comando de teste')
road = Path('docs/roadmap.md').read_text()
check(re.findall(r'\| \[(M\d+)\]\(missoes-propostas\.md#[^)]*\) \|',road)==order,'roadmap não aponta uma vez para cada missão')
for n in range(1,6):
    check(bool(re.search(rf'\| \*\*{n}\. ',Path('docs/roadmap/visao-e-metas.md').read_text())), f'meta {n} ausente')

def schema(name,var='SCHEMA'):
    p=Path('src/investir')/name
    for node in ast.parse(p.read_text()).body:
        if isinstance(node,ast.Assign) and any(isinstance(x,ast.Name) and x.id==var for x in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f'Schema ausente: {name}:{var}')
schemas = {
    'investir.sqlite':schema('store.py'),
    'mercado.sqlite':schema('mercado/base.py')+schema('analise/adaptador.py','SCHEMA_PONTUACAO'),
    'radar/radar.sqlite':schema('radar/base.py'),
    'pesquisa/pesquisa.sqlite':schema('pesquisa/banco.py')+schema('pesquisa/conviccao.py'),
    'terminal/terminal.sqlite':schema('terminal/banco.py')+schema('terminal/banco.py','CACHE'),
    'terminal-fila/fila.sqlite':schema('terminal/fila.py'),
}
sql_count=0
for db, query in re.findall(r'^sqlite3 -readonly (\S+) "([^"]+)"$',Path('docs/roadmap/diagnostico.md').read_text(), re.M):
    with sqlite3.connect(':memory:') as c:
        c.executescript(schemas[db])
        for q in query.split(';'):
            if q.strip():
                sql_count+=1
                c.execute(q).fetchall()
print(f'{len(files)} documentos novos + README, {links} links relativos (incluindo âncoras), {paths} referências a caminhos, {line_refs} intervalos de linha, {symbols} nomes de testes (nos 5 finais).')
print('8 missões com 8 campos cada; ordem e vínculos do roadmap conferidos.')
print('Dependências exigidas (resumo; etapas/autorizações estão nos textos):')
for m in order:
    print(m, ', '.join(deps[m]) or 'nenhuma')
print(f'{sql_count} consultas SQLite em 6 esquemas em memória, nenhuma base real.')
# Conteúdo pessoal/segredo: busca conservadora de formatos comuns, sem expor correspondências.
suspeitos = 0
for p in finals:
    text = p.read_text()
    for pattern in (r'[A-Za-z0-9_.+%-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}',
                    r'(?:sk-(?:proj-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----)'):
        suspeitos += len(re.findall(pattern, text))
check(suspeitos == 0, 'formato de contato/segredo encontrado nos documentos finais')
print(f'Formatos comuns de endereço de contato/chave nos cinco finais: {suspeitos} (busca limitada, não garantia universal).')
print('Erros:',len(errors))
for err in errors:
    print(err)
assert not errors
```
