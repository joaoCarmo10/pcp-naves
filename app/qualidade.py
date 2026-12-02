"""Rejeições da qualidade, lidas do banco do Plannix pelo notebook (qualidade.sql).

Origens: FB (apontamento da fábrica recusado, com liberação posterior ou não), QD2 (ficha de verificação reprovada na
etapa), ITEM (item da ficha reprovado, com descrição e observação), RECUSA (peça recusada que ganhou código novo).
As linhas VALOR trazem os valores de status que existem no banco, para conferir o que significa reprovação.
"""
from __future__ import annotations

import io
import unicodedata
import re
from collections import defaultdict
from datetime import datetime

import pandas as pd
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .models import Peca, Rejeicao

REPROVA = {"R", "N", "NC", "REP", "REPROVADO", "REPROVADA", "RECUSADO", "RECUSADA", "NAO CONFORME", "NÃO CONFORME"}
ETAPAS = {"CORTEDOBRA": "Corte e dobra", "ARMACAO": "Armação", "FORMA": "Fôrma", "FORMAARMACAO": "Fôrma e armação",
          "CONCRETAGEM": "Concretagem", "ACABAMENTO": "Acabamento", "MONTAGEM": "Montagem", "PECA": "Peça recusada (código novo)"}


def _dt(v) -> datetime | None:
    v = str(v or "").strip()
    for fmt, n in (("%Y-%m-%d %H:%M", 16), ("%Y-%m-%d", 10), ("%d/%m/%Y %H:%M:%S", 19), ("%d/%m/%Y", 10)):
        try:
            return datetime.strptime(v[:n], fmt)
        except ValueError:
            continue
    return None


def etapa(e: str) -> str:
    return ETAPAS.get((e or "").upper(), e or "")


def importar(db: Session, conteudo: bytes) -> dict:
    df = pd.read_csv(io.StringIO(conteudo.decode("latin-1")), sep="\t", dtype=str, keep_default_na=False, quoting=3)
    if "Origem" not in df.columns or "Código" not in df.columns:
        raise ValueError("Arquivo de qualidade sem as colunas Código e Origem.")
    pecas = {p.codigo: p for p in db.scalars(select(Peca))}
    por_nome = {(p.obra.sigla if p.obra else "", p.peca): p.obra_id for p in pecas.values()}
    db.execute(delete(Rejeicao))
    valores: dict[str, list] = defaultdict(list)
    n, cods = 0, set()
    for r in df.to_dict("records"):
        org = str(r.get("Origem", "")).strip().upper()
        if org == "VALOR":
            valores[str(r.get("Etapa", ""))].append([str(r.get("Status", "")) or "(vazio)", int(float(r.get("Item") or 0))])
            continue
        cod = str(r.get("Código", "")).strip()
        if not re.fullmatch(r"\d+", cod):
            continue
        sig, nome = str(r.get("Obra", "")).strip(), str(r.get("Peça", "")).strip()
        p = pecas.get(cod)
        lib = str(r.get("Liberada", "")).strip() == "1"
        if org == "ITEM":   # STATUSA/STATUSB: 1ª verificação / reverificação; aprovado na reverificação = liberado
            sb = str(r.get("Status", "")).split("/")[-1].strip().upper()
            lib = bool(sb) and sb not in REPROVA
        db.add(Rejeicao(codigo=cod, obra_id=p.obra_id if p else por_nome.get((sig, nome)), sigla=sig[:20], peca=(p.peca if p else nome)[:60],
                        origem=org[:10], etapa=str(r.get("Etapa", ""))[:60], data=_dt(r.get("Data")),
                        liberada=lib, data_liberada=_dt(r.get("Data liberada")),
                        status=str(r.get("Status", ""))[:60], item=str(r.get("Item", ""))[:300], obs=str(r.get("Observação", ""))[:300]))
        n += 1
        cods.add(cod)
    db.commit()
    for k in valores:
        valores[k].sort(key=lambda x: -x[1])
    return {"eventos": n, "pecas": len(cods), "valores": dict(valores)}


def por_peca(db: Session, obra_id: int | None = None) -> dict[str, dict]:
    """{código: {peca, aberta, eventos: [...]}}. aberta = alguma recusa sem liberação depois (FB) ou ficha/item reprovado."""
    q = select(Rejeicao)
    if obra_id is not None:
        q = q.where(Rejeicao.obra_id == obra_id)
    out: dict[str, dict] = {}
    for x in db.scalars(q.order_by(Rejeicao.data)):
        d = out.setdefault(x.codigo, {"codigo": x.codigo, "peca": x.peca, "aberta": False, "eventos": [], "ultima": None})
        d["eventos"].append(x)
        if not x.liberada:
            d["aberta"] = True
        if x.data and (d["ultima"] is None or x.data > d["ultima"]):
            d["ultima"] = x.data
    return out


def texto(d: dict) -> str:
    """Resumo curto para dica na planta."""
    etapas = sorted({etapa(e.etapa) for e in d["eventos"] if e.origem != "ITEM"} | {e.item for e in d["eventos"] if e.origem == "ITEM" and e.item})
    return ("rejeitada pela qualidade" if d["aberta"] else "rejeitada e liberada depois") + (f" ({', '.join(etapas[:3])})" if etapas else "")


# ---------------------------------------------------------------- linhas da tela (uma por peça, com as etapas em steps)
PASSOS = ["Corte e dobra", "Armação", "Fôrma", "Concretagem", "Acabamento", "Montagem"]


def passo(e: Rejeicao) -> int | None:
    """Índice do step da etapa do evento (fôrma e fôrma+armação no mesmo step). None: etapa não identificada."""
    t = unicodedata.normalize("NFKD", (e.etapa or "").upper()).encode("ascii", "ignore").decode()
    if e.origem == "RECUSA":
        return None
    for chave, i in (("CORTE", 0), ("DOBRA", 0), ("FORMAARMACAO", 2), ("FORMA", 2), ("ARMA", 1), ("CONCRET", 3), ("ACABAM", 4), ("MONTAG", 5)):
        if chave in t.replace(" ", "").replace("+", "").replace("/", ""):
            return i
    return None


def linhas(db: Session, obra_id: int, plantas_do_codigo: dict[str, list] | None = None) -> list[dict]:
    """Uma linha por peça com rejeição: estado de cada step (rj = rejeitada em aberto, lb = rejeitada e liberada depois,
    ok = feita sem rejeição, nf = ainda não feita), situação e eventos."""
    pecas = {p.codigo: p for p in db.scalars(select(Peca).where(Peca.obra_id == obra_id))}
    out = []
    for cod, d in por_peca(db, obra_id).items():
        ev = d["eventos"]
        st = ["nf"] * 6
        for e in ev:
            i = passo(e)
            if i is None:
                continue
            st[i] = "rj" if (not e.liberada or st[i] == "rj") else "lb"
        p = pecas.get(cod)
        feito = -1
        if p is not None:
            if p.fabricada:
                feito = 3
            if p.data_expedida or p.data_descarga:
                feito = 4
            if p.montada or p.data_montada:
                feito = 5
        feito = max([feito] + [i for i, s in enumerate(st) if s != "nf"])
        st = [s if s != "nf" else ("ok" if i <= feito else "nf") for i, s in enumerate(st)]
        rec = [e for e in ev if e.origem == "RECUSA"]
        sit = "substituida" if rec else ("aberta" if "rj" in st or any(not e.liberada and passo(e) is None for e in ev) else "liberada")
        eventos = []
        for e in ev:
            i = passo(e)
            eventos.append({"passo": i, "etapa": PASSOS[i] if i is not None else etapa(e.etapa), "data": e.data.strftime("%d/%m/%Y") if e.data else "",
                            "liberada": e.liberada, "data_lib": e.data_liberada.strftime("%d/%m") if e.data_liberada else "",
                            "texto": (f"código novo {e.item}" + (f" · {e.obs}" if e.obs else "")) if e.origem == "RECUSA"
                            else " · ".join(x for x in (e.item, e.obs) if x),
                            "fonte": {"FB": "apontamento", "QD2": "ficha de verificação", "ITEM": "item da ficha", "RECUSA": "recusa da peça"}.get(e.origem, e.origem)})
        pls = (plantas_do_codigo or {}).get(cod, [])
        out.append({"codigo": cod, "peca": d["peca"], "st": st, "sit": sit, "novo": rec[-1].item if rec else "",
                    "ultima": d["ultima"], "eventos": eventos, "plantas": pls})
    ordem = {"aberta": 0, "substituida": 1, "liberada": 2}
    out.sort(key=lambda r: (ordem[r["sit"]], -(r["ultima"].toordinal() if r["ultima"] else 0), r["peca"]))
    return out
