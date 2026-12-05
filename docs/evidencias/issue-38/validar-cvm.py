"""Audita amostras já baixadas da CVM. Execute com o diretório dos ZIPs."""
import csv
import hashlib
import io
import re
import sys
import zipfile
from collections import Counter
from pathlib import Path

from investir.radar import historico
from investir.radar.coletor import carregar_config

root = Path(sys.argv[1])
examples = {
    "202410": ("55.372.147/0001-02", {"2024-10-31"}),
    "202411": ("53.154.459/0001-06", {"2024-11-05", "2024-11-29"}),
    "202610": ("06.964.937/0001-63", {"2026-10-09", "2026-10-30"}),
}


def rows(binary):
    return csv.DictReader(io.TextIOWrapper(binary, encoding="latin-1", newline=""), delimiter=";")


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


for ym in ("2016", "202309", "202310", "202408", "202409", "202410", "202411", "202610"):
    path = root / f"inf_diario_fi_{ym}.zip"
    with zipfile.ZipFile(path) as archive:
        members = archive.namelist()
        member = members[0]
        with archive.open(member) as f:
            data = rows(f)
            print(path.name, sha(path), len(members), member, members[-1])
            print(";".join(data.fieldnames))
            if ym not in examples:
                continue
            cnpj, dates = examples[ym]
            for r in data:
                if r["CNPJ_FUNDO_CLASSE"] == cnpj and r["DT_COMPTC"] in dates:
                    print(*(r[k] for k in ("CNPJ_FUNDO_CLASSE", "TP_FUNDO_CLASSE", "ID_SUBCLASSE",
                                            "DT_COMPTC", "VL_QUOTA")), sep=";")
            digits = re.sub(r"\D", "", cnpj)
            print("cotas_do_mes", historico.cotas_do_mes(path, {digits}, ym))

for ym in ("202309", "202411"):
    path = root / f"cda_fi_{ym}.zip"
    with zipfile.ZipFile(path) as archive, archive.open(f"cda_fi_BLC_4_{ym}.csv") as f:
        print(path.name, sha(path))
        print(";".join(rows(f).fieldnames))
        if ym == "202411":
            with archive.open("cda_fi_BLC_2_202411.csv") as holdings:
                data = rows(holdings)
                print(";".join(data.fieldnames))
                feeder = next(r for r in data if r["CNPJ_FUNDO_CLASSE"] == "00.398.561/0001-90"
                              and r["CNPJ_FUNDO_CLASSE_COTA"] == "14.172.679/0001-00")
                print(*(feeder[k] for k in ("CNPJ_FUNDO_CLASSE", "DENOM_SOCIAL", "DT_COMPTC",
                                           "CNPJ_FUNDO_CLASSE_COTA", "NM_FUNDO_CLASSE_SUBCLASSE_COTA",
                                           "VL_MERC_POS_FINAL")), sep=";")
fundos = historico.fundos_por_gestora(root / "cda_fi_202411.zip", carregar_config()["gestoras"])
print("gestoras com candidato CDA 202411:", len(fundos))
for name in ("SPX", "Encore", "Squadra", "Guepardo"):
    print(name, fundos[name][0])

path = root / "registro_fundo_classe.zip"
with zipfile.ZipFile(path) as archive:
    print(path.name, sha(path))
    classes = set()
    targets = {re.sub(r"\D", "", cnpj) for cnpj, _ in examples.values()}
    for member in ("registro_fundo.csv", "registro_classe.csv", "registro_subclasse.csv"):
        with archive.open(member) as f:
            data = rows(f)
            print(member, ";".join(k for k in data.fieldnames if not k.startswith("CPF")))
            for r in data:
                if r.get("CNPJ_Classe") in targets:
                    classes.add(r["ID_Registro_Classe"])
                    print(*(r[k] for k in ("CNPJ_Classe", "ID_Registro_Fundo", "ID_Registro_Classe",
                                           "Denominacao_Social", "Situacao")), sep=";")
                if r.get("ID_Registro_Classe") in classes and "ID_Subclasse" in r:
                    print(*(r[k] for k in ("ID_Registro_Classe", "ID_Subclasse",
                                           "Denominacao_Social", "Situacao")), sep=";")

path = root / "cad_fi.csv"
with path.open("rb") as f:
    print(path.name, sha(path))
    data = list(rows(f))
    print("situação no cadastro legado", dict(Counter(r["SIT"] for r in data)))
    print("FUNDO_COTAS", dict(Counter(r["FUNDO_COTAS"] for r in data)))
    canceled = next(r for r in data if r["SIT"] == "CANCELADA" and r["DT_CANCEL"])
    print(*(canceled[k] for k in ("CNPJ_FUNDO", "DENOM_SOCIAL", "SIT", "DT_CANCEL", "FUNDO_COTAS")), sep=";")
