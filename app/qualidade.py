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
        if org == "ITEM":   # status "item/tratamento/ficha": NC + tratamento; liberado quando a ficha está liberada (L)
            ps = [x.strip().upper() for x in str(r.get("Status", "")).split("/")]
            lib = (ps[2] == "L") if len(ps) >= 3 else (len(ps) > 1 and bool(ps[1]) and ps[1] not in REPROVA)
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
        if not valida(x):
            continue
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
PASSOS = ["Corte e dobra", "Armação", "Fôrma", "Concretagem", "Acabamento", "Inspeção final", "Montagem"]
TRATAMENTO = {"UCE": "usar como está"}   # códigos do 2º status do item (tratamento da não conformidade)
_ITEM_PASSO = (   # item da ficha do produto -> etapa (sem palavra-chave: inspeção final da peça)
    (("BARRA", "ESTRIBO", "COBRIMENTO", "ARMADURA", "ESPACADOR", "AMARRA", "BITOLA", "CORDOA", "PROTENS"), 1),
    (("FORMA", "DESMOLD", "GABARITO", "ESQUADRO", "INSERT", "LUVA", "CHUMBADOR", "ALCA", "ICAMENTO", "FURO", "NICHO"), 2),
    (("CONCRET", "ADENSA", "VIBRA", "CURA", "SLUMP"), 3),
    (("LIXA", "UNIFORMIDADE", "ACABAMENTO", "FISSURA", "TRINCA", "NINHO", "BICHEIRA", "REBARBA", "QUEBR", "LIMPEZA", "ARESTA", "TEXTURA"), 4),
)


def _norm(t: str) -> str:
    return unicodedata.normalize("NFKD", (t or "").upper()).encode("ascii", "ignore").decode().replace(" ", "")


def passo(e: Rejeicao) -> int | None:
    """Índice do step do evento. Fôrma e fôrma+armação no mesmo step; item de ficha do produto ("Formulário de ...")
    vai pela palavra do item (barras -> armação, lixamento -> acabamento...) ou, sem ela, para a inspeção final."""
    if e.origem == "RECUSA":
        return None
    t = _norm(e.etapa).replace("FORMULARIO", "#")
    for chave, i in (("CORTE", 0), ("DOBRA", 0), ("FORMAARMACAO", 2), ("FORMA", 2), ("ARMA", 1), ("CONCRET", 3), ("ACABAM", 4), ("MONTAG", 5 + 1)):
        if chave in t:
            return i
    if e.origem == "ITEM":
        it = _norm(e.item)
        for chaves, i in _ITEM_PASSO:
            if any(c in it for c in chaves):
                return i
        return 5
    return None


def valida(e: Rejeicao) -> bool:
    """Apontamento com data de recusa 01/01/1900 (valor padrão do banco) e sem a marca de recusado não é rejeição."""
    return not (e.origem == "FB" and e.status != "1" and (e.data is None or e.data.year < 2000))


def evento(e: Rejeicao) -> dict:
    i = passo(e)
    sa, sb, sg = (e.status.split("/") + ["", "", ""])[:3] if e.origem == "ITEM" else ("", "", "")
    trat = f"tratamento {sb} ({TRATAMENTO[sb]})" if sb in TRATAMENTO else (f"tratamento {sb}" if sb else "")
    if e.origem == "RECUSA":
        txt = (f"peça recusada, código novo {e.item}" if e.item else "peça recusada e descartada (sem código novo)") + (f" · {e.obs}" if e.obs else "")
    else:
        txt = " · ".join(x for x in ((("Não conforme: " if sa == "NC" else "") + e.item) if e.item else "", e.obs, trat) if x)
    return {"passo": i, "etapa": PASSOS[i] if i is not None else etapa(e.etapa), "ficha": e.etapa if e.origem == "ITEM" else "",
            "data": e.data.strftime("%d/%m/%Y") if e.data else "", "liberada": e.liberada,
            "data_lib": e.data_liberada.strftime("%d/%m") if e.data_liberada else "", "texto": txt,
            "fonte": {"FB": "apontamento", "QD2": "ficha de verificação", "ITEM": "item da ficha", "RECUSA": "recusa da peça"}.get(e.origem, e.origem)}


def detalhe(db: Session, codigo: str) -> list[dict]:
    return [evento(e) for e in db.scalars(select(Rejeicao).where(Rejeicao.codigo == codigo).order_by(Rejeicao.data)) if valida(e)]


def linhas(db: Session, obra_id: int, plantas_do_codigo: dict[str, list] | None = None) -> list[dict]:
    """Uma linha por peça com rejeição: estado de cada step (rj = rejeitada em aberto, lb = rejeitada e liberada depois,
    ok = feita sem rejeição, nf = ainda não feita) e situação."""
    pecas = {p.codigo: p for p in db.scalars(select(Peca).where(Peca.obra_id == obra_id))}
    n = len(PASSOS)
    out = []
    for cod, d in por_peca(db, obra_id).items():
        ev = [e for e in d["eventos"] if valida(e)]
        if not ev:
            continue
        st = ["nf"] * n
        for e in ev:
            i = passo(e)
            if i is not None:
                st[i] = "rj" if (not e.liberada or st[i] == "rj") else "lb"
        p = pecas.get(cod)
        feito = -1
        if p is not None:
            if p.fabricada:
                feito = 5
            if p.montada or p.data_montada:
                feito = 6
        feito = max([feito] + [i for i, s in enumerate(st) if s != "nf"])
        st = [s if s != "nf" else ("ok" if i <= feito else "nf") for i, s in enumerate(st)]
        rec = [e for e in ev if e.origem == "RECUSA"]
        sit = "substituida" if rec else ("aberta" if "rj" in st else "liberada")
        datas = [e.data for e in ev if e.data and e.data.year >= 2000]
        out.append({"codigo": cod, "peca": d["peca"], "st": st, "sit": sit, "novo": rec[-1].item if rec else "",
                    "ultima": max(datas) if datas else None, "plantas": (plantas_do_codigo or {}).get(cod, [])})
    ordem = {"aberta": 0, "substituida": 1, "liberada": 2}
    out.sort(key=lambda r: (ordem[r["sit"]], -(r["ultima"].toordinal() if r["ultima"] else 0), r["peca"]))
    return out
