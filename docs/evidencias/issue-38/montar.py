"""Junta os JSONs por gestora (pesquisa web) com o cadastro CVM (registro_fundo_classe) num só arquivo."""
import json, glob, os, sys
FON='/work/scratch/fontes/'; CVM=json.load(open('/work/scratch/cvm/selecionados.json'))
ORDEM=['guepardo','squadra','bogari','hix','brasil-capital','ip-capital','dynamo','encore','real-investor','trigono','constellation','spx','arx','navi','perfin','atmos','oceana','sharp','absoluto','opportunity','az-quest','tarpon','tempo','kinea','velt','moat','alaska','verde','genoa','truxt','charles-river','organon']
gest=[]
R='restrição de reprodução: o robots permite, mas o aviso legal veda copiar/reproduzir sem autorização. Uso recomendado: ler para indexar, guardar só metadados, hash, link e trecho curto citado; não republicar nem redistribuir o PDF. Para guardar cópia integral, pedir autorização.'
OVR={
 'dynamo':('bloqueado','robots.txt da Dynamo veta explicitamente agentes de IA (ClaudeBot, Claude-User, anthropic-ai, GPTBot, CCBot...). Os agentes de tese do projeto usam LLM, então tratamos como vetado para leitura automatizada por IA até haver decisão do dono ou autorização da gestora. O curinga User-agent: * libera o resto, então dá para guardar link e metadados com um coletor comum, mas o texto não deve ir para o LLM. O padrao.json atual já raspa essa página: é um risco a decidir na t3.'),
 'sharp':('parcial',R),
 'alaska':('parcial',R),
}
POL={'perfin':R,'tarpon':R,'opportunity':'vetado: as Notas Legais proíbem qualquer tipo de utilização, cópia ou reprodução, comercial ou não.','spx':'exige cadastro de e-mail para receber a carta: não coletar.','velt':'cartas só por e-mail mediante cadastro: não coletar; os relatórios de performance públicos são livres.','verde':'livre, com ressalva: o PDF do fundo de ações diz ser dedicado exclusivamente aos distribuidores, embora esteja publicamente linkado. Guardar trecho curto e link.','kinea':'livre nos uploads; o robots veta /pdf/, /documentos-restritos/ e *sumario*.pdf, e esses caminhos não podem ser coletados.'}
for s in ORDEM:
    p=FON+s+'.json'
    if not os.path.exists(p): print('FALTA',s,file=sys.stderr); continue
    g=json.load(open(p))
    g['cvm_cadastro']={'fonte':'https://dados.cvm.gov.br/dados/FI/CAD/DADOS/registro_fundo_classe.zip','baixado_em':'2026-12-04','observacao':'CNPJ confirmado no cadastro CVM (Gestor do fundo = gestora). PL e data do PL são os do cadastro, podem estar defasados.','classes':CVM.get(s,[])}
    if s in OVR:
        novo,motivo=OVR[s]
        g['status_pesquisa']=g['status']; g['status']=novo
        g['politica_coleta']=motivo
        g['justificativa']=g['justificativa']+' | Revisão de política (t2): '+motivo
    else:
        g['politica_coleta']=POL.get(s,'livre: robots não restringe o caminho e não há cláusula de termos contra coleta/reprodução encontrada')
    gest.append(g)
extra=json.load(open(FON+'_agregadores.json')) if os.path.exists(FON+'_agregadores.json') else None
out={'_leia':'Rascunho máquina-legível da issue #40 (t2 da #38). Não é config do radar. Toda URL foi consultada em 2026-12-04 (ver http). CNPJ da classe/gestora confirmado no cadastro CVM em cvm_cadastro; cnpj nos fundos_acoes vindos do site é marcado com verificado_em.','consultado_em':'2026-12-04','gestoras':gest,'agregadores':extra}
json.dump(out, open(sys.argv[1],'w'), ensure_ascii=False, indent=1)
from collections import Counter
print(Counter(g['status'] for g in gest), len(gest), 'com >=3 docs:', sum(len(g.get('documentos_exemplo') or [])>=3 for g in gest))

# ---- trechos markdown ----
md=open('/work/scratch/tabelas.md','w')
md.write('| # | Gestora | Mandato principal | URL de cartas/relatórios | Tipo | Data real | Profundidade | Login | Status |\n|---|---|---|---|---|---|---|---|---|\n')
for i,g in enumerate(gest,1):
    u=(g.get('urls_cartas') or [{}])[0].get('url','—')
    cut=lambda s,n=90: (str(s or '—').replace('|','/').replace('\n',' '))[:n]
    md.write(f"| {i} | {g['nome']} | {cut(g.get('mandato_principal'),30)} | {u} | {cut(g.get('tipo_pagina'),25)} | {cut(g.get('data_real'),70)} | {cut(g.get('profundidade_historica'),60)} | {'sim' if g.get('exige_login') else 'não'} | **{g['status']}** |\n")
md.write('\n\n## CNPJs\n\n| Gestora | CNPJ gestora (CVM) | Classe principal (CVM) | CNPJ classe | ANBIMA | Mandato (site) |\n|---|---|---|---|---|---|\n')
for g in gest:
    cl=g['cvm_cadastro']['classes']
    if not cl: md.write(f"| {g['nome']} | não verificado | — | — | — | {g.get('mandato_principal')} |\n"); continue
    gc=sorted({c['gestor_cnpj'] for c in cl})
    for j,c in enumerate(cl):
        md.write(f"| {g['nome'] if j==0 else ''} | {', '.join(gc) if j==0 else ''} | {c['nome_cvm'][:70]} | {c['cnpj_classe']} | {c['classificacao_anbima']} | {g.get('mandato_principal') if j==0 else ''} |\n")
md.write('\n\n## Documentos\n\n')
for g in gest:
    docs=g.get('documentos_exemplo') or []
    md.write(f"**{g['nome']}** ({g['status']}, {len(docs)} docs)\n\n")
    for d in docs: md.write(f"- {d.get('data')} — {d.get('titulo')} — <{d.get('url')}> (HTTP {d.get('http')}, data via {d.get('data_fonte')})\n")
    md.write('\n')
md.write('\n## Mudanças de equipe\n\n| Gestora | Data | Evento | Fonte | Tipo |\n|---|---|---|---|---|\n')
for g in gest:
    for m in g.get('mudancas_equipe') or []:
        md.write(f"| {g['nome']} | {m.get('data')} | {str(m.get('evento')).replace('|','/')} | <{m.get('fonte')}> | {m.get('tipo_fonte')} |\n")
md.write('\n## Robots/termos\n\n')
for g in gest:
    r=g.get('robots') or {}; t=g.get('termos') or {}
    md.write(f"- **{g['nome']}** — robots <{r.get('url')}> HTTP {r.get('http')}: `{str(r.get('trecho'))[:220].replace(chr(10),' ⏎ ')}` · permite cartas: {r.get('permite_caminho_cartas')} · termos: {t.get('url')} — “{str(t.get('trecho'))[:220]}”\n")
md.write('\n## Justificativas\n\n')
for g in gest: md.write(f"- **{g['nome']}** — `{g['status']}`: {g.get('justificativa')}\n")
md.write('\n## Lacunas\n\n')
for g in gest:
    for l in g.get('lacunas') or []: md.write(f"- {g['nome']}: {l}\n")
