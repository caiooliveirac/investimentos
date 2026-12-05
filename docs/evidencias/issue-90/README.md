# Issue #90 — carga do terminal (t3 da M2)

Capturas do **Research Desk** com dados exclusivamente artificiais. HTMLs
obtidos da rota real `/desk` por TestClient e renderizados com CSS local em
Chromium headless (sem GPU, sem rede de fontes). Nenhum dado de produção.

## Duas cargas seguidas e a checagem agendada

![Research Desk, cobertura preservada após a segunda carga](desk.png)

A primeira rodada preencheu SIC para os cinco emissores artificiais dos EUA.
Na segunda houve nova resposta do índice SEC, cobertura idêntica e **zero**
consultas submissions. A semente artificial não foi duplicada. Uma condição
foi checada usando o ExecStart da unit de falsificadores e dados locais.

## Ausência de contato SEC

![Research Desk mostra o bloqueio sem apagar o universo válido](desk-bloqueado.png)

A terceira rodada bloqueia EUA e SIC (zero HTTP simulado), sem desmanchar a
base válida. A carga BR e sementes continuam. A condição de configuração é
mostrada sem o valor do contato privado.

## Evidências e reprodução

- [Dossiê t3](../issue-82/t3/README.md), com JSON de cada rodada, contagem,
  checagem, métricas, HTML e saídas dos testes completos/focados.
- [Demonstração offline](../issue-82/t3/demonstrar.py) e
  [script de captura](capturar.py).

As duas imagens têm menos de 500 KB cada. **PENDENTE em produção:** confirmar
a configuração privada, as fontes oficiais, dois disparos programados, as
contagens e amostras publicadas e a checagem real conforme o critério 4
da missão #82. Os agentes não fazem implantação manual.
