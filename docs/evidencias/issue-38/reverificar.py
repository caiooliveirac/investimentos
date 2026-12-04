import json, subprocess, sys
d=json.load(open(sys.argv[1])); out=[]
UA='Mozilla/5.0 (X11; Linux x86_64) investir-pesquisa/1.0'
for g in d['gestoras']:
    urls=[(x.get('url'),'cartas') for x in g.get('urls_cartas') or []]+[(x.get('url'),'doc') for x in g.get('documentos_exemplo') or []]
    for u,k in urls:
        if not u: continue
        if 'dynamo.com.br' in u:
            out.append(dict(gestora=g['slug'],tipo=k,url=u,http='não reconsultado (robots da Dynamo veta agentes de IA)')); continue
        r=subprocess.run(['curl','-sS','-L','-m','40','-A',UA,'-r','0-2047','-o','/dev/null','-w','%{http_code} %{content_type}',u],capture_output=True,text=True)
        out.append(dict(gestora=g['slug'],tipo=k,url=u,http=r.stdout.strip() or r.stderr.strip()[:80]))
        print(out[-1]['gestora'],out[-1]['http'],u[:100],flush=True)
json.dump(dict(reconsultado_em='2026-12-04',metodo='curl GET com Range 0-2047, segue redirecionamento',itens=out),open(sys.argv[2],'w'),ensure_ascii=False,indent=1)
