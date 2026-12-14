"""Visão única das teses (memória + oficina) para as telas de estudo: Laboratório, Catalisadores e Teses.

As teses vivem em dois lugares: as registradas na memória só de acréscimo (investir.sqlite, tipo
"tese") e as da oficina de teses guiadas (teses/teses.sqlite). Aqui as duas viram a mesma forma, só
para leitura. Nada aqui grava.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

from . import config
from .radar import jogo


def _ro(p: Path) -> sqlite3.Connection | None:
    if not p.is_file():
        return None
    c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def _dia(ts: str) -> str:
    return ts[:10]


def _mais_meses(d: date, meses: int) -> date:
    m = d.month - 1 + meses
    a, m = d.year + m // 12, m % 12 + 1
    return date(a, m, min(d.day, 28))


def da_memoria(mem: sqlite3.Connection | None) -> list[dict]:
    out = []
    for t in jogo.teses(mem):
        if not t.tickers:
            continue
        inicio = date.fromisoformat(_dia(t.ts))
        prazo = max(14, int((t.horizonte_meses or 12) * 30 / 6))
        proxima = date.fromisoformat(_dia(t.ultima_revisao)) + timedelta(days=prazo)
        for tk in t.tickers:
            out.append({
                "origem": "memoria", "id": t.id, "ticker": tk, "titulo": t.texto, "desde": _dia(t.ts),
                "invalidacao": t.invalidacao, "probabilidade": t.probabilidade, "viva": t.viva,
                "veredito": t.veredito, "horizonte_fim": _mais_meses(inicio, t.horizonte_meses).isoformat() if t.horizonte_meses else None,
                "revisar_em": proxima.isoformat(), "link": f"/radar?tese={t.id}", "prazos": [],
                "contestacoes": t.contestacoes, "revisoes": len(t.revisoes),
            })
    return out


def da_oficina(c: sqlite3.Connection | None) -> list[dict]:
    if c is None:
        return []
    from .teses import oficina
    out = []
    try:
        lista = oficina.listar(c)
    except sqlite3.OperationalError:
        return []
    for t in lista:
        g = t["tese"]
        prazos = []
        for p in g.premissas:
            if p.checar_ate:
                prazos.append({"tipo": "premissa", "id": p.id, "texto": p.texto, "data": p.checar_ate.isoformat(),
                               "medida": p.medida.texto() if p.medida else (p.como_verificar or "")})
        for i in g.invalidacoes:
            if i.checar_ate:
                prazos.append({"tipo": "invalidacao", "id": i.id, "texto": i.texto, "data": i.checar_ate.isoformat(),
                               "medida": i.medida.texto()})
        inicio = date.fromisoformat(_dia(t["criada_em"]))
        out.append({
            "origem": "oficina", "id": t["id"], "ticker": g.ticker, "titulo": g.titulo, "desde": _dia(t["criada_em"]),
            "invalidacao": "; ".join(i.medida.texto() for i in g.invalidacoes), "probabilidade": g.probabilidade,
            "viva": True, "veredito": None, "gestora": g.gestora, "resumo": g.resumo,
            "horizonte_fim": _mais_meses(inicio, g.horizonte_meses).isoformat() if g.horizonte_meses else None,
            "revisar_em": g.revisar_em.isoformat() if g.revisar_em else None, "link": f"/teses/{t['id']}",
            "prazos": prazos, "versao": t["versao"], "premissas": len(g.premissas),
            "citacoes_literais": sum(1 for x in g.citacoes if not x.parafrase), "citacoes": len(g.citacoes),
            "registrada": bool(t.get("registro") and t["registro"]["tipo"] == "registrado"),
        })
    return out


def _memoria_integra(p: Path) -> sqlite3.Connection | None:
    """Memória adulterada ou ilegível não alimenta as telas de estudo (mesma regra do painel)."""
    from .web import dados as wdados
    c = None
    try:
        c = _ro(p)
        if c is not None and wdados._integridade(c).integra:
            return c
    except (sqlite3.Error, OSError, ValueError, TypeError, IndexError, RecursionError):
        pass
    if c is not None:
        c.close()
    return None


def todas(home: Path | None = None) -> list[dict]:
    home = home or config.home(criar=False)  # leitura não cria diretório
    mem = _memoria_integra(home / "investir.sqlite")
    ofi = _ro(home / "teses" / "teses.sqlite")
    try:
        return da_memoria(mem) + da_oficina(ofi)
    finally:
        for c in (mem, ofi):
            if c is not None:
                c.close()


def _emissao_valida(emissor: str | None) -> bool:
    if not emissor:
        return False
    if emissor.startswith("cvm:"):
        return emissor.removeprefix("cvm:").isdigit() and len(emissor) > 4
    if emissor.startswith("sec:"):
        return len(emissor.removeprefix("sec:")) == 10 and emissor.removeprefix("sec:").isdigit()
    return False


def _prazo_verificavel(tese) -> bool:
    if tese.revisar_em is not None:
        return True
    if any(p.checar_ate is not None for p in tese.premissas):
        return True
    return any(i.checar_ate is not None for i in tese.invalidacoes)


def _empresas_conhecidas(home: Path) -> tuple[set[str], set[str]]:
    """Tickers e ids `cvm:`/`sec:` que existem em emissor ou nó de empresa.

    Falha de leitura não inventa resolução: a fonte que falhou não entra no conjunto.
    """
    import json

    tickers: set[str] = set()
    ids: set[str] = set()

    def _somar_tickers(bruto) -> None:
        try:
            lista = json.loads(bruto or "[]")
        except (TypeError, ValueError):
            return
        for tk in lista:
            if isinstance(tk, str) and tk.strip():
                tickers.add(tk.strip().upper())

    def _somar_id(valor) -> None:
        if isinstance(valor, str) and _emissao_valida(valor):
            ids.add(valor)

    cp = None
    try:
        from .pesquisa import banco as pbanco
        cp = pbanco.abrir_leitura(home / "pesquisa" / "pesquisa.sqlite")
        if cp is not None:
            for r in cp.execute("SELECT id, tickers FROM emissores"):
                _somar_id(r["id"])
                _somar_tickers(r["tickers"])
    except (sqlite3.Error, OSError, TypeError):
        pass
    finally:
        if cp is not None:
            cp.close()

    ct = None
    try:
        from .terminal import banco as tbanco
        ct = tbanco.abrir_leitura(home / "terminal" / "terminal.sqlite")
        if ct is not None:
            for r in ct.execute("SELECT id, emissor, tickers FROM nos WHERE tipo='empresa'"):
                _somar_id(r["emissor"])
                _somar_tickers(r["tickers"])
                ident = str(r["id"] or "")
                if ident.startswith("empresa:"):
                    _somar_id(ident.removeprefix("empresa:"))
    except (sqlite3.Error, OSError, TypeError):
        pass
    finally:
        if ct is not None:
            ct.close()
    return tickers, ids


def _vinculos_oficina(home: Path) -> set[str]:
    """Alvos `oficina:<id>` já gravados no calendário. Erro de leitura devolve conjunto vazio."""
    ct = None
    try:
        from .terminal import banco as tbanco
        ct = tbanco.abrir_leitura(home / "terminal" / "terminal.sqlite")
        if ct is None:
            return set()
        rows = ct.execute(
            "SELECT DISTINCT alvo FROM gc_vinculos WHERE alvo LIKE 'oficina:%'"
        ).fetchall()
    except (sqlite3.Error, OSError, TypeError):
        return set()
    finally:
        if ct is not None:
            ct.close()
    return {str(r["alvo"]) for r in rows}


def _teses_na_memoria(home: Path) -> tuple[str, dict[int, dict]]:
    """Eventos `tese` da memória ligados à Oficina, só se a cadeia de hashes estiver íntegra.

    Devolve (situação, {evento_id: payload}). Situação: `ok`, `ausente`, `erro` ou
    `adulterada`. Nada é gravado: a memória abre em modo leitura.
    """
    import hashlib
    import json

    p = home / "investir.sqlite"
    if not p.is_file():
        return "ausente", {}
    c = None
    try:
        c = _ro(p)
        if c is None:
            return "ausente", {}
        tem = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone()
        if tem is None:
            return "ausente", {}
        prev = "genesis"
        achados: dict[int, dict] = {}
        for r in c.execute("SELECT id, ts, type, author, ref, payload, prev_hash, hash FROM events ORDER BY id"):
            digest = hashlib.sha256(
                f"{prev}|{r['ts']}|{r['type']}|{r['author']}|{r['ref']}|{r['payload']}".encode()
            ).hexdigest()
            if r["prev_hash"] != prev or r["hash"] != digest:
                return "adulterada", {}
            prev = r["hash"]
            if r["type"] != "tese":
                continue
            try:
                payload = json.loads(r["payload"])
            except ValueError:
                continue
            if isinstance(payload, dict) and isinstance(payload.get("origem"), dict):
                achados[int(r["id"])] = payload
        return "ok", achados
    except (sqlite3.Error, OSError, ValueError, TypeError, RecursionError):
        return "erro", {}
    finally:
        if c is not None:
            c.close()


def adocao_catalisadores(home: Path | None = None) -> dict:
    """Sinal de tese real em acompanhamento para o menu de Catalisadores.

    Positivo só com registro efetivado (`registrado` e evento `tese` na memória, com
    cadeia de hashes íntegra, mesma tese de origem e mesmo hash) da versão vigente da Oficina, e com prazo verificável ou vínculo sustentado: ticker resolvido,
    emissor `cvm:`/`sec:` que existe no cadastro, ou alvo `oficina:<id>` no calendário.
    Código de emissor escrito na tese sem essa resolução não conta. Rascunho, pedido,
    registro de versão antiga, semente do grafo e evento macro não entram. Erro de leitura não adota.
    """
    home = home or config.home(criar=False)
    oculto = (
        "O menu de Catalisadores fica oculto até a versão vigente de uma tese da Oficina "
        "ter registro efetivado, com vínculo de emissor ou prazo verificável. "
        "Rascunho, semente do grafo, evento macro isolado e artefato de demonstração "
        "em outro ambiente não comprovam acompanhamento."
    )
    base = {"adotado": False, "leitura": "ausente", "motivo": oculto, "teses": []}
    p = home / "teses" / "teses.sqlite"
    if not p.is_file():
        return base
    c = None
    try:
        c = _ro(p)
        if c is None:
            return base | {
                "leitura": "erro",
                "motivo": "Não foi possível ler a oficina de teses. O menu de Catalisadores permanece oculto.",
            }
        from .teses import oficina
        itens = oficina.listar(c)
    except (sqlite3.Error, OSError, ValueError, TypeError, RecursionError):
        return base | {
            "leitura": "erro",
            "motivo": "A leitura do acompanhamento falhou. O menu de Catalisadores permanece oculto.",
        }
    finally:
        if c is not None:
            c.close()

    try:
        resolvidos, emissores = _empresas_conhecidas(home)
        ligados = _vinculos_oficina(home)
    except (sqlite3.Error, OSError, ValueError, TypeError, RecursionError):
        return base | {
            "leitura": "erro",
            "motivo": "A leitura do vínculo da tese falhou. O menu de Catalisadores permanece oculto.",
        }

    situacao_memoria, na_memoria = _teses_na_memoria(home)
    if situacao_memoria in {"erro", "adulterada"}:
        return base | {
            "leitura": "erro",
            "memoria": situacao_memoria,
            "motivo": (
                "A memória de teses não passou na verificação da cadeia de hashes"
                if situacao_memoria == "adulterada"
                else "A leitura da memória de teses falhou"
            ) + ". Sem prova do registro, o menu de Catalisadores permanece oculto.",
        }

    adotadas = []
    sem_prova = 0
    for item in itens:
        reg = item.get("registro") or {}
        if reg.get("tipo") != "registrado" or not reg.get("evento_id"):
            continue
        if reg.get("versao_hash") != item.get("hash"):
            continue
        # A Oficina só anota o número do evento. A prova é o próprio evento `tese`
        # na memória, com a mesma tese de origem e o mesmo hash de versão.
        evento = na_memoria.get(int(reg["evento_id"])) if str(reg["evento_id"]).isdigit() else None
        if (
            evento is None
            or str(evento["origem"].get("oficina_tese_id")) != str(item["id"])
            or evento.get("versao_hash") != item.get("hash")
        ):
            sem_prova += 1
            continue
        tese = item["tese"]
        ticker = (tese.ticker or "").upper()
        emissor = tese.emissor if _emissao_valida(tese.emissor) else None
        vinculo = (ticker in resolvidos) or (emissor in emissores) or (f"oficina:{item['id']}" in ligados)
        if not (_prazo_verificavel(tese) or vinculo):
            continue
        adotadas.append({
            "id": item["id"],
            "ticker": ticker,
            "titulo": tese.titulo,
            "versao": item["versao"],
            "hash": item["hash"],
            "prazo": _prazo_verificavel(tese),
            "vinculo": vinculo,
        })
    if not adotadas:
        motivo = (
            "A oficina não tem versão vigente com registro efetivado e vínculo ou prazo verificável. "
            "Rascunho não conta como acompanhamento."
        )
        if sem_prova:
            motivo = (
                f"{sem_prova} registro(s) da Oficina apontam para evento que não existe na memória "
                "desta instalação, ou que é de outra tese ou versão. Sem essa prova o menu de "
                "Catalisadores permanece oculto."
            )
        return base | {"leitura": "ok", "memoria": situacao_memoria, "motivo": motivo}
    n = len(adotadas)
    return {
        "adotado": True,
        "leitura": "ok",
        "motivo": f"{n} tese(s) da Oficina na versão vigente com registro efetivado.",
        "teses": adotadas,
    }


def leitura_calendario(home: Path | None = None) -> dict:
    """Diz se o calendário de catalisadores abre em leitura. Não grava e não cria arquivo."""
    home = home or config.home(criar=False)
    p = home / "terminal" / "terminal.sqlite"
    if not p.is_file():
        return {
            "ok": False,
            "situacao": "banco_ausente",
            "motivo": "O banco do terminal ainda não existe neste servidor; nenhum catalisador foi coletado.",
        }
    c = None
    try:
        from .gestoras.catalisadores import banco as gcal
        from .terminal import banco as tbanco
        c = tbanco.abrir_leitura(p)
        if c is None:
            return {
                "ok": False,
                "situacao": "ilegivel",
                "motivo": "O arquivo do terminal existe, mas está ilegível. Nenhum evento foi inventado.",
            }
        if not gcal.tabelas_existem(c):
            return {
                "ok": False,
                "situacao": "tabelas_ausentes",
                "motivo": "As tabelas de catalisadores ainda não foram preparadas neste servidor.",
            }
        gcal.proximos_eventos(c, limite=1)
    except (sqlite3.Error, OSError, ValueError, TypeError, RecursionError):
        return {
            "ok": False,
            "situacao": "ilegivel",
            "motivo": "A leitura do calendário falhou. Nenhum evento foi inventado.",
        }
    finally:
        if c is not None:
            c.close()
    return {"ok": True, "situacao": "ok", "motivo": "Leitura do calendário disponível."}


def menu_catalisadores_visivel(home: Path | None = None) -> bool:
    """Entrada do menu só com leitura do calendário e tese vigente registrada.

    Ausência ou erro de qualquer uma das duas leituras mantém a entrada oculta.
    """
    try:
        home = home or config.home(criar=False)
        if not (home / "teses" / "teses.sqlite").is_file():
            return False
        if not (home / "terminal" / "terminal.sqlite").is_file():
            return False
        if not adocao_catalisadores(home).get("adotado"):
            return False
        return bool(leitura_calendario(home).get("ok"))
    except (sqlite3.Error, OSError, ValueError, TypeError, RecursionError):
        return False
