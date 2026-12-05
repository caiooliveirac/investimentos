"""Importação local de sementes com manifesto de bytes conferidos."""
import gzip
import hashlib
import json
from datetime import datetime
from pathlib import Path

from ..pesquisa import artefatos
from . import cadeias
from .modelo import Semente


def _gravar_fixture(c, manifesto: Path):
    """Carrega bytes versionados e confere seu manifesto antes de persistir."""
    hashes = {}
    for gravacao in json.loads(manifesto.read_text()):
        caminho = manifesto.parent / gravacao["arquivo"]
        bruto = caminho.read_bytes()
        if caminho.suffix == ".gz":
            bruto = gzip.decompress(bruto)
        if hashlib.sha256(bruto).hexdigest() != gravacao["sha256"]:
            raise ValueError(f"gravação adulterada: {caminho.name}")
        fonte = gravacao["fonte"]
        termos = artefatos.TERMOS.get(fonte, "")
        if gravacao.get("nota"):
            termos = f"{termos} {gravacao['nota']}".strip()
        hashes[gravacao["url"]] = artefatos.registrar(
            c, gravacao["url"], fonte, bruto, gravacao.get("tipo", ""),
            coletado_em=datetime.fromisoformat(gravacao["coletado_em"]), termos=termos,
        )
    return hashes


def importar_arquivo(c, cp, arquivo: Path, *, offline=True):
    semente = Semente.model_validate_json(arquivo.read_text())
    gravacoes = _gravar_fixture(cp, arquivo.parent / semente.gravacoes) if offline and semente.gravacoes else None
    return cadeias.importar_semente(c, semente, autor=f"semente:{arquivo.name}",
                                    c_pesq=cp, offline=offline, gravacoes=gravacoes)
