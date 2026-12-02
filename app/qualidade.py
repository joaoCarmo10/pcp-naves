"""Rejeições da qualidade, lidas do banco do Plannix pelo notebook (qualidade.sql).

Origens: FB (apontamento da fábrica recusado, com liberação posterior ou não), QD2 (ficha de verificação reprovada na
etapa), ITEM (item da ficha reprovado, com descrição e observação), RECUSA (peça recusada que ganhou código novo).
As linhas VALOR trazem os valores de status que existem no banco, para conferir o que significa reprovação.
"""
from __future__ import annotations

import io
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
