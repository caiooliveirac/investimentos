"""Resume a seleção de CDA a partir do INVESTIR_HOME usado no smoke."""
import hashlib
import sqlite3

from investir.radar import cda, coletor, historico

cache = sorted(coletor.cache_dir().glob("cda_fi_*.zip"))
if len(cache) < 2:
    raise SystemExit("O cache deve conter os ZIPs do smoke de CDA.")
sizes = {path.stem[-6:]: cda.tamanho_blc4(path) for path in cache}
print("competência bytes_BLC4 sha256")
for path in cache:
    with path.open("rb") as f:
        print(path.stem[-6:], sizes[path.stem[-6:]], hashlib.file_digest(f, "sha256").hexdigest())
accepted = cda.meses_completos(sizes)
print("aceitos no CDA de movimentos", accepted)
cfg = coletor.carregar_config()
paths = [p for p in cache if p.stem[-6:] in {accepted[-1], cache[-2].stem[-6:]}]
for path in paths:
    funds = historico.fundos_por_gestora(path, cfg["gestoras"])
    print(path.name, "gestoras elegíveis ao histórico", sorted(funds))
    if path == cache[-2] and "SPX" in funds:
        print("primeiro fundo de SPX", funds["SPX"][0])


db = coletor.cache_dir().parent / "radar.sqlite"
with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
    print("gestoras com retratos", conn.execute("SELECT count(DISTINCT fonte) FROM carteiras").fetchone()[0])
    for row in conn.execute("""
        SELECT gestora,fundo,horizonte,inicio,fim,round(retorno,6),round(cdi,6),ibov
        FROM historico ORDER BY gestora,horizonte
    """):
        print("histórico", *row, sep=" | ")
