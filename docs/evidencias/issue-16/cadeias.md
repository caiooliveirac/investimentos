# Demonstração offline do explorador

Saída das consultas com corte em **2026-05-13** e janela a partir de **2025-02-01**.
Comandos em [explorador.md](../../terminal-research/explorador.md).

## Gargalos de IA

Gargalos de IA, publicações até 13/05/2026. 12 relações sustentadas, 0 hipóteses e 14 lacunas. 12 relações na janela consultada.

Hash da consulta `9f985ed87516e3cf7948857859f532789679f3d4bbac74e3aacc267f0459d56f`.

| Origem | Relação | Destino | Confiança | Exposição | Evidência |
| --- | --- | --- | --- | --- | --- |
| SK Hynix | fornecedor | NVIDIA | media | — | ef0ffbe5a5d042bd |
| NVIDIA | fornecedor | Direct Customer A | media | 12% da receita origem | ebe4d60b4ccdf159 |
| Capacidade de fabricação de semicondutores | gargalo | NVIDIA | baixa | — | e2e7e97875244dae |
| Wistron | fornecedor | NVIDIA | media | — | ee953a341db122d3 |
| WEG | exposto_a | Infraestrutura elétrica | media | — | e5ea6cf96176d8eb |
| Samsung Electronics | fornecedor | NVIDIA | media | — | ed090a31ab3a5461 |
| Taiwan Semiconductor Manufacturing Company | fornecedor | NVIDIA | media | — | ed090a31ab3a5461 |
| Infraestrutura elétrica | insumo | Gargalos de IA | media | — | e12d31fc42199406 |
| Hon Hai Precision Industry | fornecedor | NVIDIA | media | — | ee953a341db122d3 |
| Micron Technology | fornecedor | NVIDIA | media | — | ef0ffbe5a5d042bd |
| NVIDIA | exposto_a | Gargalos de IA | baixa | — | e6697f6f6776f9ef |
| Fabrinet | fornecedor | NVIDIA | media | — | ee953a341db122d3 |

| Evidência | Publicação | As-of | Localizador | SHA-256 |
| --- | --- | --- | --- | --- |
| [e12d31fc42199406](https://api.mziq.com/mzfilemanager/v2/d/50c1bd3e-8ac6-42d9-884f-b9d69f690602/e08ee3a9-e03a-7705-e0ee-27733c9fdaab?origin=1) | 2025-09-23 | 2025-09-23 | Comunicado ao Mercado · p. 1 | `ea58475c708b24bfb666d896b30c3010936440258b9ccde5ee2593692e87b906` |
| [e2e7e97875244dae](https://www.sec.gov/Archives/edgar/data/1045810/000104581025000023/nvda-20250126.htm) | 2025-02-26 | 2025-01-26 | 10-K 0001045810-25-000023 · Item 1A · Risks Related to Demand, Supply, and Manufacturing · recorte gravado | `b02eed5c45c348419621d39b5ce723529f8326eb65850daee5c25203183d3107` |
| [e5ea6cf96176d8eb](https://api.mziq.com/mzfilemanager/v2/d/50c1bd3e-8ac6-42d9-884f-b9d69f690602/e08ee3a9-e03a-7705-e0ee-27733c9fdaab?origin=1) | 2025-09-23 | 2025-09-23 | Comunicado ao Mercado · p. 1 | `ea58475c708b24bfb666d896b30c3010936440258b9ccde5ee2593692e87b906` |
| [e6697f6f6776f9ef](https://www.sec.gov/Archives/edgar/data/1045810/000104581025000023/nvda-20250126.htm) | 2025-02-26 | 2025-01-26 | 10-K 0001045810-25-000023 · Item 7 · Revenue · Compute & Networking · recorte gravado | `b02eed5c45c348419621d39b5ce723529f8326eb65850daee5c25203183d3107` |
| [ebe4d60b4ccdf159](https://www.sec.gov/Archives/edgar/data/1045810/000104581025000023/nvda-20250126.htm) | 2025-02-26 | 2025-01-26 | 10-K 0001045810-25-000023 · Item 7 · Concentration of Revenue · tabela de clientes diretos, coluna FY2025 · recorte gravado | `b02eed5c45c348419621d39b5ce723529f8326eb65850daee5c25203183d3107` |
| [ed090a31ab3a5461](https://www.sec.gov/Archives/edgar/data/1045810/000104581025000023/nvda-20250126.htm) | 2025-02-26 | 2025-01-26 | 10-K 0001045810-25-000023 · Item 1 · Manufacturing · recorte gravado | `b02eed5c45c348419621d39b5ce723529f8326eb65850daee5c25203183d3107` |
| [ee953a341db122d3](https://www.sec.gov/Archives/edgar/data/1045810/000104581025000023/nvda-20250126.htm) | 2025-02-26 | 2025-01-26 | 10-K 0001045810-25-000023 · Item 1 · Manufacturing · recorte gravado | `b02eed5c45c348419621d39b5ce723529f8326eb65850daee5c25203183d3107` |
| [ef0ffbe5a5d042bd](https://www.sec.gov/Archives/edgar/data/1045810/000104581025000023/nvda-20250126.htm) | 2025-02-26 | 2025-01-26 | 10-K 0001045810-25-000023 · Item 1 · Manufacturing · recorte gravado | `b02eed5c45c348419621d39b5ce723529f8326eb65850daee5c25203183d3107` |

Empresas expostas com ticker na consulta

- NVIDIA (NVDA), 1 salto(s), confiança baixa.
- WEG (WEGE3), 2 salto(s), confiança media.
- Micron Technology (MU), 2 salto(s), confiança baixa.
- Taiwan Semiconductor Manufacturing Company (TSM), 2 salto(s), confiança baixa.
- Fabrinet (FN), 2 salto(s), confiança baixa.

Inferências

- A expansão de data centers pode pressionar a capacidade de fabricação de chips, memória, encapsulamento e alimentação elétrica.

Lacunas temáticas

- Quais relações diretas podem ser documentadas para ASML, Broadcom e Vertiv neste recorte?
- Que participação da receita da WEG vem de projetos de data centers?
- Qual é a utilização e o lead time de HBM, CoWoS e EUV por nó avançado?

Falsificadores

- Reavaliar a hipótese de captura de valor da WEG se a margem EBIT consolidada em 12 meses cair abaixo de 12%; é um sinal agregado, indireto. Checar até 2026-12-31.

## Cadeia de GLP-1

Cadeia de GLP-1, publicações até 13/05/2026. 4 relações sustentadas, 0 hipóteses e 6 lacunas. 4 relações na janela consultada.

Hash da consulta `a6737e0b5f88ebfff61e979bb86218cba99c9a45d34c5bd7fec2d382eac91733`.

| Origem | Relação | Destino | Confiança | Exposição | Evidência |
| --- | --- | --- | --- | --- | --- |
| Eli Lilly | concorrente | Novo Nordisk | alta | — | e30c7efeace0698a |
| Eli Lilly | exposto_a | GLP-1 | alta | — | e30c7efeace0698a |
| Capacidade fabril de GLP-1 | gargalo | Novo Nordisk | baixa | — | ead4b756fb73e3ce |
| Novo Nordisk | exposto_a | GLP-1 | alta | — | e30c7efeace0698a |

| Evidência | Publicação | As-of | Localizador | SHA-256 |
| --- | --- | --- | --- | --- |
| [e30c7efeace0698a](https://www.sec.gov/Archives/edgar/data/353278/000162828025003920/nvo-20241231.htm) | 2025-02-05 | 2024-12-31 | 20-F 0001628280-25-003920 · Item 4.B · Competition · recorte gravado | `6231b6e13d3e24b42ae2435613ac6efdd7463cf38e9e25517aa784504233b341` |
| [ead4b756fb73e3ce](https://www.sec.gov/Archives/edgar/data/353278/000162828025003920/nvo-20241231.htm) | 2025-02-05 | 2024-12-31 | 20-F 0001628280-25-003920 · Item 4.D · Property, Plants and Equipment · recorte gravado | `6231b6e13d3e24b42ae2435613ac6efdd7463cf38e9e25517aa784504233b341` |

Empresas expostas com ticker na consulta

- Eli Lilly (LLY), 1 salto(s), confiança alta.
- Novo Nordisk (NVO), 1 salto(s), confiança alta.

Inferências

- A ampliação de capacidade industrial pode aliviar restrições de oferta, enquanto a concorrência pode pressionar o preço líquido.

Lacunas temáticas

- Qual é a exposição percentual de receita das duas empresas a GLP-1 por indicação?
- Qual é a capacidade efetiva de insumo e envase por apresentação e geografia?

Falsificadores

- Reavaliar a resiliência de receita da Lilly se a receita consolidada em 12 meses cair abaixo de US$ 40 bilhões; é uma medida agregada, indireta. Checar até 2026-12-31.

## Saúde suplementar no Brasil

Saúde suplementar no Brasil, publicações até 13/05/2026. 5 relações sustentadas, 0 hipóteses e 7 lacunas. 5 relações na janela consultada.

Hash da consulta `99cd6f11ac982585579226c7d8e44a57b7f3e2884059200f851cd38fc13bf328`.

| Origem | Relação | Destino | Confiança | Exposição | Evidência |
| --- | --- | --- | --- | --- | --- |
| Bradesco Saúde | fornecedor | Fleury | baixa | — | e3f37725c2c3e5c8 |
| Hapvida | exposto_a | Verticalização na saúde suplementar | media | — | e820b3b68371ce08 |
| Bradesco Saúde | exposto_a | Verticalização na saúde suplementar | baixa | — | e3f37725c2c3e5c8 |
| Hapvida | fornecedor | Rádio e Televisão O Norte | alta | — | e820b3b68371ce08 |
| Hapvida | fornecedor | TV Guararapes | alta | — | ea558258cf2b745d |

| Evidência | Publicação | As-of | Localizador | SHA-256 |
| --- | --- | --- | --- | --- |
| [e3f37725c2c3e5c8](https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/FRE/DADOS/fre_cia_aberta_2025.zip) | 2026-04-23 | 2025-12-31 | fre_cia_aberta_transacao_parte_relacionada_2025.csv · FRE 2025-12-31 v11 id 156341 · Parte_Relacionada=Bradesco Saúde S.A. · Objeto_Contrato · Transações com partes relacionadas · Objeto do contrato · recorte gravado | `573d1812e9f00734289fdfdc0461213c42d945727c0a51f7932b6bd0cb4cb375` |
| [e820b3b68371ce08](https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/FRE/DADOS/fre_cia_aberta_2025.zip) | 2026-05-12 | 2025-12-31 | fre_cia_aberta_transacao_parte_relacionada_2025.csv · FRE 2025-12-31 v16 id 157229 · Parte_Relacionada=Rádio e Televisão O Norte S.A. · Objeto_Contrato · Transações com partes relacionadas · Objeto do contrato · recorte gravado | `573d1812e9f00734289fdfdc0461213c42d945727c0a51f7932b6bd0cb4cb375` |
| [ea558258cf2b745d](https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/FRE/DADOS/fre_cia_aberta_2025.zip) | 2026-05-12 | 2025-12-31 | fre_cia_aberta_transacao_parte_relacionada_2025.csv · FRE 2025-12-31 v16 id 157229 · Parte_Relacionada=TV Guararapes S.A. · Objeto_Contrato · Transações com partes relacionadas · Objeto do contrato · recorte gravado | `573d1812e9f00734289fdfdc0461213c42d945727c0a51f7932b6bd0cb4cb375` |

Empresas expostas com ticker na consulta

- Hapvida (HAPV3), 1 salto(s), confiança media.
- Fleury (FLRY3), 2 salto(s), confiança baixa.

Inferências

- Operadoras e prestadores podem combinar redes próprias, terceirização e contratos empresariais. A amostra de partes relacionadas esclarece vínculos, mas não mede o grau de verticalização.

Lacunas temáticas

- Qual é a participação da rede própria nos atendimentos comparáveis?
- Quais vínculos da Rede D’Or seriam comparáveis a esses contratos?

Falsificadores

- Reavaliar a hipótese de eficiência operacional se a margem EBIT consolidada em 12 meses cair abaixo de 5%; é uma medida agregada, indireta. Checar até 2026-12-31.
