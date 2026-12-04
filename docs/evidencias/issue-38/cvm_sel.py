import csv, json
SEL={
'guepardo':['14213077000154','12987189000137','06035405000141'],
'squadra':['09412648000140','09288254000121','09285146000103'],
'bogari':['15165493000197','08323402000139'],
'hix':['28767201000138','07317588000150'],
'brasil-capital':['11176045000138','14284684000105','09577036000107'],
'ip-capital':['11435298000189','11456177000113','29544764000120'],
'dynamo':['73232530000139','37916879000126'],
'encore':['52188032000166','37487612000160','37467645000149'],
'real-investor':['36352539000157','10500884000105','42870882000196'],
'trigono':['29088425000186','29177013000112','42190558000127','29088410000118'],
'constellation':['11225860000140','38386961000159'],
'spx':['15831948000166','15350712000108','45494480000122','12798221000136'],
'arx':['26703040000193','03168062000103','19736757000176'],
'navi':['32812291000109','34546288000116','32812338000134'],
'perfin':['11952800000129','09401978000130','39344972000139'],
'atmos':['11188572000162'],
'oceana':['15174615000101','34617361000101','15612413000102','27227810000131'],
'sharp':['32064571000186','13549298000135','52269849000169'],
'absoluto':['34172637000187','32738755000184'],
'opportunity':['28260437000183','00083181000167'],
'az-quest':['11403884000141','13909560000105','23686472000145'],
'tarpon':['39344744000169','22232927000190'],
'tempo':['11046362000130','00906044000185'],
'kinea':['35372771000194','35495418000100','32320002000154'],
'velt':['08927452000125','08940189000104'],
'moat':['26491395000166','24119428000116','20658576000158'],
'alaska':['12055107000116','12987743000186','26673556000132'],
'verde':['08680812000137','07455507000189'],
'genoa':['35828652000101'],
'truxt':['31666635000156','26855094000174'],
'charles-river':['14438229000117'],
'organon':['38251507000190','17400251000166'],
}
D='/work/scratch/cvm/'
f={r['ID_Registro_Fundo']:r for r in csv.DictReader(open(D+'registro_fundo.csv',encoding='latin1'),delimiter=';')}
cl={c['CNPJ_Classe']:c for c in csv.DictReader(open(D+'registro_classe.csv',encoding='latin1'),delimiter=';')}
out={}
fmt=lambda s: f"{s[:2]}.{s[2:5]}.{s[5:8]}/{s[8:12]}-{s[12:]}" if s and len(s)==14 else s
for slug,lst in SEL.items():
    out[slug]=[]
    for cn in lst:
        c=cl[cn]; r=f[c['ID_Registro_Fundo']]
        out[slug].append(dict(cnpj_classe=fmt(cn), cnpj_fundo=fmt(r['CNPJ_Fundo']), nome_cvm=c['Denominacao_Social'], situacao=c['Situacao'], inicio=c['Data_Inicio'] or r['Data_Constituicao'], classificacao_anbima=c['Classificacao_Anbima'], indicador_desempenho=c['Indicador_Desempenho'], classe_de_cotas=c['Classe_Cotas']=='S', gestor_cnpj=fmt(r['CPF_CNPJ_Gestor']), gestor=r['Gestor'], pl=c['Patrimonio_Liquido'], data_pl=c['Data_Patrimonio_Liquido']))
json.dump(out, open('/work/scratch/cvm/selecionados.json','w'), ensure_ascii=False, indent=1)
for s,v in out.items():
    print(s, sorted({x['gestor_cnpj']+' '+x['gestor'] for x in v}))
