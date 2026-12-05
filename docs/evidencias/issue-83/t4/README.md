# M3 / t4 — regras vivas, termos e checagem de PR (#87)

Data: 2026-12-05 UTC. Base recebida `c9af600` na branch de trabalho
`agente/87-versionar-regras-do-repositorio-decisoes`, com t1 e t3 integradas.
A main disponível era `a0f47ea` (divergente). Não houve acesso a produção,
conta de fornecedor, dado pessoal, segredo real, alteração de refs remotas
ou publicação.

## Provas locais

| Verificação | Resultado |
|---|---|
| `uv run pytest -q tests/test_governanca.py tests/test_mercado.py` | 38 passaram, 4,96 s; [saída](testes-focados.txt) |
| `uv run pytest -q` | 447 passaram, 1 aviso conhecido de depreciação do Starlette/TestClient, 327,19 s; [saída](suite-completa.txt) |
| Diff e guardas de segredos | Limpos; [saída](diff-e-segredos.txt) |
| Arquivo artificial com segredo e espaços | Reprovação (exit 1), tipo/linha e valor mascarado, sem valor bruto em stdout/stderr; [controle negativo](controle-negativo.txt) |
| YAML de `pr.yml` | Parser + assertivas: PR para main, contents: read, checkout sem credenciais persistidas, runner solicitado; [saída](workflow.txt) |
| Ramos | `git branch -r` idêntico antes/depois; [refs e contagens](refs.txt) |
| Main divergente | 242 arquivos presentes e divergentes examinados, sem ocorrências; [prova adicional](pre-checagem-main.txt) |
| Termos | [consultas oficiais](fontes.txt), [avaliação e limites](../../../governanca/termos-de-fontes.md) |

Testes como UID 1000, dados artificiais e rede simulada nas fixtures.
A suíte completa foi iniciada uma vez na base com a implementação
e as sete provas de governança. A conferência dos arquivos divergentes da
main encontrou quatro falsos positivos (duas sentinelas, User-Agent e
substituição de comando); o ajuste restrito do detector e as assertivas
adicionais foram validados na rodada focada final, durante a execução da
suíte completa. Nenhuma mudança adicional na lógica de mercado.

- O detector leu arquivos staged e da árvore de trabalho e detectou
  formatos conhecidos de token, chave privada, atribuições, cabeçalho HTTP,
  caminho privado e banco SQLite inclusive renomeado. Testou também
  segredo no índice já removido da árvore local e espaços no diff de commits.
  O controle negativo foi em Git temporário fora do checkout, sem registrar
  a credencial artificial no histórico. As fixtures existentes são exemplos
  e não provocam exceção por pasta; referências não literais e marcadores
  exatos conhecidos evitam falso alarme. Não substitui revisão independente,
  varredura de histórico/artefatos binários arbitrários ou inspeção de dados pessoais.
- Em `tests/test_mercado.py`, o cenário de coleta e pontuação primeiro prova
  rodadas válidas, parciais e falhas com fixtures. Depois remove a flag
  do Fundamentus, proíbe qualquer chamada inclusive com `--setores`,
  mantém os fundamentos antigos intactos, permite apenas a nota nova de ETF
  com técnico válido e comprova coleta parcial, erro da fonte essencial,
  ausência de renovação do último sucesso e notas antigas não frescas.
  O contrato de saúde consultado pelo painel retorna parcial. Chamadas
  diretas a Fundamentus e Yahoo da pesquisa são recusadas por padrão;
  ativação é exercitada exclusivamente contra respostas simuladas.
- O workflow economiza a cota Free: roda somente em PR para a main, não em
  PR de parte. Não havia prova de check equivalente permanente do
  orquestrador; o roteiro local está em [AGENTS.md](../../../../AGENTS.md).
  Não foi possível executar o check hospedado neste ambiente.

## Limites e pendências explícitas

- **Yahoo legado do Radar**: chamada mensal com novas tentativas em
  `radar/coletor.py`, fora da fronteira de código desta issue. A flag da
  pesquisa não a cobre. Antes de promover, requer guarda própria ou
  autorização expressa; configuração existente que desliga gestoras
  desliga também CDA, não foi aplicada. Sem alteração de web, teses,
  memória, deploy ou dependências.
- Fundamentus sem autorização comprovada e Yahoo pesquisa desligados por
  padrão; o operador deve conferir as flags e a degradação **após a primeira
  nova rodada**, sem renovações falsas. brapi não tem coletor e não foi ativado.
  Rever critérios e cotas a cada futura liberação.
- `origin/mission/38` informada no enunciado não existe nas refs recebidas;
  #58 está na main. `origin/mission/82` e `origin/mission/83` estão ativas.
  [Matriz](../../../governanca/ramos.md) inclui todas as refs disponíveis
  e a lacuna, sem presumir destino definitivo nem resolver divergências.
- Controles operacionais na VPS, revisão independente t5, check hospedado do
  PR final, licença e destino dos ramos: aguardam os responsáveis.
  [DECISIONS.md](../../../../DECISIONS.md) registra estados e não reconstrói
  o artefato externo inacessível. A t2 ainda não estava na base recebida.

## Estado desta integração da M3

O workflow validado acima era uma proposta da etapa t4, mas não foi incluído
nesta integração porque a publicação de `.github/workflows` exige autorização
do GitHub. Portanto, o check hospedado continua pendente; conferir a cobertura
do orquestrador ou obter autorização do mantenedor antes de declarar esse
critério concluído. Nenhuma permissão foi contornada.
