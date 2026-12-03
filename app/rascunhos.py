"""Planejamento por aprovação: o oficial só muda quando o PCP aprova um rascunho para um período.

- Oficial = a revisão publicada mais recente (vale para Realizado do dia, PxR, RDF, armação e plantas). Não se edita.
- Rascunho = revisão de teste: gerada pela regra (semana atual congelada, atrasadas na frente, empurra o que estava
  programado, completa com peças novas), cópia do oficial ou duplicada de outro rascunho. Edita-se no quadro.
- Aprovar um período: o oficial novo = oficial anterior fora do período + rascunho dentro do período. Peça que o
  rascunho puxou para dentro do período sai de onde estava depois dele. O oficial anterior fica como versão.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import planejar as pl
from . import programacao as pg
from .models import Apontamento, ItemProg, Peca, RevisaoProg
from .semana import NOME as NOME_VIRTUAL


def oficial(db: Session) -> RevisaoProg | None:
    return pg.revisao_atual(db)


def lista(db: Session) -> list[RevisaoProg]:
    return list(db.scalars(select(RevisaoProg).where(RevisaoProg.rascunho.is_(True), RevisaoProg.nome != NOME_VIRTUAL)
                           .order_by(RevisaoProg.criada_em.desc(), RevisaoProg.id.desc())))


def aprovacoes(db: Session, n: int = 15) -> list[RevisaoProg]:
    out = []
    for r in db.scalars(select(RevisaoProg).where(RevisaoProg.rascunho.is_not(True)).order_by(RevisaoProg.criada_em.desc()).limit(60)):
        if (r.relatorio or {}).get("aprovacao"):
            out.append(r)
        if len(out) >= n:
            break
    return out


def proxima_segunda(hoje: date) -> date:
    return hoje + timedelta(days=7 - hoje.weekday())


def _info(r: RevisaoProg, **kw) -> None:
    r.relatorio = {**(r.relatorio or {}), "rascunho": {**((r.relatorio or {}).get("rascunho") or {}), **kw}}


def gerar(db: Session, inicio: date, fim: date, quem: str) -> RevisaoProg:
    """Rascunho pela regra: semana em andamento congelada, atrasadas na frente (a mais antiga primeiro), o que estava
    programado empurrado na mesma sequência (feriado e sábado sem produção pulam), e peças novas completando a
    capacidade pelas regras e premissas do replanejamento."""
    from . import replanejar as rp
    base = oficial(db)
    if not base:
        raise ValueError("Não há plano oficial para servir de base.")
    hoje = pl.hoje_bahia()
    if inicio <= hoje:
        raise ValueError("O rascunho começa depois de hoje: o dia em andamento não muda.")
    agora = datetime.now(pl_bahia())
    r = rp.replanejar(db, base, inicio, fim, congelar=hoje, sequencia=True,
                      nome=f"Rascunho {inicio:%d/%m} a {fim:%d/%m} · gerado {agora:%d/%m %H:%M}")
    _info(r, origem="gerado", base_id=base.id, base_nome=base.nome, inicio=inicio.isoformat(), fim=fim.isoformat(), quem=quem)
    db.commit()
    return r


def pl_bahia():
    from .plannix import BAHIA
    return BAHIA


def copiar_oficial(db: Session, quem: str, de: date | None = None, ate: date | None = None) -> RevisaoProg:
    base = oficial(db)
    if not base:
        raise ValueError("Não há plano oficial.")
    agora = datetime.now(pl_bahia())
    r = pl.copiar_revisao(db, base, f"Rascunho · cópia do oficial {agora:%d/%m %H:%M}", rascunho=True)
    ini = de or proxima_segunda(pl.hoje_bahia())
    _info(r, origem="copia", base_id=base.id, base_nome=base.nome, inicio=ini.isoformat(),
          fim=(ate or ini + timedelta(days=5)).isoformat(), quem=quem)
    db.commit()
    return r


def duplicar(db: Session, r: RevisaoProg, quem: str) -> RevisaoProg:
    agora = datetime.now(pl_bahia())
    n = pl.copiar_revisao(db, r, f"{r.nome.split(' · cópia')[0][:80]} · cópia {agora:%d/%m %H:%M}", rascunho=True)
    ra = (r.relatorio or {}).get("rascunho") or {}
    n.relatorio = {**(r.relatorio or {})}
    n.relatorio.pop("aprovado", None)
    _info(n, **{**ra, "origem": "duplicado", "de_rascunho": r.nome, "quem": quem})
    db.commit()
    return n


def periodo(r: RevisaoProg) -> tuple[date, date]:
    ra = (r.relatorio or {}).get("rascunho") or {}
    rel = r.relatorio or {}
    ini = _d(ra.get("inicio")) or _d(rel.get("inicio")) or r.inicio
    fim = _d(ra.get("fim")) or _d(rel.get("fim")) or r.fim
    # o gerado pode ter levado compromissos para depois do fim (dias extras): o período a aprovar vai até lá
    extra = [i.data for i in r.itens if i.data > fim and "Remanejada" in (i.obs or "")]
    return ini, max([fim] + extra)


def _d(s) -> date | None:
    try:
        return date.fromisoformat(s) if s else None
    except ValueError:
        return None


def _chave(i: ItemProg):
    return i.codigo or f"{i.obra}|{i.peca}|{i.forma}|{i.data}"


def comparar(db: Session, r: RevisaoProg, de: date, ate: date) -> dict:
    """O que muda no oficial se o rascunho for aprovado de 'de' a 'ate'."""
    of = oficial(db)
    novo = [i for i in r.itens if de <= i.data <= ate]
    velho = [i for i in (of.itens if of else []) if de <= i.data <= ate]
    depois = {i.codigo: i for i in (of.itens if of else []) if i.data > ate and i.codigo}
    a = {_chave(i): i for i in velho}
    b = {_chave(i): i for i in novo}
    fab = {c for (c,) in db.execute(select(Peca.codigo).where(Peca.fabricada.is_(True), Peca.codigo.in_([k for k in a if "|" not in k] or [""])))}
    entram = [b[k] for k in b if k not in a]
    saem = [a[k] for k in a if k not in b]
    mudam = [(a[k], b[k]) for k in b if k in a and (a[k].data != b[k].data or a[k].forma != b[k].forma)]
    por_dia = defaultdict(lambda: {"of": 0, "ra": 0, "vof": 0.0, "vra": 0.0})
    for i in velho:
        por_dia[i.data]["of"] += i.qtd or 1
        por_dia[i.data]["vof"] += i.volume or 0
    for i in novo:
        por_dia[i.data]["ra"] += i.qtd or 1
        por_dia[i.data]["vra"] += i.volume or 0
    fmt = lambda i: {"obra": i.obra, "peca": i.peca, "codigo": i.codigo or "", "data": i.data.strftime("%d/%m"), "forma": i.forma,
                     "obs": i.obs or ""}
    sem_lugar = [i for i in saem if (i.codigo or "") not in fab]
    motivos = {x.get("codigo"): f'{x.get("motivo")}: {x.get("obs")}' for x in ((r.relatorio or {}).get("pendencias") or []) if x.get("codigo")}
    fora_janela = {i.codigo: i.data for i in r.itens if i.codigo and i.data > ate}
    return {
        "de": de, "ate": ate, "oficial": of.nome if of else "", "oficial_id": of.id if of else None,
        "base_mudou": bool(of and ((r.relatorio or {}).get("rascunho") or {}).get("base_id") not in (None, of.id)),
        "entram": [dict(fmt(i), antes=(depois[i.codigo].data.strftime("%d/%m") if i.codigo in depois else "")) for i in entram],
        "saem": [dict(fmt(i), feita=(i.codigo or "") in fab, motivo=motivos.get(i.codigo or "", ""),
                      depois=(fora_janela[i.codigo].strftime("%d/%m") if i.codigo in fora_janela else "")) for i in saem],
        "sem_lugar": len([i for i in sem_lugar if i.codigo not in fora_janela]),
        "mudam": [{"obra": n.obra, "peca": n.peca, "codigo": n.codigo or "", "antes": f"{o.data:%d/%m} {o.forma}",
                   "depois": f"{n.data:%d/%m} {n.forma}", "dias": (n.data - o.data).days} for o, n in mudam],
        "dias": [{"dia": d, **v} for d, v in sorted(por_dia.items())],
        "n_novo": sum(i.qtd or 1 for i in novo), "n_velho": sum(i.qtd or 1 for i in velho),
    }


def aprovar(db: Session, r: RevisaoProg, de: date, ate: date, quem: str) -> RevisaoProg:
    if not r.rascunho or r.nome == NOME_VIRTUAL:
        raise ValueError("Só um rascunho pode ser aprovado.")
    hoje = pl.hoje_bahia()
    if de <= hoje:
        raise ValueError(f"O período aprovado começa depois de hoje ({hoje:%d/%m}): o dia em andamento não muda.")
    if ate < de or (ate - de).days > 60:
        raise ValueError("Período inválido (até 60 dias).")
    of = oficial(db)
    janela = [i for i in r.itens if de <= i.data <= ate]
    cods = {i.codigo for i in janela if i.codigo}
    resumo = comparar(db, r, de, ate)
    agora = datetime.now(pl_bahia())
    datas = [i.data for i in janela] + ([of.inicio, of.fim] if of and of.inicio else [])
    nova = RevisaoProg(nome=f"Oficial · {de:%d/%m} a {ate:%d/%m} aprovado {agora:%d/%m %H:%M}"[:200],
                       inicio=min(datas + [de]), fim=max(datas + [ate]), rascunho=False)
    db.add(nova)
    mantidos = 0
    for i in (of.itens if of else []):
        if de <= i.data <= ate:
            continue
        if i.data > ate and i.codigo and i.codigo in cods:   # o rascunho trouxe para dentro do período
            continue
        it = ItemProg(data=i.data, nave=i.nave, forma=i.forma, obra=i.obra, peca=i.peca, codigo=i.codigo, produto=i.produto,
                      secao=i.secao, comprimento=i.comprimento, qtd=i.qtd, volume=i.volume, tipo=i.tipo, obs=i.obs)
        if i.apontamento:
            a = i.apontamento
            it.apontamento = Apontamento(realizado=a.realizado, ocorrido=a.ocorrido, data_execucao=a.data_execucao,
                                         comentario=a.comentario, causa=a.causa, acao=a.acao, responsavel=a.responsavel)
        nova.itens.append(it)
        mantidos += 1
    for i in janela:
        nova.itens.append(ItemProg(data=i.data, nave=i.nave, forma=i.forma, obra=i.obra, peca=i.peca, codigo=i.codigo,
                                   produto=i.produto, secao=i.secao, comprimento=i.comprimento, qtd=i.qtd, volume=i.volume,
                                   tipo=i.tipo, obs=i.obs))
    info = {"de": de.isoformat(), "ate": ate.isoformat(), "quem": quem, "quando": agora.strftime("%d/%m/%Y %H:%M"),
            "rascunho": r.nome, "rascunho_id": r.id, "oficial_anterior": of.nome if of else "",
            "entram": len(resumo["entram"]), "saem": len(resumo["saem"]), "mudam": len(resumo["mudam"]),
            "sem_lugar": resumo["sem_lugar"], "pecas": resumo["n_novo"], "mantidos": mantidos}
    nova.relatorio = {"aprovacao": info}
    r.relatorio = {**(r.relatorio or {}), "aprovado": info}
    db.commit()
    return nova


def resumo_lista(db: Session, r: RevisaoProg) -> dict:
    de, ate = periodo(r)
    its = [i for i in r.itens if de <= i.data <= ate]
    ra = (r.relatorio or {}).get("rascunho") or {}
    rel = r.relatorio or {}
    por_nave = Counter()
    for i in its:
        por_nave[i.nave or "-"] += i.qtd or 1
    return {"r": r, "de": de, "ate": ate, "n": sum(i.qtd or 1 for i in its), "vol": sum(i.volume or 0 for i in its),
            "naves": dict(sorted(por_nave.items())), "origem": ra.get("origem") or ("gerado" if rel.get("fila") else "copia"),
            "quem": ra.get("quem", ""), "base_nome": ra.get("base_nome") or rel.get("base", ""),
            "aprovado": rel.get("aprovado"), "atrasadas": rel.get("atrasadas_repostas"), "sobra": sum(g["n"] for g in rel.get("sobra", []))}
