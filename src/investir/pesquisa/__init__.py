"""Pesquisa de empresas baseada em evidência.

Camadas (cada uma só lê a de baixo):
  artefatos  -> arquivo bruto baixado de fonte primária, guardado pelo sha256
  fatos      -> número com emissor, conceito, período, data de publicação e localizador no artefato
  valuation  -> funções puras (DCF, DCF reverso, sensibilidade) sobre premissas com proveniência
  dossie     -> pacote congelado (hash) com fatos, cálculos, taxa-base e lacunas
  debate     -> modelos independentes leem o mesmo pacote; árbitro mecânico confere referências

Nada aqui lê o estado financeiro pessoal nem fala com corretora: pesquisa não autoriza alocação.
"""
