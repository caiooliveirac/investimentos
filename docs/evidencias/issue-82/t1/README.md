# M2 (#82), t1 / issue #84 — evidência offline

Esta demonstração usa exclusivamente fixtures artificiais e `httpx.MockTransport`.
Cada cenário usa um `INVESTIR_HOME` temporário; a requisição da página é feita pelo
`TestClient` na rota padrão `GET /radar` (sem `vista=lista`). Nenhum acesso real à SEC
ou CVM, configuração privada real, dado de patrimônio ou autenticador de produção.

| Cenário | Resultado |
|---|---|
| [Movimento 13F no Radar](radar-com-13f.html) | Dois originais de trimestres distintos, entrega em 14/11 e 14/08/2026, aumento de posição no emissor fictício (CUSIP FICT00001), peso 100% na carteira artificial, link XML, sem ticker presumido. |
| [Sem contato](radar-sem-contato.html) | Fonte desabilitada por `INVESTIR_SEC_UA` ausente; zero requisições. |
| [Sem comparáveis](radar-sem-comparaveis.html) | Um original no índice recente; emenda não conta como segundo relatório; não é “sem novidades”. |
| [Sem movimento](radar-sem-movimento.html) | Dois originais e duas tabelas de posições válidas, sem movimento que atinja os critérios de sinal. Único caso de sucesso sem novidades (também quando os sinais já estão registrados). |

Os HTMLs são as respostas da aplicação (só espaços finais das linhas foram removidos; recursos visuais em
`src/investir/web/static/`). [Capturas PNG no diretório da issue #84](../../issue-84/README.md)
foram renderizadas no Chromium headless, sem GPU, usando esses HTMLs com recursos estáticos
locais e resolução DNS desabilitada. Os links SEC dentro do HTML são ilustrativos, gerados
a partir dos identificadores fictícios. Não os acesse para validar as fixtures.

Reproduzir:

```sh
uv run python docs/evidencias/issue-82/t1/demonstrar.py
uv run pytest -q tests/test_radar.py tests/test_pesquisa.py tests/test_terminal_descoberta.py
uv run pytest -q
```

- [Saída da demonstração e contagem HTTP](demonstracao.txt)
- [Testes focados](testes-focados.txt)
- [Suíte completa](testes-completos.txt)

**Produção: PENDENTE do operador** (critério 4 da #82). A demonstração não comprova
existência/validade real do contato, acesso autorizado, atualização agendada ou
atualidade das divulgações em produção. Não houve deploy.
