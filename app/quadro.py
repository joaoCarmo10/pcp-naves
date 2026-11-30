"""Quadro de atividades e anotações: notas, tarefas e traços de caneta (iPad/Apple Pencil) num quadro compartilhado."""
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import QuadroItem

CORES = {"amarelo": "#fff4b8", "azul": "#dbeafe", "verde": "#dcfce7", "rosa": "#fde2ec", "laranja": "#ffe4cc", "cinza": "#eceff3"}
STATUS = {"a_fazer": "A fazer", "fazendo": "Fazendo", "feito": "Feito"}
TIPOS = ("nota", "tarefa", "traco")
MAX_PONTOS = 4000


def _num(v, padrao=0.0, mn=-1e5, mx=1e5) -> float:
    try:
        return max(mn, min(mx, float(v)))
    except (TypeError, ValueError):
        return padrao


def _data(v) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def como_dict(i: QuadroItem) -> dict:
    return {"id": i.id, "tipo": i.tipo, "texto": i.texto, "cor": i.cor, "x": i.x, "y": i.y, "w": i.w, "h": i.h, "z": i.z,
            "status": i.status, "responsavel": i.responsavel, "prazo": i.prazo.isoformat() if i.prazo else "",
            "pontos": i.pontos, "criado_por": i.criado_por, "atualizado_por": i.atualizado_por,
            "atualizado_em": i.atualizado_em.strftime("%d/%m %H:%M") if i.atualizado_em else ""}


def itens(db: Session, quadro: str = "geral") -> list[dict]:
    return [como_dict(i) for i in db.scalars(select(QuadroItem).where(QuadroItem.quadro == quadro).order_by(QuadroItem.z, QuadroItem.id))]


def versao(db: Session, quadro: str = "geral") -> str:
    n, ult = db.execute(select(func.count(QuadroItem.id), func.max(QuadroItem.atualizado_em)).where(QuadroItem.quadro == quadro)).one()
    return f"{n}|{ult.isoformat() if ult else ''}"


def salvar(db: Session, dados: dict, quem: str, quadro: str = "geral") -> dict:
    """Cria (sem id) ou atualiza um item. Só os campos enviados mudam."""
    i = db.get(QuadroItem, int(dados["id"])) if str(dados.get("id") or "").isdigit() else None
    if i is None:
        tipo = dados.get("tipo") if dados.get("tipo") in TIPOS else "nota"
        z = (db.scalar(select(func.max(QuadroItem.z)).where(QuadroItem.quadro == quadro)) or 0) + 1
        i = QuadroItem(quadro=quadro, tipo=tipo, criado_por=quem, z=z, status="a_fazer" if tipo == "tarefa" else "")
        db.add(i)
    if "texto" in dados:
        i.texto = str(dados["texto"] or "")[:5000]
    if "cor" in dados:
        i.cor = dados["cor"] if dados["cor"] in CORES or str(dados["cor"]).startswith("#") else "amarelo"
        i.cor = i.cor[:20]
    for k, mn, mx in (("x", -50, 20000), ("y", -50, 20000), ("w", 120, 2000), ("h", 80, 2000)):
        if k in dados:
            setattr(i, k, _num(dados[k], getattr(i, k) or 0, mn, mx))
    if "z" in dados:
        i.z = int(_num(dados["z"], i.z or 0, 0, 1e7))
    if "status" in dados and dados["status"] in STATUS:
        i.status = dados["status"]
    if "responsavel" in dados:
        i.responsavel = str(dados["responsavel"] or "")[:60]
    if "prazo" in dados:
        i.prazo = _data(dados["prazo"])
    if "pontos" in dados and i.tipo == "traco" and isinstance(dados["pontos"], dict):
        p = dados["pontos"]
        pts = [[round(_num(a), 1), round(_num(b), 1)] for a, b in (p.get("p") or [])[:MAX_PONTOS] if True]
        i.pontos = {"c": str(p.get("c") or "#1b2a41")[:20], "l": _num(p.get("l"), 3, 1, 40), "p": pts}
    i.atualizado_por, i.atualizado_em = quem, datetime.now()
    db.commit()
    return como_dict(i)


def apagar(db: Session, ids: list, quadro: str = "geral") -> int:
    n = 0
    for x in ids[:500]:
        i = db.get(QuadroItem, int(x)) if str(x).isdigit() else None
        if i and i.quadro == quadro:
            db.delete(i)
            n += 1
    db.commit()
    return n
